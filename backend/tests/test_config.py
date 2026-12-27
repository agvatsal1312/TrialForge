"""Tests for TrialForge YAML configuration and typed Pydantic loader."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.config import DEFAULT_CONFIG_PATH, load_config  # noqa: E402


def test_default_config_loads_and_matches_verified_ps03_facts() -> None:
    cfg = load_config(DEFAULT_CONFIG_PATH, env={})

    assert len(cfg.normalization.unit_allow_list) == 42
    assert len(cfg.normalization.sdtm_only_codelist_domain_map) == 10
    assert cfg.normalization.mandatory_global_forms == ["IC", "DM", "MH", "IE", "AE", "CM", "DS"]
    assert "SV" not in cfg.normalization.mandatory_global_forms
    assert len(cfg.normalization.dmp_runtime_placeholders) == 10
    assert "radioligand" in cfg.ta_ranking.rlt_gate_keywords
    assert "radio" not in cfg.ta_ranking.rlt_gate_keywords
    assert "radiotherapy" not in cfg.ta_ranking.rlt_gate_keywords
    assert cfg.llm.mode == "cached"
    assert cfg.llm.profiles["reasoning"].temperature is None
    assert cfg.agents.max_steps == 5
    assert cfg.agents.max_repair_attempts == 1
    assert len(cfg.config_hash()) == 64


def test_dta_placeholder_regex_excludes_lloq_uloq_and_commas() -> None:
    cfg = load_config(DEFAULT_CONFIG_PATH, env={})
    pattern = re.compile(cfg.normalization.dta_placeholder_regex)

    assert pattern.findall("Send to <Vendor name> for <STUDYID>") == ["<Vendor name>", "<STUDYID>"]
    assert pattern.findall("<LLOQ, >ULOQ, blank") == []
    assert pattern.findall("<LLOQ> and <ULOQ>") == []


def test_ver08_blinding_regex_matches_expected_terms() -> None:
    cfg = load_config(DEFAULT_CONFIG_PATH, env={})
    pattern = re.compile(cfg.verification.ver08_blinding_regex, re.IGNORECASE)

    assert pattern.search("Unblinded transfer required")
    assert pattern.search("Treatment assignment hidden")
    assert pattern.search("Match to placebo arm")
    assert not pattern.search("Standard weekly cumulative CSV export")


def test_env_and_dotenv_overrides(tmp_path: Path) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text("LLM_MODE=off\nTRIALFORGE_DB_PATH=/tmp/test.db\n", encoding="utf-8")

    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=dotenv)
    assert cfg.llm.mode == "off"
    assert cfg.paths.db_path == "/tmp/test.db"

    cfg_env = load_config(DEFAULT_CONFIG_PATH, env={"LLM_MODE": "live"}, dotenv_path=dotenv)
    assert cfg_env.llm.mode == "live"


def test_invalid_llm_mode_rejected() -> None:
    with pytest.raises(ValidationError):
        load_config(DEFAULT_CONFIG_PATH, env={"LLM_MODE": "turbo"})
