"""Typed configuration loader for TrialForge (`config/trialforge.yaml` + `.env` overrides)."""

from __future__ import annotations

import hashlib
import json
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_CONFIG_PATH = REPO_ROOT / "config" / "trialforge.yaml"

LLMMode = Literal["live", "cached", "off"]


class PathsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    data_dir: str
    library_dir: str
    protocols_dir: str
    collation_examples_dir: str
    db_path: str
    golden_cache_dir: str
    runtime_cache_dir: str


class LibraryFilesConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ecrf: str
    cdash: str
    edit_checks: str
    dmp: str
    report_list: str
    dta: str
    sdtm: str


class NormalizationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    placeholder_codes: list[str]
    mandatory_global_forms: list[str]
    unit_allow_list: list[str]
    sdtm_only_codelist_domain_map: dict[str, list[str]]
    dmp_runtime_placeholders: list[str]
    dmp_primary_domain_aliases: dict[str, str]
    dta_placeholder_regex: str

    @field_validator("dta_placeholder_regex")
    @classmethod
    def _validate_regex(cls, value: str) -> str:
        re.compile(value)
        return value


class TARankingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ta_to_library_level: dict[str, list[str]]
    rlt_gate_keywords: list[str]
    soft_boost_weight: float = Field(ge=0.0, le=0.5)


class EntityThresholds(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reuse: float = Field(ge=0.0, le=1.0)
    modify: float = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _reuse_gte_modify(self) -> EntityThresholds:
        if self.reuse < self.modify:
            raise ValueError(f"reuse threshold ({self.reuse}) must be >= modify ({self.modify})")
        return self


class MatchingWeights(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lexical: float = Field(ge=0.0)
    structured: float = Field(ge=0.0)
    embedding: float = Field(ge=0.0)


class MatchingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    weights: MatchingWeights
    thresholds: dict[str, EntityThresholds]


class VerificationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ver08_blinding_attributes: list[str]
    ver08_blinding_regex: str
    lineage_max_depth: int = Field(ge=1, le=32)

    @field_validator("ver08_blinding_regex")
    @classmethod
    def _validate_regex(cls, value: str) -> str:
        re.compile(value, re.IGNORECASE)
        return value


class UploadsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_json_mb: int = Field(ge=1, le=200)
    max_docx_mb: int = Field(ge=1, le=200)
    max_zip_ratio: float = Field(ge=1.0, le=200.0)
    max_zip_entries: int = Field(ge=1, le=5000)
    allowed_extensions: list[str]


class ModelProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str
    model: str
    base_url: str | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    timeout_sec: int = Field(default=60, ge=5, le=600)


class LLMConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: LLMMode = "cached"
    default_profile: str = "default"
    profiles: dict[str, ModelProfile]

    @model_validator(mode="after")
    def _default_profile_exists(self) -> LLMConfig:
        if self.default_profile not in self.profiles:
            raise ValueError(f"default_profile {self.default_profile!r} not found in profiles")
        return self


class AgentsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_steps: int = Field(ge=1, le=20)
    max_tool_calls_per_step: int = Field(ge=1, le=20)
    max_tool_output_chars: int = Field(ge=200, le=100_000)
    max_repair_attempts: int = Field(ge=0, le=5)
    max_tokens_per_run: int = Field(ge=500, le=200_000)
    timeout_sec: int = Field(ge=5, le=600)


class CORSConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allowed_origins: list[str]


class TrialForgeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paths: PathsConfig
    library_files: LibraryFilesConfig
    normalization: NormalizationConfig
    ta_ranking: TARankingConfig
    matching: MatchingConfig
    verification: VerificationConfig
    uploads: UploadsConfig
    llm: LLMConfig
    agents: AgentsConfig
    cors: CORSConfig

    def config_hash(self) -> str:
        """Return a stable SHA-256 hash of the resolved configuration."""
        canonical = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def load_dotenv_file(dotenv_path: Path) -> dict[str, str]:
    """Minimal zero-dep `.env` reader (does not mutate `os.environ`)."""
    values: dict[str, str] = {}
    if not dotenv_path.is_file():
        return values
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        values[key.strip()] = val.strip().strip('"').strip("'")
    return values


def _apply_env_overrides(raw: dict[str, object], env: dict[str, str]) -> dict[str, object]:
    """Apply supported environment / `.env` overrides onto the parsed YAML dict."""
    paths = dict(raw.get("paths", {}))  # type: ignore[arg-type]
    llm = dict(raw.get("llm", {}))  # type: ignore[arg-type]

    if "TRIALFORGE_DATA_DIR" in env:
        paths["data_dir"] = env["TRIALFORGE_DATA_DIR"]
    if "TRIALFORGE_DB_PATH" in env:
        paths["db_path"] = env["TRIALFORGE_DB_PATH"]
    if "LLM_MODE" in env:
        llm["mode"] = env["LLM_MODE"].strip().lower()
    if "LLM_DEFAULT_PROFILE" in env:
        llm["default_profile"] = env["LLM_DEFAULT_PROFILE"].strip()

    updated = dict(raw)
    updated["paths"] = paths
    updated["llm"] = llm
    return updated


def load_config(
    config_path: Path | None = None,
    *,
    env: dict[str, str] | None = None,
    dotenv_path: Path | None = None,
) -> TrialForgeConfig:
    """Load and validate TrialForge configuration from YAML + optional `.env` / env overrides."""
    target = config_path or Path(os.environ.get("TRIALFORGE_CONFIG", str(DEFAULT_CONFIG_PATH)))
    if not target.is_file():
        raise FileNotFoundError(f"Configuration file not found: {target}")

    raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Configuration root must be a YAML mapping: {target}")

    merged_env = load_dotenv_file(dotenv_path or (REPO_ROOT / ".env"))
    merged_env.update(os.environ if env is None else env)
    merged = _apply_env_overrides(raw, merged_env)
    return TrialForgeConfig.model_validate(merged)


@lru_cache(maxsize=1)
def get_config() -> TrialForgeConfig:
    """Cached singleton accessor for runtime dependencies."""
    return load_config()
