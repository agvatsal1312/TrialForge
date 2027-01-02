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

from app.core.normalize.text import fold_clinical_spelling_phrase, normalize_text

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_CONFIG_PATH = REPO_ROOT / "config" / "trialforge.yaml"

LLMMode = Literal["live", "off"]


class PathsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    data_dir: str
    library_dir: str
    protocols_dir: str
    collation_examples_dir: str
    db_path: str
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
    soft_boost_weight: float = Field(ge=0.0, le=0.5, allow_inf_nan=False)


class EntityThresholds(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reuse: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    modify: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _reuse_gte_modify(self) -> EntityThresholds:
        if self.reuse < self.modify:
            raise ValueError(f"reuse threshold ({self.reuse}) must be >= modify ({self.modify})")
        return self


class MatchingWeights(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lexical: float = Field(ge=0.0, allow_inf_nan=False)
    structured: float = Field(ge=0.0, allow_inf_nan=False)
    embedding: float = Field(ge=0.0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _non_embedding_positive(self) -> MatchingWeights:
        if self.lexical + self.structured <= 0:
            raise ValueError("lexical + structured weights must be > 0 for non-embedding modes")
        return self


class ThresholdsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    form: EntityThresholds
    field: EntityThresholds
    dta_bc: EntityThresholds
    dmp_item: EntityThresholds
    edit_check: EntityThresholds


class MatchingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    weights: MatchingWeights
    thresholds: ThresholdsConfig
    bc_synonyms: dict[str, list[str]] = Field(default_factory=dict)

    @field_validator("bc_synonyms")
    @classmethod
    def _no_duplicate_aliases_across_keys(cls, value: dict[str, list[str]]) -> dict[str, list[str]]:
        def _norm_key(raw: str) -> str:
            cleaned = re.sub(r"[^a-z0-9]+", " ", normalize_text(raw).lower()).strip()
            return fold_clinical_spelling_phrase(cleaned)

        def _variants(key: str) -> tuple[str, ...]:
            compact = key.replace(" ", "")
            if compact and compact != key and (" " not in key or len(compact) > 2):
                return (key, compact)
            return (key,)

        owner: dict[str, str] = {}
        for canon, aliases in value.items():
            canon_norm = _norm_key(canon)
            if not canon_norm:
                raise ValueError(f"bc_synonyms canonical key cannot be blank: {canon!r}")
            for variant in _variants(canon_norm):
                prev = owner.get(variant)
                if prev is not None and prev != canon_norm:
                    raise ValueError(
                        f"Duplicate bc_synonyms key {canon!r} collides with {prev!r}"
                    )
                owner[variant] = canon_norm
            for alias in aliases:
                alias_norm = _norm_key(alias)
                if not alias_norm:
                    raise ValueError(f"bc_synonyms alias for {canon!r} cannot be blank/punctuation-only: {alias!r}")
                if alias_norm == canon_norm or alias_norm.replace(" ", "") == canon_norm.replace(" ", ""):
                    raise ValueError(f"bc_synonyms self-alias {alias!r} is redundant for canonical key {canon!r}")
                for variant in _variants(alias_norm):
                    prev = owner.get(variant)
                    if prev is not None and prev != canon_norm:
                        raise ValueError(
                            f"Duplicate bc_synonyms alias {alias!r} mapped to both {prev!r} and {canon_norm!r}"
                        )
                    owner[variant] = canon_norm
        return value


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
    max_zip_ratio: float = Field(ge=1.0, le=200.0, allow_inf_nan=False)
    max_zip_entries: int = Field(ge=1, le=5000)
    allowed_extensions: list[str]


class ModelProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str
    model: str
    base_url: str | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0, allow_inf_nan=False)
    timeout_sec: int = Field(default=60, ge=5, le=600)


class LLMConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: LLMMode = "off"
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

    def cache_config_hash(self) -> str:
        """Return a SHA-256 hash excluding runtime/env-only fields for ephemeral `/data/cache/` keys."""
        data = self.model_dump(mode="json")
        data.pop("paths", None)
        data.pop("cors", None)
        data.pop("uploads", None)
        llm_data = data.get("llm")
        if isinstance(llm_data, dict):
            llm_data.pop("mode", None)
            profiles = llm_data.get("profiles")
            if isinstance(profiles, dict):
                for profile in profiles.values():
                    if isinstance(profile, dict):
                        profile.pop("timeout_sec", None)
                        profile.pop("base_url", None)
        agents_data = data.get("agents")
        if isinstance(agents_data, dict):
            agents_data.pop("timeout_sec", None)
        canonical = json.dumps(data, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _strip_inline_comment(value: str) -> str:
    in_quote: str | None = None
    for idx, ch in enumerate(value):
        if ch in ('"', "'") and (idx == 0 or value[idx - 1] != "\\"):
            if in_quote is None:
                in_quote = ch
            elif in_quote == ch:
                in_quote = None
        elif ch == "#" and in_quote is None and (idx == 0 or value[idx - 1].isspace()):
            return value[:idx].rstrip()
    return value


def _unquote_once(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        return value[1:-1]
    return value


def load_dotenv_file(dotenv_path: Path) -> dict[str, str]:
    """Minimal zero-dep `.env` reader (does not mutate `os.environ`)."""
    values: dict[str, str] = {}
    if not dotenv_path.is_file():
        return values
    for raw_line in dotenv_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export ") and line[7:].lstrip():
            line = line[7:].lstrip()
        key, val = line.split("=", 1)
        values[key.strip()] = _unquote_once(_strip_inline_comment(val.strip()))
    return values


def _non_blank(env: dict[str, str], key: str) -> str | None:
    raw = env.get(key)
    if raw is None:
        return None
    stripped = raw.strip()
    return stripped or None


def _apply_env_overrides(raw: dict[str, object], env: dict[str, str]) -> dict[str, object]:
    """Apply supported environment / `.env` overrides onto the parsed YAML dict."""
    updated = dict(raw)

    raw_paths = raw.get("paths")
    if isinstance(raw_paths, dict):
        paths = dict(raw_paths)
        data_dir = _non_blank(env, "TRIALFORGE_DATA_DIR")
        if data_dir is not None:
            old_data_dir = str(paths.get("data_dir", "")).rstrip("/\\")
            new_data_dir = data_dir.rstrip("/\\")
            paths["data_dir"] = data_dir
            for sub_key, suffix in (
                ("library_dir", "library"),
                ("protocols_dir", "protocols"),
                ("collation_examples_dir", "collation_examples"),
            ):
                cur = str(paths.get(sub_key, "")).replace("\\", "/")
                if old_data_dir and cur == f"{old_data_dir.replace(chr(92), '/')}/{suffix}":
                    paths[sub_key] = f"{new_data_dir}/{suffix}"
        db_path = _non_blank(env, "TRIALFORGE_DB_PATH")
        if db_path is not None:
            paths["db_path"] = db_path
        updated["paths"] = paths

    raw_llm = raw.get("llm")
    if isinstance(raw_llm, dict):
        llm = dict(raw_llm)
        llm_mode = _non_blank(env, "LLM_MODE")
        if llm_mode is not None:
            llm["mode"] = llm_mode.lower()
        default_profile = _non_blank(env, "LLM_DEFAULT_PROFILE")
        if default_profile is not None:
            llm["default_profile"] = default_profile
        updated["llm"] = llm

    return updated


def load_config(
    config_path: Path | None = None,
    *,
    env: dict[str, str] | None = None,
    dotenv_path: Path | None = None,
) -> TrialForgeConfig:
    """Load and validate TrialForge configuration from YAML + optional `.env` / env overrides."""
    merged_env = load_dotenv_file(dotenv_path or (REPO_ROOT / ".env"))
    merged_env.update(os.environ if env is None else env)
    env_cfg = _non_blank(merged_env, "TRIALFORGE_CONFIG")
    target = config_path or Path(env_cfg if env_cfg is not None else str(DEFAULT_CONFIG_PATH))
    if not target.is_file():
        raise FileNotFoundError(f"Configuration file not found: {target}")

    raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Configuration root must be a YAML mapping: {target}")

    merged = _apply_env_overrides(raw, merged_env)
    return TrialForgeConfig.model_validate(merged)


@lru_cache(maxsize=1)
def get_config() -> TrialForgeConfig:
    """Cached singleton accessor for runtime dependencies."""
    return load_config()
