"""Deterministic tests for the bounded JSON-action runner and stdlib LLM adapter."""

from __future__ import annotations

import io
import json
import re
import urllib.error
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict

from app.agents.llm import (
    EphemeralRuntimeCache,
    LLMError,
    LLMMessage,
    LLMResponse,
    OpenAICompatibleAdapter,
    _NoRedirectHandler,
)
from app.agents.runner import compute_input_hash, fence_untrusted_text, run_agent
from app.config import DEFAULT_CONFIG_PATH, TrialForgeConfig, load_config
from app.core.security import SecurityError
from app.db.database import connect, init_db


class OutputSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str


def _config(tmp_path: Path, *, mode: str = "off") -> TrialForgeConfig:
    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=tmp_path / "missing.env")
    llm = cfg.llm.model_copy(update={"mode": mode})
    paths = cfg.paths.model_copy(update={"runtime_cache_dir": str(tmp_path / "cache")})
    return cfg.model_copy(update={"llm": llm, "paths": paths})


def _agent_cfg(cfg: TrialForgeConfig, **updates: Any) -> TrialForgeConfig:
    return cfg.model_copy(update={"agents": cfg.agents.model_copy(update=updates)})


def _response(content: str | dict[str, Any], *, tokens_in: int = 2, tokens_out: int = 3) -> LLMResponse:
    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    return LLMResponse(
        content=text,
        model="test-model",
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        latency_ms=1,
    )


class FakeClient:
    def __init__(self, responses: Sequence[LLMResponse | Exception], on_call=None) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[list[LLMMessage], float | None]] = []
        self.on_call = on_call

    def complete(
        self,
        messages: Sequence[LLMMessage],
        *,
        profile_name: str | None = None,
        remaining_run_budget: float | None = None,
    ) -> LLMResponse:
        del profile_name
        self.calls.append((list(messages), remaining_run_budget))
        if self.on_call is not None:
            self.on_call()
        next_response = self.responses.pop(0)
        if isinstance(next_response, Exception):
            raise next_response
        return next_response


class FakeHTTPResponse(io.BytesIO):
    def __enter__(self) -> FakeHTTPResponse:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


class FakeOpener:
    def __init__(self, body: bytes | Exception) -> None:
        self.body = body
        self.request = None
        self.timeout = None

    def open(self, request, *, timeout):
        self.request = request
        self.timeout = timeout
        if isinstance(self.body, Exception):
            raise self.body
        return FakeHTTPResponse(self.body)


def _http_body(content: str = '{"action":"final","output":{"value":"ok"}}') -> bytes:
    return json.dumps(
        {
            "model": "provider-model",
            "choices": [{"message": {"content": content}}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 4},
        }
    ).encode("utf-8")


def test_off_mode_skips_client_runs_stub_and_persists_all_telemetry(tmp_path: Path) -> None:
    cfg = _config(tmp_path, mode="off")
    db_path = tmp_path / "agent.db"
    init_db(db_path)
    client = FakeClient([])

    result = run_agent(
        "artifact_drafter",
        "Draft an artifact.",
        {},
        OutputSchema,
        client=client,
        config=cfg,
        study_id="CARD-501",
        version_id="2.0",
        db_path=db_path,
        stub_factory=lambda: {"value": "deterministic"},
    )

    assert result.status == "disabled"
    assert result.error_code == "llm_mode_off"
    assert result.origin == "deterministic"
    assert result.fallback_stub == {
        "value": "deterministic",
        "build_status": "Draft",
        "review_status": "Blocked",
    }
    assert client.calls == []
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT * FROM agent_runs WHERE run_id = ?", (result.agent_run_id,)).fetchone()
    finally:
        conn.close()
    assert row is not None
    assert row["study_id"] == "CARD-501"
    assert row["version_id"] == "2.0"
    assert row["mode"] == "off"
    assert row["status"] == "disabled"
    assert row["output_json"] is not None
    assert json.loads(row["tool_calls_json"]) == []
    assert isinstance(row["repair_attempts"], int) and row["repair_attempts"] >= 0
    assert row["truncated"] in (0, 1)
    assert row["latency_ms"] >= 0
    assert row["tokens_in"] >= 0
    assert row["tokens_out"] >= 0


def test_agent_run_telemetry_redacts_environment_api_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "test-secret-api-key"
    monkeypatch.setenv("LLM_API_KEY", secret)
    cfg = _config(tmp_path, mode="live")
    db_path = tmp_path / "redaction.db"
    init_db(db_path)
    client = FakeClient(
        [
            _response({"action": "tool", "calls": [{"name": "lookup", "args": {"query": secret}}]}),
            _response({"action": "final", "output": {"value": secret}}),
        ]
    )
    result = run_agent(
        "worker",
        "Prompt.",
        {"lookup": lambda query: {"seen": query}},
        OutputSchema,
        config=cfg,
        client=client,
        db_path=db_path,
    )
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT * FROM agent_runs WHERE run_id = ?", (result.agent_run_id,)).fetchone()
    finally:
        conn.close()
    assert secret not in " ".join(str(row[column]) for column in row.keys())
    assert "[REDACTED]" in row["tool_calls_json"]
    assert "[REDACTED]" in row["output_json"]


def test_tool_then_final_validates_and_persists_success(tmp_path: Path) -> None:
    cfg = _config(tmp_path, mode="live")
    db_path = tmp_path / "agent.db"
    init_db(db_path)
    client = FakeClient(
        [
            _response({"action": "tool", "calls": [{"name": "lookup", "args": {"item_id": "BC-1"}}]}),
            _response({"action": "final", "output": {"value": "validated"}}),
        ]
    )
    seen: list[str] = []

    result = run_agent(
        "protocol_reconciler",
        "Resolve protocol facts.",
        {"lookup": lambda item_id: seen.append(item_id) or {"name": "potassium"}},
        OutputSchema,
        client=client,
        config=cfg,
        db_path=db_path,
        prompt_version="p2",
    )

    assert result.status == "success"
    assert result.output == {"value": "validated"}
    assert result.origin == "ai_generated"
    assert result.disclaimer == "Draft for qualified human review"
    assert seen == ["BC-1"]
    assert len(client.calls) == 2
    assert all(remaining is not None and remaining > 0 for _, remaining in client.calls)
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT * FROM agent_runs WHERE run_id = ?", (result.agent_run_id,)).fetchone()
    finally:
        conn.close()
    assert row["status"] == "success"
    assert row["model"] == "test-model"
    assert row["input_hash"] == result.input_hash
    assert row["prompt_hash"]
    assert row["config_hash"]
    assert json.loads(row["tool_calls_json"]) == [{"args": {"item_id": "BC-1"}, "name": "lookup"}]
    assert json.loads(row["output_json"])["output"] == {"value": "validated"}
    assert (row["tokens_in"], row["tokens_out"]) == (4, 6)


def test_tool_action_at_max_steps_fails_without_schema_repair(tmp_path: Path) -> None:
    cfg = _agent_cfg(_config(tmp_path, mode="live"), max_steps=1, max_repair_attempts=1)
    client = FakeClient([_response({"action": "tool", "calls": [{"name": "work", "args": {}}]})])
    called = False

    def tool() -> str:
        nonlocal called
        called = True
        return "done"

    result = run_agent("worker", "Work.", {"work": tool}, OutputSchema, client=client, config=cfg)
    assert result.error_code == "max_steps_exceeded"
    assert result.truncated is True
    assert result.repair_attempts == 0
    assert called is False
    assert len(client.calls) == 1


def test_tool_call_and_output_caps_are_applied(tmp_path: Path) -> None:
    cfg = _agent_cfg(
        _config(tmp_path, mode="live"), max_steps=2, max_tool_calls_per_step=1, max_tool_output_chars=40
    )
    client = FakeClient(
        [
            _response(
                {
                    "action": "tool",
                    "calls": [
                        {"name": "large", "args": {}},
                        {"name": "never", "args": {}},
                    ],
                }
            ),
            _response({"action": "final", "output": {"value": "done"}}),
        ]
    )
    calls: list[str] = []
    result = run_agent(
        "worker",
        "Use the tools.",
        {"large": lambda: calls.append("large") or "x" * 500, "never": lambda: calls.append("never")},
        OutputSchema,
        client=client,
        config=cfg,
    )
    assert result.status == "success"
    assert result.truncated is True
    assert calls == ["large"]
    assert "tool output truncated" in client.calls[1][0][-1].content


def test_token_budget_stops_run(tmp_path: Path) -> None:
    cfg = _agent_cfg(_config(tmp_path, mode="live"), max_tokens_per_run=1)
    client = FakeClient([_response({"action": "final", "output": {"value": "too late"}}, tokens_in=1, tokens_out=1)])
    result = run_agent("worker", "Prompt.", {}, OutputSchema, client=client, config=cfg)
    assert result.status == "failed"
    assert result.error_code == "token_budget_exceeded"


def test_timeout_stops_run_after_slow_client(tmp_path: Path) -> None:
    cfg = _agent_cfg(_config(tmp_path, mode="live"), timeout_sec=5)
    now = [0.0]
    client = FakeClient(
        [_response({"action": "final", "output": {"value": "late"}})],
        on_call=lambda: now.__setitem__(0, 6.0),
    )
    result = run_agent("worker", "Prompt.", {}, OutputSchema, client=client, config=cfg, clock=lambda: now[0])
    assert result.error_code == "timeout_exceeded"
    assert client.calls[0][1] == 5


def test_schema_error_repairs_once_then_succeeds(tmp_path: Path) -> None:
    cfg = _config(tmp_path, mode="live")
    client = FakeClient(
        [
            _response({"action": "final", "output": {"value": 7}}),
            _response({"action": "final", "output": {"value": "corrected"}}),
        ]
    )
    result = run_agent("worker", "Prompt.", {}, OutputSchema, client=client, config=cfg)
    assert result.status == "success"
    assert result.output == {"value": "corrected"}
    assert result.repair_attempts == 1
    assert "Validation issue" in client.calls[1][0][-1].content


def test_schema_repair_does_not_consume_action_step_budget(tmp_path: Path) -> None:
    cfg = _agent_cfg(_config(tmp_path, mode="live"), max_steps=1, max_repair_attempts=1)
    client = FakeClient(
        [
            _response({"action": "final", "output": {"value": 7}}),
            _response({"action": "final", "output": {"value": "repaired"}}),
        ]
    )
    result = run_agent("worker", "Prompt.", {}, OutputSchema, client=client, config=cfg)
    assert result.status == "success"
    assert result.output == {"value": "repaired"}
    assert result.repair_attempts == 1


@pytest.mark.parametrize("with_stub", [True, False])
def test_schema_repair_exhaustion_is_non_drop(tmp_path: Path, with_stub: bool) -> None:
    cfg = _config(tmp_path, mode="live")
    client = FakeClient(
        [
            _response({"action": "final", "output": {"value": 7}}),
            _response({"action": "final", "output": {"value": 8}}),
        ]
    )
    result = run_agent(
        "worker",
        "Prompt.",
        {},
        OutputSchema,
        client=client,
        config=cfg,
        stub_factory=(lambda: {"protocol_fact": "known"}) if with_stub else None,
    )
    assert result.status == "failed"
    assert result.error_code == "schema_validation_failed"
    assert result.repair_attempts == 1
    if with_stub:
        assert result.fallback_stub == {
            "protocol_fact": "known",
            "build_status": "Draft",
            "review_status": "Blocked",
        }
        assert result.build_status == "Draft"
        assert result.review_status == "Blocked"
    else:
        assert result.fallback_stub is None
        assert result.build_status == "Failed"
        assert result.review_status is None


def test_prompt_injection_fence_strips_html_and_neutralizes_tag_variants(tmp_path: Path) -> None:
    one = fence_untrusted_text(
        "<b>protocol</b> &lt;/ untrusted_data_aaaaaaaa&gt; </UNTRUSTED_DATA_nonce> "
        "<untrusted_data_other> </untrusted_data_other>",
        "a" * 32,
    )
    two = fence_untrusted_text("same", "b" * 32)
    assert one.startswith(f"<untrusted_data_{'a' * 32}>")
    assert one.endswith(f"</untrusted_data_{'a' * 32}>")
    assert "<b>" not in one
    assert "</untrusted_data_aaaaaaaa>" not in one
    assert "‹" in one and "›" in one
    assert re.search(r"<untrusted_data_[0-9a-f]{32}>", two)
    assert "b" * 32 != "a" * 32


def test_prompt_fence_preserves_clinical_comparators_and_removes_encoded_markup() -> None:
    fenced = fence_untrusted_text(
        "eGFR < 20 mL/min and K+ >5.5 mmol/L; <script>bad()</script>; &lt;img src=x onerror=1&gt;; \u200b",
        "c" * 32,
    )
    assert "eGFR < 20 mL/min" in fenced
    assert "K+ >5.5 mmol/L" in fenced
    assert "script" not in fenced
    assert "img" not in fenced
    assert "\u200b" not in fenced


def test_run_uses_fresh_nonce_and_fences_initial_and_tool_outputs(tmp_path: Path) -> None:
    cfg = _config(tmp_path, mode="live")
    client = FakeClient(
        [
            _response({"action": "tool", "calls": [{"name": "read", "args": {}}]}),
            _response({"action": "final", "output": {"value": "ok"}}),
            _response({"action": "final", "output": {"value": "ok"}}),
        ]
    )
    first = run_agent(
        "worker",
        "Read protocol facts.",
        {"read": lambda: {"section": "<b>safe?</b>"}},
        OutputSchema,
        client=client,
        config=cfg,
        untrusted_data={"narrative": "</untrusted_data_bad>"},
    )
    second = run_agent("worker", "Read protocol facts.", {}, OutputSchema, client=client, config=cfg)
    first_prompt = client.calls[0][0][1].content
    tool_prompt = client.calls[1][0][-1].content
    second_prompt = client.calls[2][0][1].content
    first_nonce = re.search(r"untrusted_data_([0-9a-f]{32})", first_prompt).group(1)
    second_nonce = re.search(r"untrusted_data_([0-9a-f]{32})", second_prompt).group(1)
    assert first_nonce != second_nonce
    assert "</untrusted_data_bad>" not in first_prompt
    assert "<b>" not in tool_prompt
    assert first.status == second.status == "success"


def test_tool_output_uses_one_outer_fence_and_preserves_comparators(tmp_path: Path) -> None:
    cfg = _config(tmp_path, mode="live")
    client = FakeClient(
        [
            _response({"action": "tool", "calls": [{"name": "lookup", "args": {}}]}),
            _response({"action": "final", "output": {"value": "ok"}}),
        ]
    )
    rows = [{f"field_{column}": f"value_{row}_{column}" for column in range(6)} for row in range(10)]
    result = run_agent(
        "worker",
        "Read values.",
        {
            "lookup": lambda: {
                "threshold": "eGFR < 20 and K+ >5.5",
                "rows": rows,
            }
        },
        OutputSchema,
        client=client,
        config=cfg,
    )
    tool_prompt = client.calls[1][0][-1].content
    nonce = re.search(r"untrusted_data_([0-9a-f]{32})", tool_prompt).group(1)
    assert tool_prompt.count(f"<untrusted_data_{nonce}>") == 1
    assert tool_prompt.count(f"</untrusted_data_{nonce}>") == 1
    assert "eGFR < 20 and K+ >5.5" in tool_prompt
    assert len(tool_prompt) < 4000
    assert result.status == "success"


def test_unknown_tool_is_returned_as_structured_result(tmp_path: Path) -> None:
    cfg = _config(tmp_path, mode="live")
    client = FakeClient(
        [
            _response({"action": "tool", "calls": [{"name": "missing", "args": {}}]}),
            _response({"action": "final", "output": {"value": "handled"}}),
        ]
    )
    result = run_agent("worker", "Prompt.", {}, OutputSchema, client=client, config=cfg)
    assert result.status == "success"
    assert "unknown_tool" in client.calls[1][0][-1].content


def test_extra_envelope_keys_are_rejected(tmp_path: Path) -> None:
    cfg = _agent_cfg(_config(tmp_path, mode="live"), max_repair_attempts=0)
    client = FakeClient(
        [_response({"action": "final", "output": {"value": "x"}, "unexpected": True})]
    )
    result = run_agent("worker", "Prompt.", {}, OutputSchema, client=client, config=cfg)
    assert result.error_code == "schema_validation_failed"
    assert result.repair_attempts == 0


def test_input_hash_is_stable_and_changes_with_business_keys() -> None:
    base = {
        "role": "drafter",
        "prompt_version": "p1",
        "schema_version": "v1",
        "study_id": "CARD-501",
        "version_id": "2.0",
        "entity_ids": ["B", "A"],
        "change_request_json": '{"day":8,"visit":"V2A"}',
        "normalized_text": "  potassium\n review ",
        "config_hash": "config-1",
    }
    first = compute_input_hash(**base)
    reordered_inputs = base | {"entity_ids": ["A", "B"], "change_request_json": {"visit": "V2A", "day": 8}}
    reordered = compute_input_hash(**reordered_inputs)
    assert first == reordered
    assert re.fullmatch(r"[0-9a-f]{64}", first)
    for change in (
        {"study_id": "DIAB-401"},
        {"version_id": "1.0"},
        {"entity_ids": ["C"]},
        {"config_hash": "config-2"},
    ):
        assert compute_input_hash(**(base | change)) != first


def test_run_input_hash_changes_when_untrusted_protocol_data_changes(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    first = run_agent("worker", "Prompt.", {}, OutputSchema, config=cfg, untrusted_data={"section": "A"})
    second = run_agent("worker", "Prompt.", {}, OutputSchema, config=cfg, untrusted_data={"section": "B"})
    assert first.input_hash != second.input_hash


def test_run_input_hash_keeps_query_text_separate_from_protocol_json(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    query_contains_protocol_json = run_agent(
        "worker",
        "Prompt.",
        {},
        OutputSchema,
        config=cfg,
        normalized_text='query\n{"section":"protocol text"}',
    )
    separate_protocol_data = run_agent(
        "worker",
        "Prompt.",
        {},
        OutputSchema,
        config=cfg,
        normalized_text="query",
        untrusted_data={"section": "protocol text"},
    )
    assert query_contains_protocol_json.input_hash != separate_protocol_data.input_hash


def test_adapter_omits_temperature_for_reasoning_and_bounds_timeout(tmp_path: Path) -> None:
    cfg = _config(tmp_path, mode="live")
    opener = FakeOpener(_http_body())
    adapter = OpenAICompatibleAdapter(cfg, opener=opener, environ={"LLM_API_KEY": "secret-token"})
    response = adapter.complete(
        [LLMMessage(role="user", content="hello")], profile_name="reasoning", remaining_run_budget=2.5
    )
    request_body = json.loads(opener.request.data)
    assert "temperature" not in request_body
    assert opener.request.get_header("Authorization") == "Bearer secret-token"
    assert opener.timeout == 2.5
    assert response.model == "provider-model"
    assert (response.tokens_in, response.tokens_out) == (7, 4)

    default_opener = FakeOpener(_http_body())
    default = OpenAICompatibleAdapter(cfg, opener=default_opener, environ={"OPENAI_API_KEY": "secret-token"})
    default.complete([LLMMessage(role="user", content="hello")])
    assert json.loads(default_opener.request.data)["temperature"] == 0.0


def test_adapter_rejects_non_http_url_without_reading_api_key(tmp_path: Path) -> None:
    cfg = _config(tmp_path, mode="live")
    profiles = dict(cfg.llm.profiles)
    profiles["default"] = profiles["default"].model_copy(update={"base_url": "file:///etc/passwd"})
    invalid_cfg = cfg.model_copy(update={"llm": cfg.llm.model_copy(update={"profiles": profiles})})
    adapter = OpenAICompatibleAdapter(invalid_cfg, environ={})
    with pytest.raises(LLMError) as caught:
        adapter.complete([LLMMessage(role="user", content="x")])
    assert caught.value.code == "invalid_base_url"


def test_adapter_blocks_redirect_and_never_leaks_key_in_errors(tmp_path: Path) -> None:
    cfg = _config(tmp_path, mode="live")
    redirect = _NoRedirectHandler().redirect_request(
        urllib.request.Request("https://example.test"), None, 302, "Found", {}, "https://other.test"
    )
    assert redirect is None

    opener = FakeOpener(urllib.error.HTTPError("https://api.example.test", 500, "bad", {}, io.BytesIO(b"secret-token")))
    adapter = OpenAICompatibleAdapter(cfg, opener=opener, environ={"LLM_API_KEY": "secret-token"})
    with pytest.raises(LLMError) as caught:
        adapter.complete([LLMMessage(role="user", content="x")])
    assert caught.value.code == "http_error"
    assert "secret-token" not in str(caught.value)

    redirect_opener = FakeOpener(
        urllib.error.HTTPError("https://api.example.test", 302, "redirect", {}, io.BytesIO(b"secret-token"))
    )
    redirect_adapter = OpenAICompatibleAdapter(
        cfg,
        opener=redirect_opener,
        environ={"LLM_API_KEY": "secret-token"},
    )
    with pytest.raises(LLMError) as caught:
        redirect_adapter.complete([LLMMessage(role="user", content="x")])
    assert caught.value.code == "redirect_blocked"
    assert "secret-token" not in str(caught.value)


def test_adapter_maps_malformed_json_without_exposing_body(tmp_path: Path) -> None:
    cfg = _config(tmp_path, mode="live")
    adapter = OpenAICompatibleAdapter(
        cfg,
        opener=FakeOpener(b"not-json secret-token"),
        environ={"LLM_API_KEY": "secret-token"},
    )
    with pytest.raises(LLMError) as caught:
        adapter.complete([LLMMessage(role="user", content="x")])
    assert caught.value.code == "malformed_response"
    assert "secret-token" not in str(caught.value)


def test_adapter_maps_invalid_utf8_and_network_failures(tmp_path: Path) -> None:
    cfg = _config(tmp_path, mode="live")
    invalid = OpenAICompatibleAdapter(cfg, opener=FakeOpener(b"\xff"), environ={"LLM_API_KEY": "secret"})
    with pytest.raises(LLMError) as caught:
        invalid.complete([LLMMessage(role="user", content="x")])
    assert caught.value.code == "malformed_response"
    network = OpenAICompatibleAdapter(
        cfg,
        opener=FakeOpener(urllib.error.URLError("secret-token")),
        environ={"LLM_API_KEY": "secret-token"},
    )
    with pytest.raises(LLMError) as caught:
        network.complete([LLMMessage(role="user", content="x")])
    assert caught.value.code == "network_error"
    assert "secret-token" not in str(caught.value)
    timeout = OpenAICompatibleAdapter(
        cfg,
        opener=FakeOpener(urllib.error.URLError(TimeoutError("secret-token"))),
        environ={"LLM_API_KEY": "secret-token"},
    )
    with pytest.raises(LLMError) as caught:
        timeout.complete([LLMMessage(role="user", content="x")])
    assert caught.value.code == "timeout_exceeded"
    assert "secret-token" not in str(caught.value)


@pytest.mark.parametrize(
    "usage",
    [
        [],
        "not-an-object",
        {"prompt_tokens": True, "completion_tokens": 1},
        {"prompt_tokens": 1, "completion_tokens": False},
    ],
)
def test_adapter_rejects_malformed_usage_metadata(tmp_path: Path, usage: Any) -> None:
    cfg = _config(tmp_path, mode="live")
    payload = {
        "model": "provider-model",
        "choices": [{"message": {"content": '{"action":"final","output":{"value":"ok"}}'}}],
        "usage": usage,
    }
    adapter = OpenAICompatibleAdapter(
        cfg,
        opener=FakeOpener(json.dumps(payload).encode("utf-8")),
        environ={"LLM_API_KEY": "secret-token"},
    )
    with pytest.raises(LLMError) as caught:
        adapter.complete([LLMMessage(role="user", content="x")])
    assert caught.value.code == "malformed_response"


def test_runtime_cache_hit_miss_bad_key_and_corrupt_entry(tmp_path: Path) -> None:
    cache = EphemeralRuntimeCache(tmp_path / "cache")
    key = "a" * 64
    assert cache.get(key) is None
    saved = LLMResponse(content='{"action":"final"}', model="m", tokens_in=10, tokens_out=4, latency_ms=9)
    assert cache.set(key, saved) is True
    loaded = cache.get(key)
    assert loaded is not None and loaded.cache_hit is True
    assert loaded.content == saved.content
    assert (loaded.tokens_in, loaded.tokens_out, loaded.latency_ms) == (0, 0, 0)
    with pytest.raises(SecurityError):
        cache.get("../escape")

    (tmp_path / "cache" / f"{'b' * 64}.json").write_text("not-json", encoding="utf-8")
    assert cache.get("b" * 64) is None


def test_runtime_cache_unavailable_is_best_effort_and_cleans_temp_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocked_parent = tmp_path / "not-a-directory"
    blocked_parent.write_text("occupied", encoding="utf-8")
    cache = EphemeralRuntimeCache(blocked_parent / "cache")
    assert cache.get("c" * 64) is None
    assert cache.set("c" * 64, _response("response")) is False

    writable = EphemeralRuntimeCache(tmp_path / "writable")
    writable.cache_dir.mkdir()

    def fail_replace(*_args: Any) -> None:
        raise OSError("blocked")

    monkeypatch.setattr("app.agents.llm.os.replace", fail_replace)
    assert writable.set("d" * 64, _response("response")) is False
    assert list(writable.cache_dir.iterdir()) == []


def test_runtime_cache_is_opt_in_and_nonce_independent_between_runs(tmp_path: Path) -> None:
    cfg = _config(tmp_path, mode="live")
    cache = EphemeralRuntimeCache(tmp_path / "runtime")
    client = FakeClient([_response({"action": "final", "output": {"value": "cached"}})])
    first = run_agent(
        "worker",
        "Return the value.",
        {},
        OutputSchema,
        client=client,
        config=cfg,
        untrusted_data={"section": "same"},
        use_runtime_cache=True,
        runtime_cache=cache,
    )
    second = run_agent(
        "worker",
        "Return the value.",
        {},
        OutputSchema,
        client=client,
        config=cfg,
        untrusted_data={"section": "same"},
        use_runtime_cache=True,
        runtime_cache=cache,
    )
    assert first.status == second.status == "success"
    assert len(client.calls) == 1
    assert second.tokens_in == 0 and second.tokens_out == 0


def test_runtime_cache_separates_profiles(tmp_path: Path) -> None:
    cfg = _config(tmp_path, mode="live")
    cache = EphemeralRuntimeCache(tmp_path / "profile-cache")
    client = FakeClient(
        [
            _response({"action": "final", "output": {"value": "default"}}),
            _response({"action": "final", "output": {"value": "reasoning"}}),
        ]
    )
    default = run_agent(
        "worker", "Same request.", {}, OutputSchema, client=client, config=cfg,
        profile_name="default", use_runtime_cache=True, runtime_cache=cache,
    )
    reasoning = run_agent(
        "worker", "Same request.", {}, OutputSchema, client=client, config=cfg,
        profile_name="reasoning", use_runtime_cache=True, runtime_cache=cache,
    )
    assert default.output == {"value": "default"}
    assert reasoning.output == {"value": "reasoning"}
    assert len(client.calls) == 2


def test_runtime_cache_does_not_store_invalid_model_responses(tmp_path: Path) -> None:
    cfg = _agent_cfg(_config(tmp_path, mode="live"), max_repair_attempts=0)
    cache = EphemeralRuntimeCache(tmp_path / "invalid-cache")
    client = FakeClient(
        [
            _response("not-json"),
            _response({"action": "final", "output": {"value": "valid"}}),
        ]
    )
    first = run_agent(
        "worker", "Same request.", {}, OutputSchema, client=client, config=cfg,
        use_runtime_cache=True, runtime_cache=cache,
    )
    second = run_agent(
        "worker", "Same request.", {}, OutputSchema, client=client, config=cfg,
        use_runtime_cache=True, runtime_cache=cache,
    )
    assert first.error_code == "schema_validation_failed"
    assert second.status == "success"
    assert len(client.calls) == 2
