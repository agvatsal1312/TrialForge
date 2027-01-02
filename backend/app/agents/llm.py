"""Small OpenAI-compatible HTTP adapter and opt-in ephemeral response cache."""

from __future__ import annotations

import json
import logging
import os
import re
import stat
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from app.config import TrialForgeConfig, get_config
from app.core.security import SecurityError, assert_safe_path

logger = logging.getLogger(__name__)
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class LLMMessage(BaseModel):
    """A chat message sent to an OpenAI-compatible endpoint."""

    model_config = ConfigDict(extra="forbid")

    role: str
    content: str


class LLMResponse(BaseModel):
    """Normalized response and usage metadata from an LLM provider."""

    model_config = ConfigDict(extra="forbid")

    content: str
    model: str
    tokens_in: int = Field(default=0, ge=0)
    tokens_out: int = Field(default=0, ge=0)
    latency_ms: int = Field(default=0, ge=0)
    cache_hit: bool = False


class LLMError(Exception):
    """Safe, typed adapter failure that never includes request headers or credentials."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class LLMClient(Protocol):
    """Minimal interface that makes runner tests independent of live providers."""

    def complete(
        self,
        messages: Sequence[LLMMessage],
        *,
        profile_name: str | None = None,
        remaining_run_budget: float | None = None,
    ) -> LLMResponse: ...


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Block redirects so an Authorization header cannot be forwarded to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: N802
        return None


class OpenAICompatibleAdapter:
    """OpenAI chat-completions adapter using only the Python standard library."""

    def __init__(
        self,
        config: TrialForgeConfig | None = None,
        *,
        profile_name: str | None = None,
        opener=None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self.config = config or get_config()
        self.profile_name = profile_name
        self._opener = opener or urllib.request.build_opener(_NoRedirectHandler())
        self._environ = os.environ if environ is None else environ

    @staticmethod
    def _validate_base_url(base_url: str) -> str:
        if any(ord(char) <= 0x20 or char.isspace() for char in base_url):
            raise LLMError("invalid_base_url", "The configured LLM endpoint URL is invalid.")
        try:
            parsed = urlsplit(base_url)
            _ = parsed.port
        except ValueError as exc:
            raise LLMError("invalid_base_url", "The configured LLM endpoint URL is invalid.") from exc
        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise LLMError("invalid_base_url", "The configured LLM endpoint URL must be an HTTP(S) base URL.")
        return base_url.rstrip("/")

    def complete(
        self,
        messages: Sequence[LLMMessage],
        *,
        profile_name: str | None = None,
        remaining_run_budget: float | None = None,
    ) -> LLMResponse:
        selected_profile = profile_name or self.profile_name or self.config.llm.default_profile
        profile = self.config.llm.profiles.get(selected_profile)
        if profile is None:
            raise LLMError("unknown_profile", "The requested LLM profile is not configured.")
        if profile.provider != "openai_compatible":
            raise LLMError("unsupported_provider", "The configured provider is not OpenAI-compatible.")
        if remaining_run_budget is not None and remaining_run_budget <= 0:
            raise LLMError("timeout_exceeded", "The agent run time budget has expired.")

        base_url = self._validate_base_url(profile.base_url or "https://api.openai.com/v1")
        api_key = self._environ.get("LLM_API_KEY", "").strip() or self._environ.get("OPENAI_API_KEY", "").strip()
        if not api_key:
            raise LLMError("missing_api_key", "No LLM API key is configured in the environment.")

        request_data: dict[str, object] = {
            "model": profile.model,
            "messages": [message.model_dump(mode="json") for message in messages],
        }
        if profile.temperature is not None:
            request_data["temperature"] = profile.temperature
        endpoint = f"{base_url}/chat/completions"
        try:
            request = urllib.request.Request(
                endpoint,
                data=json.dumps(request_data, ensure_ascii=False).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                method="POST",
            )
        except (TypeError, ValueError):
            raise LLMError("invalid_base_url", "The configured LLM endpoint URL is invalid.") from None
        timeout = float(profile.timeout_sec)
        if remaining_run_budget is not None:
            timeout = min(timeout, remaining_run_budget)
        started = time.monotonic()
        try:
            with self._opener.open(request, timeout=timeout) as response:
                raw = response.read(_MAX_RESPONSE_BYTES + 1)
            if len(raw) > _MAX_RESPONSE_BYTES:
                raise LLMError("response_too_large", "The LLM response exceeded the allowed size.")
        except LLMError:
            raise
        except urllib.error.HTTPError as exc:
            code = "redirect_blocked" if 300 <= exc.code < 400 else "http_error"
            raise LLMError(code, f"The LLM endpoint returned HTTP {exc.code}.") from None
        except (TimeoutError, urllib.error.URLError) as exc:
            if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, TimeoutError):
                code = "timeout_exceeded"
            elif isinstance(exc, TimeoutError):
                code = "timeout_exceeded"
            else:
                code = "network_error"
            raise LLMError(code, "The LLM endpoint could not be reached.") from None
        except OSError:
            raise LLMError("network_error", "The LLM endpoint could not be reached.") from None
        except Exception:
            raise LLMError("network_error", "The LLM endpoint could not be reached.") from None

        try:
            payload = json.loads(raw)
            choice = payload["choices"][0]
            content = choice["message"]["content"]
            usage = payload.get("usage", {})
            if not isinstance(content, str):
                raise TypeError("content is not text")
            if not isinstance(usage, dict):
                raise TypeError("usage is not an object")
            tokens_in = usage.get("prompt_tokens", 0)
            tokens_out = usage.get("completion_tokens", 0)
            if (
                isinstance(tokens_in, bool)
                or not isinstance(tokens_in, int)
                or tokens_in < 0
                or isinstance(tokens_out, bool)
                or not isinstance(tokens_out, int)
                or tokens_out < 0
            ):
                raise TypeError("usage token counts are invalid")
            model = payload.get("model")
            if not isinstance(model, str) or not model:
                model = profile.model
        except (KeyError, IndexError, TypeError, ValueError):
            raise LLMError("malformed_response", "The LLM endpoint returned an invalid response.") from None

        return LLMResponse(
            content=content,
            model=model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=max(0, int((time.monotonic() - started) * 1000)),
        )


class EphemeralRuntimeCache:
    """Best-effort atomic cache for live-session responses; entries stay under runtime data."""

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = Path(cache_dir)

    def _path_for(self, input_hash: str) -> Path:
        if not _HASH_RE.fullmatch(input_hash):
            raise SecurityError("Invalid runtime cache key.")
        filename = f"{input_hash}.json"
        assert_safe_path(filename, base_dir=self.cache_dir)
        return self.cache_dir / filename

    def get(self, input_hash: str) -> LLMResponse | None:
        path = self._path_for(input_hash)
        try:
            if not path.is_file():
                return None
            raw = json.loads(path.read_text(encoding="utf-8"))
            cached = LLMResponse.model_validate(raw)
            return cached.model_copy(update={"tokens_in": 0, "tokens_out": 0, "latency_ms": 0, "cache_hit": True})
        except (OSError, ValueError, TypeError):
            logger.warning("Ignoring unreadable or corrupt runtime LLM cache entry.")
            return None

    def set(self, input_hash: str, response: LLMResponse) -> bool:
        path = self._path_for(input_hash)
        temp_path: str | None = None
        fd: int | None = None
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            fd, temp_path = tempfile.mkstemp(prefix=".llm-cache-", suffix=".tmp", dir=self.cache_dir)
            os.chmod(temp_path, stat.S_IRUSR | stat.S_IWUSR)
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
                fd = None
                json.dump(response.model_dump(mode="json"), stream, ensure_ascii=False, separators=(",", ":"))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_path, path)
            temp_path = None
            return True
        except OSError:
            logger.warning("Runtime LLM cache is unavailable; continuing without cache.")
            return False
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if temp_path is not None:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass
