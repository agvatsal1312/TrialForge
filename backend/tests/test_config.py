"""Tests for TrialForge YAML configuration and typed Pydantic loader."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.config import (  # noqa: E402
    DEFAULT_CONFIG_PATH,
    EntityThresholds,
    MatchingWeights,
    load_config,
    load_dotenv_file,
)


def _no_dotenv(tmp_path: Path) -> Path:
    return tmp_path / "nonexistent.env"


def test_default_config_loads_and_matches_verified_ps03_facts(tmp_path: Path) -> None:
    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=_no_dotenv(tmp_path))

    assert len(cfg.normalization.unit_allow_list) == 42
    assert len(cfg.normalization.sdtm_only_codelist_domain_map) == 10
    assert cfg.normalization.mandatory_global_forms == ["IC", "DM", "MH", "IE", "AE", "CM", "DS"]
    assert "SV" not in cfg.normalization.mandatory_global_forms
    assert len(cfg.normalization.dmp_runtime_placeholders) == 10
    assert "radioligand" in cfg.ta_ranking.rlt_gate_keywords
    assert "radio" not in cfg.ta_ranking.rlt_gate_keywords
    assert "radiotherapy" not in cfg.ta_ranking.rlt_gate_keywords
    assert cfg.llm.mode == "off"
    assert not hasattr(cfg.paths, "golden_cache_dir")
    assert cfg.llm.profiles["reasoning"].temperature is None
    assert cfg.agents.max_steps == 5
    assert cfg.agents.max_repair_attempts == 1
    assert len(cfg.config_hash()) == 64


def test_dta_placeholder_regex_excludes_lloq_uloq_and_commas(tmp_path: Path) -> None:
    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=_no_dotenv(tmp_path))
    pattern = re.compile(cfg.normalization.dta_placeholder_regex)

    assert pattern.findall("Send to <Vendor name> for <STUDYID>") == ["<Vendor name>", "<STUDYID>"]
    assert pattern.findall("<LLOQ, >ULOQ, blank") == []
    assert pattern.findall("<LLOQ> and <ULOQ>") == []
    assert pattern.findall("<lloq> and <uloq>") == []


def test_ver08_blinding_regex_matches_expected_terms(tmp_path: Path) -> None:
    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=_no_dotenv(tmp_path))
    pattern = re.compile(cfg.verification.ver08_blinding_regex, re.IGNORECASE)

    assert pattern.search("Unblinded transfer required")
    assert pattern.search("Treatment assignment hidden")
    assert pattern.search("Match to placebo arm")
    assert not pattern.search("Standard weekly cumulative CSV export")


def test_env_and_dotenv_overrides(tmp_path: Path) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text("LLM_MODE=live\nTRIALFORGE_DB_PATH=/tmp/test.db\n", encoding="utf-8")

    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=dotenv)
    assert cfg.llm.mode == "live"
    assert cfg.paths.db_path == "/tmp/test.db"

    cfg_env = load_config(DEFAULT_CONFIG_PATH, env={"LLM_MODE": "off"}, dotenv_path=dotenv)
    assert cfg_env.llm.mode == "off"


def test_blank_env_vars_and_data_dir_subpaths(tmp_path: Path) -> None:
    base = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=_no_dotenv(tmp_path))
    cfg = load_config(
        DEFAULT_CONFIG_PATH,
        env={
            "LLM_MODE": "   ",
            "LLM_DEFAULT_PROFILE": "",
            "TRIALFORGE_DB_PATH": "",
            "TRIALFORGE_CONFIG": "",
            "TRIALFORGE_DATA_DIR": "/custom/ps03",
        },
        dotenv_path=_no_dotenv(tmp_path),
    )
    assert cfg.llm.mode == base.llm.mode
    assert cfg.llm.default_profile == base.llm.default_profile
    assert cfg.paths.db_path == base.paths.db_path
    assert cfg.paths.data_dir == "/custom/ps03"
    assert cfg.paths.library_dir == "/custom/ps03/library"
    assert cfg.paths.protocols_dir == "/custom/ps03/protocols"
    assert cfg.paths.collation_examples_dir == "/custom/ps03/collation_examples"

    # Explicit non-default sub-path must NOT be clobbered by TRIALFORGE_DATA_DIR.
    raw = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    raw["paths"]["library_dir"] = "/pinned/lib"
    custom_yaml = tmp_path / "custom.yaml"
    custom_yaml.write_text(yaml.safe_dump(raw), encoding="utf-8")
    cfg_pinned = load_config(
        None,
        env={"TRIALFORGE_CONFIG": str(custom_yaml), "TRIALFORGE_DATA_DIR": "/other"},
        dotenv_path=_no_dotenv(tmp_path),
    )
    assert cfg_pinned.paths.data_dir == "/other"
    assert cfg_pinned.paths.library_dir == "/pinned/lib"


def test_dotenv_bom_export_inline_comments_and_quotes(tmp_path: Path) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_bytes(
        b"\xef\xbb\xbfLLM_MODE=off # local dev\n"
        b"export TRIALFORGE_DB_PATH=/tmp/x.db\n"
        b'UNMATCHED="abc\n'
        b"NESTED=\"'val'\"\n"
    )
    parsed = load_dotenv_file(dotenv)
    assert parsed["LLM_MODE"] == "off"
    assert parsed["TRIALFORGE_DB_PATH"] == "/tmp/x.db"
    assert parsed["UNMATCHED"] == '"abc'
    assert parsed["NESTED"] == "'val'"


def test_cache_config_hash_ignores_runtime_fields(tmp_path: Path) -> None:
    base = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=_no_dotenv(tmp_path))
    live = load_config(
        DEFAULT_CONFIG_PATH,
        env={"LLM_MODE": "live", "TRIALFORGE_DB_PATH": "/other/app.db", "TRIALFORGE_DATA_DIR": "/x"},
        dotenv_path=_no_dotenv(tmp_path),
    )
    assert base.config_hash() != live.config_hash()
    assert base.cache_config_hash() == live.cache_config_hash()


def test_validation_guards(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        load_config(DEFAULT_CONFIG_PATH, env={"LLM_MODE": "turbo"}, dotenv_path=_no_dotenv(tmp_path))
    with pytest.raises(ValidationError):
        load_config(DEFAULT_CONFIG_PATH, env={"LLM_MODE": "cached"}, dotenv_path=_no_dotenv(tmp_path))
    with pytest.raises(ValidationError):
        EntityThresholds(reuse=0.4, modify=0.6)
    with pytest.raises(ValidationError):
        MatchingWeights(lexical=0.0, structured=0.0, embedding=0.5)
    with pytest.raises(ValidationError):
        MatchingWeights(lexical=float("inf"), structured=0.1, embedding=0.0)

    raw = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    raw["matching"]["thresholds"]["forms"] = raw["matching"]["thresholds"].pop("form")
    bad_yaml = tmp_path / "bad_thresh.yaml"
    bad_yaml.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ValidationError):
        load_config(bad_yaml, env={}, dotenv_path=_no_dotenv(tmp_path))

    null_yaml = tmp_path / "null_paths.yaml"
    null_raw = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    null_raw["paths"] = None
    null_yaml.write_text(yaml.safe_dump(null_raw), encoding="utf-8")
    with pytest.raises(ValidationError):
        load_config(null_yaml, env={}, dotenv_path=_no_dotenv(tmp_path))

    legacy_yaml = tmp_path / "legacy_cache.yaml"
    legacy_raw = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    legacy_raw["paths"]["golden_cache_dir"] = "golden_cache"
    legacy_yaml.write_text(yaml.safe_dump(legacy_raw), encoding="utf-8")
    with pytest.raises(ValidationError):
        load_config(legacy_yaml, env={}, dotenv_path=_no_dotenv(tmp_path))

    # YAML 1.1 parses unquoted `off` as boolean False; must fail closed rather than silently accept.
    bool_mode_yaml = tmp_path / "bool_mode.yaml"
    bool_mode_yaml.write_text(
        DEFAULT_CONFIG_PATH.read_text(encoding="utf-8").replace('mode: "off"', "mode: off"),
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        load_config(bool_mode_yaml, env={}, dotenv_path=_no_dotenv(tmp_path))


def test_dmp_aliases_cover_real_library_when_present(tmp_path: Path) -> None:
    lib_dir = REPO_ROOT / "data" / "ps03" / "library"
    if not lib_dir.is_dir():
        pytest.skip("data/ps03/library not present locally")

    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=_no_dotenv(tmp_path))
    dmp = json.loads((lib_dir / "Library_Data_Management_Plan.json").read_text(encoding="utf-8"))
    sdtm = json.loads((lib_dir / "Library_SDTM_Metadata.json").read_text(encoding="utf-8"))
    ecrf = json.loads((lib_dir / "Library_eCRF_Specification.json").read_text(encoding="utf-8"))

    d_cols = [c["name"] for c in dmp["columns"]]
    s_cols = [c["name"] for c in sdtm["columns"]]
    e_cols = [c["name"] for c in ecrf["columns"]]

    sdtm_domains = {
        row["DATASET"]
        for r in sdtm["rows"]
        if (row := dict(zip(s_cols, r, strict=True)))["SOURCE_SHEET"] == "Datasets"
    }
    ecrf_forms = {
        row["FORMOID"]
        for r in ecrf["rows"]
        if (row := dict(zip(e_cols, r, strict=True)))["SOURCE_SHEET"] == "Forms"
    }
    dmp_domains = {dict(zip(d_cols, r, strict=True))["PRIMARYDOMAIN"] for r in dmp["rows"]}

    aliases = cfg.normalization.dmp_primary_domain_aliases
    unresolved = {d for d in dmp_domains if d not in sdtm_domains and d not in ecrf_forms and d not in aliases}
    unused_aliases = set(aliases) - (dmp_domains - sdtm_domains)
    assert unresolved == set()
    assert unused_aliases == set()
