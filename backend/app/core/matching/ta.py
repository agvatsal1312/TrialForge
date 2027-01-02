"""Soft therapeutic-area (TA) ranking boost and strict RLT keyword gate."""

from __future__ import annotations

import re
from functools import lru_cache

from pydantic import BaseModel, Field

from app.config import TrialForgeConfig, get_config
from app.core.normalize.text import normalize_text

_RLT_LEVEL = "Radioligand Therapies"


class TABoostResult(BaseModel):
    """Resolved soft TA boost policy for a single protocol (never hard-blocks cross-TA matches)."""

    therapeutic_area: str | None = None
    boosted_levels: list[str] = Field(default_factory=list)
    soft_boost_weight: float = 0.0
    unmapped_ta: bool = False
    rlt_gated_in: bool = False
    rlt_matched_keywords: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


@lru_cache(maxsize=64)
def _compile_keyword_pattern(normalized_keyword: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w){re.escape(normalized_keyword)}(?!\w)", re.IGNORECASE)


def resolve_ta_boost(
    therapeutic_area: str | None,
    protocol_text: str | None = None,
    *,
    config: TrialForgeConfig | None = None,
) -> TABoostResult:
    """Resolve soft TA library-level boosts and strict RLT gating from config.

    - Soft boost only: never drops or hard-blocks cross-TA library candidates.
    - ``Radioligand Therapies`` is added ONLY for ``Oncology`` studies whose protocol
      text/activities match whole-word/phrase entries in ``cfg.ta_ranking.rlt_gate_keywords``.
    - Blank or unmapped TAs (including ``[]`` mappings like ``Infectious Diseases``)
      boost nothing beyond ``Global`` and return ``unmapped_ta=True`` with a warning.
    """
    cfg = config or get_config()
    ta_cfg = cfg.ta_ranking
    ta_clean = normalize_text(therapeutic_area) or None

    lookup = {normalize_text(k).lower(): list(v) for k, v in ta_cfg.ta_to_library_level.items()}
    mapped = lookup.get(ta_clean.lower()) if ta_clean else None

    if not ta_clean or mapped is None or len(mapped) == 0:
        if not ta_clean:
            warning = (
                "Blank/missing therapeutic area; boosting Global only "
                "(cross-TA matches remain enabled with cross_ta_warning)."
            )
        else:
            warning = (
                f"Unmapped therapeutic area {ta_clean!r}; boosting Global only "
                "(cross-TA matches remain enabled with cross_ta_warning)."
            )
        return TABoostResult(
            therapeutic_area=ta_clean,
            boosted_levels=[],
            soft_boost_weight=ta_cfg.soft_boost_weight,
            unmapped_ta=True,
            warnings=[warning],
        )

    boosted: list[str] = []
    seen: set[str] = set()
    for level in mapped:
        norm = normalize_text(level)
        if norm and norm.lower() not in seen:
            boosted.append(norm)
            seen.add(norm.lower())

    rlt_hits: list[str] = []
    rlt_gated_in = False
    if "oncology" in seen and protocol_text:
        norm_text = normalize_text(protocol_text).lower()
        for raw_kw in ta_cfg.rlt_gate_keywords:
            norm_kw = normalize_text(raw_kw).lower()
            if norm_kw and _compile_keyword_pattern(norm_kw).search(norm_text):
                rlt_hits.append(raw_kw)
        if rlt_hits and _RLT_LEVEL.lower() not in seen:
            boosted.append(_RLT_LEVEL)
            seen.add(_RLT_LEVEL.lower())
            rlt_gated_in = True

    return TABoostResult(
        therapeutic_area=ta_clean,
        boosted_levels=boosted,
        soft_boost_weight=ta_cfg.soft_boost_weight,
        unmapped_ta=False,
        rlt_gated_in=rlt_gated_in,
        rlt_matched_keywords=rlt_hits,
        warnings=[],
    )


def evaluate_candidate_ta(
    library_level: str | None,
    is_shared: bool,
    ta_result: TABoostResult,
) -> tuple[bool, bool, int]:
    """Classify a candidate's TA scope relative to ``ta_result``.

    Returns ``(apply_boost, cross_ta_warning, tier_rank)`` where ``tier_rank`` orders
    deterministic tie-breaks: ``0`` = Global / unrestricted shared, ``1`` = boosted TA,
    ``2`` = cross-TA (including orphan non-shared rows with blank ``library_level``).
    """
    if is_shared:
        return (False, False, 0)
    level_clean = normalize_text(library_level)
    if level_clean.lower() == "global":
        return (False, False, 0)
    if not level_clean:
        return (False, True, 2)
    boosted_lower = {lvl.lower() for lvl in ta_result.boosted_levels}
    if level_clean.lower() in boosted_lower:
        return (True, False, 1)
    return (False, True, 2)
