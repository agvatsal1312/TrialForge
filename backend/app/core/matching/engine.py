"""Hybrid Library matching engine with exact pre-pass, soft TA boost, and full provenance."""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from app.config import EntityThresholds, TrialForgeConfig, get_config
from app.core.ingest.usdm import ParsedProtocol
from app.core.matching.scorer import (
    BM25Index,
    _specimen_matrix,
    build_synonym_lookup,
    canonicalize_test_code,
    compute_structured_score,
    detect_structural_deltas,
    has_query_structured_features,
    normalize_for_match,
    normalize_tokens,
    resolve_weights,
)
from app.core.matching.ta import TABoostResult, evaluate_candidate_ta, resolve_ta_boost
from app.core.normalize.library import LibraryBundle, parse_dta_specialization
from app.core.normalize.text import normalize_text

logger = logging.getLogger(__name__)

EntityType = Literal["form", "field", "dta_bc", "dmp_item", "edit_check"]
Classification = Literal["Reused", "Reused with modification", "New"]
MatchMethod = Literal["exact", "hybrid"]
EmbeddingSimilarityFn = Callable[[str, str], float]

_BORDERLINE_BAND = 0.05
_CLOSE_TIE_BAND = 0.03
_MIN_KEYWORD_EXACT_LEN = 4
_MIN_EMBEDDING_BOOST_EVIDENCE = 0.20
_DEFAULT_LIBRARY_VERSION = "1.0"
_LABEL_BM25_WEIGHT = 0.55
_FULL_BM25_WEIGHT = 0.45
_RLT_STRUCTURED_ENTITY_TYPES: frozenset[str] = frozenset({"objective", "endpoint", "study_intervention"})


class StructuralDelta(BaseModel):
    """Explicit difference between protocol requirement and matched Library item."""

    field: str
    protocol_value: str | None = None
    library_value: str | None = None


class MatchQuery(BaseModel):
    """Canonical query representing a protocol entity to match against a Library corpus."""

    query_id: str
    label: str
    entity_type: EntityType
    protocol_source_ids: list[str] = Field(default_factory=list)
    description: str | None = None
    keywords: str | None = None
    cdash_variable: str | None = None
    proposed_test_code: str | None = None
    sdtm_domain: str | None = None
    specimen: str | None = None
    unit: str | None = None
    data_source: str | None = None
    is_log: bool | None = None
    extra_text: str | None = None


class LibraryCandidate(BaseModel):
    """Normalized Library candidate row eligible for hybrid matching."""

    library_id: str
    label: str
    library_version: str = _DEFAULT_LIBRARY_VERSION
    library_level: str | None = None
    is_shared: bool = False
    description: str | None = None
    keywords: str | None = None
    cdash_variable: str | None = None
    proposed_test_code: str | None = None
    sdtm_domain: str | None = None
    specimen: str | None = None
    unit: str | None = None
    data_source: str | None = None
    is_log: bool | None = None
    extra_text: str | None = None
    source_sheet: str | None = None
    parent_dta_id: str | None = None


class CandidateScore(BaseModel):
    """Transparent score breakdown for a single evaluated Library candidate."""

    library_id: str
    label: str
    library_version: str
    library_level: str | None = None
    is_shared: bool = False
    score: float
    raw_score: float
    lexical_score: float
    structured_score: float | None = None
    embedding_score: float | None = None
    ta_boost: float = 0.0
    active_weights: dict[str, float] = Field(default_factory=dict)
    match_method: MatchMethod
    match_quality_rank: int = 3
    cross_ta_warning: bool = False
    tier_rank: int = 0
    exact_reasons: list[str] = Field(default_factory=list)
    deltas: list[StructuralDelta] = Field(default_factory=list)


class MatchResult(BaseModel):
    """Full provenance envelope for a single protocol-to-Library match decision."""

    query_id: str
    query_label: str
    entity_type: EntityType
    protocol_source_ids: list[str] = Field(default_factory=list)
    library_item_id: str | None = None
    library_version: str | None = None
    library_level: str = "Study"
    classification: Classification
    score: float
    raw_score: float
    lexical_score: float
    structured_score: float | None = None
    embedding_score: float | None = None
    ta_boost: float = 0.0
    active_weights: dict[str, float] = Field(default_factory=dict)
    match_method: MatchMethod
    cross_ta_warning: bool = False
    needs_reconciler: bool = False
    library_candidate: bool | None = None
    diff_from_library: list[StructuralDelta] = Field(default_factory=list)
    rationale: str
    top_candidates: list[CandidateScore] = Field(default_factory=list)
    review_status: Literal["Needs review"] = "Needs review"


class ActivityFormLink(BaseModel):
    """Single edge in the M:N activity <-> eCRF form mapping."""

    activity_id: str
    activity_name: str
    form_oid: str
    form_name: str
    is_primary: bool
    classification: Classification
    score: float
    raw_score: float
    match_method: MatchMethod
    cross_ta_warning: bool = False
    needs_reconciler: bool = False
    diff_from_library: list[StructuralDelta] = Field(default_factory=list)


class ActivityFormMatchResult(BaseModel):
    """Complete M:N activity <-> eCRF form matching output for a parsed protocol."""

    ta_boost: TABoostResult
    activity_results: list[MatchResult] = Field(default_factory=list)
    links: list[ActivityFormLink] = Field(default_factory=list)
    activities_to_forms: dict[str, list[str]] = Field(default_factory=dict)
    forms_to_activities: dict[str, list[str]] = Field(default_factory=dict)


@dataclass(frozen=True)
class _IndexedCandidate:
    candidate: LibraryCandidate
    full_text: str
    norm_label: str
    norm_label_tokens: frozenset[str]
    norm_keywords: frozenset[str]
    canon_test_code: str | None
    canon_cdash: str | None
    specimen_matrix: str | None


def _split_keywords(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [part.strip() for part in raw.replace(",", ";").split(";") if part.strip()]


def _compose_text(
    label: str,
    description: str | None,
    keywords: str | None,
    cdash_variable: str | None,
    canonical_code: str | None,
    extra_text: str | None,
) -> str:
    parts = [label, description or "", keywords or "", cdash_variable or "", canonical_code or "", extra_text or ""]
    return " ".join(p for p in parts if p).strip()


def _parse_bool_flag(raw: object) -> bool | None:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int) and raw in (0, 1):
        return bool(raw)
    if isinstance(raw, str):
        val = normalize_text(raw).lower()
        if val in ("yes", "y", "true", "1"):
            return True
        if val in ("no", "n", "false", "0"):
            return False
    return None


def _thresholds_for(entity_type: EntityType, cfg: TrialForgeConfig) -> EntityThresholds:
    return getattr(cfg.matching.thresholds, entity_type)


def _safe_embedding_similarity(
    fn: EmbeddingSimilarityFn,
    query_text: str,
    candidate_text: str,
) -> float | None:
    """Invoke optional live embedding similarity, clamping to ``[0.0, 1.0]``.

    On callback exceptions (``ValueError``, ``TypeError``, ``RuntimeError``, ``OSError``)
    or non-finite outputs (``NaN``/``inf``), gracefully returns ``None`` so the scorer
    renormalizes active weights without crashing or silently corrupting scores.
    """
    try:
        raw = float(fn(query_text, candidate_text))
    except (ValueError, TypeError, RuntimeError, OSError):
        return None
    if not math.isfinite(raw):
        return None
    return max(0.0, min(1.0, raw))


def _is_placeholder_text(norm_value: str, placeholder_norms: set[str]) -> bool:
    return bool(norm_value) and norm_value in placeholder_norms


def _match_quality_rank(exact_reasons: list[str]) -> int:
    """Order match specificity: exact_label (0) < exact code/cdash (1) < exact_keyword (2) < hybrid (3)."""
    if "exact_label" in exact_reasons:
        return 0
    if any(
        r.startswith(("exact_test_code(", "canonical_test_code_synonym(", "exact_cdash("))
        for r in exact_reasons
    ):
        return 1
    if "exact_keyword" in exact_reasons:
        return 2
    return 3


def _check_exact_match(
    query: MatchQuery,
    indexed: _IndexedCandidate,
    q_label: str,
    q_code: str | None,
    q_cdash: str | None,
    q_spec_matrix: str | None,
    placeholder_norms: set[str],
) -> list[str]:
    """Return exact pre-pass match reasons (empty when no exact hit).

    - Dynamically ignores ``placeholder_codes`` across label, keyword, test code, and CDASH checks.
    - Suppresses ``exact_test_code`` / ``exact_cdash`` short-circuit when biological specimen
      matrices conflict (e.g. ``urine`` vs ``serum``); same-matrix qualifiers such as
      ``Urine (first morning void)`` vs ``Urine`` keep the exact hit while
      ``detect_structural_deltas()`` still forces ``Reused with modification``.
    """
    reasons: list[str] = []

    if (
        q_label
        and indexed.norm_label
        and not _is_placeholder_text(q_label, placeholder_norms)
        and (
            q_label == indexed.norm_label
            or (
                len(indexed.norm_label_tokens) >= 2
                and frozenset(normalize_tokens(q_label)) == indexed.norm_label_tokens
            )
        )
    ):
        reasons.append("exact_label")

    specimen_conflict = bool(q_spec_matrix and indexed.specimen_matrix and q_spec_matrix != indexed.specimen_matrix)
    if not specimen_conflict:
        if q_code and indexed.canon_test_code and q_code == indexed.canon_test_code:
            q_raw_norm = normalize_for_match(query.proposed_test_code)
            c_raw_norm = normalize_for_match(indexed.candidate.proposed_test_code)
            if q_raw_norm != c_raw_norm:
                reasons.append(f"canonical_test_code_synonym({q_code})")
            else:
                reasons.append(f"exact_test_code({q_code})")

        if q_cdash and indexed.canon_cdash and q_cdash == indexed.canon_cdash:
            reasons.append(f"exact_cdash({q_cdash})")

    if (
        q_label
        and len(q_label) >= _MIN_KEYWORD_EXACT_LEN
        and not _is_placeholder_text(q_label, placeholder_norms)
        and q_label in indexed.norm_keywords
    ):
        reasons.append("exact_keyword")

    return reasons


def _round6(value: float) -> float:
    return round(value, 6)


def _classify_candidate(best: CandidateScore, thresholds: EntityThresholds) -> Classification:
    """Classify strictly from ``raw_score`` (TA boost is for ranking only and never flips classification)."""
    if best.raw_score >= thresholds.reuse and not best.deltas:
        return "Reused"
    if best.raw_score >= thresholds.modify or (best.match_method == "exact" and best.deltas):
        return "Reused with modification"
    return "New"


def _raw_score_tier(cs: CandidateScore, thresholds: EntityThresholds) -> int:
    """Order by boost-proof raw threshold band (never penalizing honest structural deltas)."""
    if cs.raw_score >= thresholds.reuse:
        return 0
    if cs.raw_score >= thresholds.modify or (cs.match_method == "exact" and cs.deltas):
        return 1
    return 2


def _format_rationale(
    *,
    best: CandidateScore | None,
    classification: Classification,
    ta_result: TABoostResult,
    thresholds: EntityThresholds,
    needs_reconciler: bool,
    demoted_exact: bool = False,
) -> str:
    if best is None:
        base = "No Library candidates available; classified as New (Study)."
        if ta_result.unmapped_ta:
            base += f" Note: unmapped TA {ta_result.therapeutic_area!r}."
        return base + " Draft evidence only; subject to qualified human review."

    level_label = best.library_level or ("Shared" if best.is_shared else "Unknown")
    parts: list[str] = []
    if classification == "New":
        parts.append(
            f"Best candidate {best.library_id!r} ({best.label!r}) scored raw={best.raw_score:.3f} "
            f"(ranked={best.score:.3f}, below modify threshold {thresholds.modify:.2f}); "
            "classified as New (LibraryLevel='Study')."
        )
        if demoted_exact:
            parts.append("Exact pre-pass candidate was demoted to New due to structured/embedding disagreement.")
    else:
        method_desc = (
            f"exact pre-pass ({', '.join(best.exact_reasons)})" if best.match_method == "exact" else "hybrid scoring"
        )
        parts.append(
            f"Matched {best.library_id!r} ({best.label!r}, level={level_label}) "
            f"via {method_desc}: raw={best.raw_score:.3f} "
            f"(ranked={best.score:.3f}, lexical={best.lexical_score:.3f}, "
            f"structured={'n/a' if best.structured_score is None else f'{best.structured_score:.3f}'}, "
            f"embedding={'n/a' if best.embedding_score is None else f'{best.embedding_score:.3f}'}, "
            f"ta_boost={best.ta_boost:.3f})."
        )
        if best.deltas:
            delta_txt = "; ".join(
                f"{d.field}: protocol={d.protocol_value!r} vs library={d.library_value!r}" for d in best.deltas
            )
            parts.append(f"Structural deltas force Reused with modification: {delta_txt}.")
        elif classification == "Reused with modification":
            parts.append(
                f"Raw score {best.raw_score:.3f} is below reuse threshold {thresholds.reuse:.2f} "
                f"(>= modify threshold {thresholds.modify:.2f}); review required."
            )

    if best.cross_ta_warning and classification != "New":
        parts.append(
            f"Cross-TA warning: library level {level_label!r} is outside boosted TA levels "
            f"{ta_result.boosted_levels or ['Global']}; human confirmation required."
        )
    if ta_result.unmapped_ta:
        parts.append(f"Unmapped TA {ta_result.therapeutic_area!r}: boosted Global only.")
    if needs_reconciler:
        parts.append("Flagged for protocol_reconciler inspection.")
    parts.append("Similarity score is review evidence, not approval.")
    return " ".join(parts)


class HybridMatcher:
    """Reusable in-memory BM25 + structured + optional live embedding matcher over a Library corpus."""

    def __init__(
        self,
        candidates: Sequence[LibraryCandidate],
        *,
        config: TrialForgeConfig | None = None,
    ) -> None:
        self.cfg = config or get_config()
        self.placeholder_codes = {normalize_text(c).upper() for c in self.cfg.normalization.placeholder_codes}
        self._placeholder_norms = {normalize_for_match(c) for c in self.placeholder_codes if normalize_for_match(c)}
        self.synonym_lookup = build_synonym_lookup(self.cfg.matching.bc_synonyms)

        ordered = sorted(
            list(candidates),
            key=lambda c: (c.library_id, c.source_sheet or "", c.label),
        )
        self.candidates = ordered
        self._indexed: list[_IndexedCandidate] = []
        label_docs: list[list[str]] = []
        full_docs: list[list[str]] = []

        for cand in ordered:
            canon_code = canonicalize_test_code(cand.proposed_test_code, self.placeholder_codes, self.synonym_lookup)
            canon_cdash = canonicalize_test_code(cand.cdash_variable, self.placeholder_codes, synonym_lookup=None)
            full_text = _compose_text(
                cand.label,
                cand.description,
                cand.keywords,
                cand.cdash_variable,
                canon_code,
                cand.extra_text,
            )
            kw_norms = frozenset(
                kn
                for kw in _split_keywords(cand.keywords)
                if (kn := normalize_for_match(kw)) and not _is_placeholder_text(kn, self._placeholder_norms)
            )
            self._indexed.append(
                _IndexedCandidate(
                    candidate=cand,
                    full_text=full_text,
                    norm_label=normalize_for_match(cand.label),
                    norm_label_tokens=frozenset(normalize_tokens(cand.label)),
                    norm_keywords=kw_norms,
                    canon_test_code=canon_code,
                    canon_cdash=canon_cdash,
                    specimen_matrix=_specimen_matrix(cand.specimen),
                )
            )
            label_docs.append(normalize_tokens(cand.label))
            full_docs.append(normalize_tokens(full_text))

        self._label_bm25 = BM25Index(label_docs)
        self._full_bm25 = BM25Index(full_docs)

    def rank_candidates(
        self,
        query: MatchQuery,
        ta_result: TABoostResult,
        *,
        embedding_similarity: EmbeddingSimilarityFn | None = None,
    ) -> list[CandidateScore]:
        """Score and deterministically rank every candidate against ``query``."""
        if not self._indexed:
            return []

        thresholds = _thresholds_for(query.entity_type, self.cfg)
        q_label = normalize_for_match(query.label)
        q_code = canonicalize_test_code(query.proposed_test_code, self.placeholder_codes, self.synonym_lookup)
        q_cdash = canonicalize_test_code(query.cdash_variable, self.placeholder_codes, synonym_lookup=None)
        q_spec_matrix = _specimen_matrix(query.specimen)

        q_text = _compose_text(
            query.label,
            query.description,
            query.keywords,
            query.cdash_variable,
            q_code,
            query.extra_text,
        )
        q_label_tokens = normalize_tokens(query.label)
        q_full_tokens = normalize_tokens(q_text)
        label_scores = self._label_bm25.score_all(q_label_tokens)
        full_scores = self._full_bm25.score_all(q_full_tokens)
        q_has_struct = has_query_structured_features(query, self.placeholder_codes, self.synonym_lookup)

        scored: list[CandidateScore] = []
        for idx, item in enumerate(self._indexed):
            cand = item.candidate
            exact_reasons = _check_exact_match(
                query,
                item,
                q_label,
                q_code,
                q_cdash,
                q_spec_matrix,
                self._placeholder_norms,
            )
            quality_rank = _match_quality_rank(exact_reasons)
            match_method: MatchMethod = "exact" if exact_reasons else "hybrid"
            blended_bm25 = _LABEL_BM25_WEIGHT * label_scores[idx] + _FULL_BM25_WEIGHT * full_scores[idx]
            lexical_score = 1.0 if exact_reasons else blended_bm25

            structured_score: float | None = None
            domain_only = False
            if q_has_struct:
                structured_score, domain_only = compute_structured_score(
                    query, cand, self.placeholder_codes, self.synonym_lookup
                )

            embedding_score = (
                _safe_embedding_similarity(embedding_similarity, q_text, item.full_text)
                if embedding_similarity is not None
                else None
            )

            active_weights = resolve_weights(
                self.cfg.matching.weights,
                has_structured=structured_score is not None,
                has_embedding=embedding_score is not None,
                domain_only_structured=domain_only,
            )
            raw_score = active_weights["lexical"] * lexical_score
            if structured_score is not None:
                raw_score += active_weights["structured"] * structured_score
            if embedding_score is not None:
                raw_score += active_weights["embedding"] * embedding_score
            raw_score = max(0.0, min(1.0, raw_score))

            apply_boost, cross_ta_warning, tier_rank = evaluate_candidate_ta(
                cand.library_level, cand.is_shared, ta_result
            )
            # TA boost applies ONLY when there is substantive content evidence
            # (lexical/code/BM25 or live embedding match — never metadata-only overlap such
            # as shared domain/unit/specimen) and affects within-tier ranking only.
            has_content_evidence = lexical_score > 0.0 or (
                embedding_score is not None and embedding_score >= _MIN_EMBEDDING_BOOST_EVIDENCE
            )
            requested_boost = (
                ta_result.soft_boost_weight if (apply_boost and raw_score > 0.0 and has_content_evidence) else 0.0
            )
            final_score = max(0.0, min(1.0, raw_score + requested_boost))
            applied_boost = final_score - raw_score

            deltas = [
                StructuralDelta(field=f, protocol_value=pv, library_value=lv)
                for f, pv, lv in detect_structural_deltas(
                    query,
                    cand,
                    self.placeholder_codes,
                    self.synonym_lookup,
                )
            ]

            scored.append(
                CandidateScore(
                    library_id=cand.library_id,
                    label=cand.label,
                    library_version=cand.library_version,
                    library_level=cand.library_level,
                    is_shared=cand.is_shared,
                    score=_round6(final_score),
                    raw_score=_round6(raw_score),
                    lexical_score=_round6(lexical_score),
                    structured_score=_round6(structured_score) if structured_score is not None else None,
                    embedding_score=_round6(embedding_score) if embedding_score is not None else None,
                    ta_boost=_round6(applied_boost),
                    active_weights={k: _round6(v) for k, v in active_weights.items()},
                    match_method=match_method,
                    match_quality_rank=quality_rank,
                    cross_ta_warning=cross_ta_warning,
                    tier_rank=tier_rank,
                    exact_reasons=exact_reasons,
                    deltas=deltas,
                )
            )

        # Deterministic ordering: boost-proof raw threshold band first (so TA boost cannot
        # cross classification thresholds without penalizing honest structural deltas),
        # then ranked score desc -> raw_score desc -> match specificity -> TA tier -> ID asc.
        scored.sort(
            key=lambda cs: (
                _raw_score_tier(cs, thresholds),
                -round(cs.score, 12),
                -round(cs.raw_score, 12),
                cs.match_quality_rank,
                cs.tier_rank,
                cs.library_id,
            )
        )
        return scored

    def _build_match_result(
        self,
        query: MatchQuery,
        ta_result: TABoostResult,
        ranked: list[CandidateScore],
        *,
        has_embedding: bool,
        top_k: int = 3,
    ) -> MatchResult:
        thresholds = _thresholds_for(query.entity_type, self.cfg)
        top_candidates = ranked[: max(0, top_k)]
        source_ids = list(dict.fromkeys(query.protocol_source_ids or [query.query_id]))

        if not ranked:
            empty_weights = resolve_weights(
                self.cfg.matching.weights,
                has_structured=has_query_structured_features(query, self.placeholder_codes, self.synonym_lookup),
                has_embedding=has_embedding,
            )
            rationale = _format_rationale(
                best=None,
                classification="New",
                ta_result=ta_result,
                thresholds=thresholds,
                needs_reconciler=False,
            )
            return MatchResult(
                query_id=query.query_id,
                query_label=query.label,
                entity_type=query.entity_type,
                protocol_source_ids=source_ids,
                library_item_id=None,
                library_version=None,
                library_level="Study",
                classification="New",
                score=0.0,
                raw_score=0.0,
                lexical_score=0.0,
                structured_score=None,
                embedding_score=None,
                ta_boost=0.0,
                active_weights={k: _round6(v) for k, v in empty_weights.items()},
                match_method="hybrid",
                cross_ta_warning=False,
                needs_reconciler=False,
                library_candidate=True if query.entity_type == "form" else None,
                diff_from_library=[],
                rationale=rationale,
                top_candidates=[],
            )

        best = ranked[0]
        classification = _classify_candidate(best, thresholds)
        is_new = classification == "New"
        demoted_exact = is_new and best.match_method == "exact"

        near_modify = abs(best.raw_score - thresholds.modify) <= _BORDERLINE_BAND
        near_reuse = abs(best.raw_score - thresholds.reuse) <= _BORDERLINE_BAND
        close_tie_relevant = (not is_new) or best.raw_score >= (thresholds.modify - _BORDERLINE_BAND)
        close_tie = (
            close_tie_relevant
            and len(ranked) >= 2
            and abs(best.raw_score - ranked[1].raw_score) < _CLOSE_TIE_BAND
        )
        cross_ta_effective = best.cross_ta_warning and not is_new
        needs_reconciler = bool(cross_ta_effective or near_modify or near_reuse or close_tie or demoted_exact)

        library_candidate: bool | None = (
            True if (query.entity_type == "form" and is_new) else (False if query.entity_type == "form" else None)
        )
        effective_method: MatchMethod = "hybrid" if is_new else best.match_method
        rationale = _format_rationale(
            best=best,
            classification=classification,
            ta_result=ta_result,
            thresholds=thresholds,
            needs_reconciler=needs_reconciler,
            demoted_exact=demoted_exact,
        )

        return MatchResult(
            query_id=query.query_id,
            query_label=query.label,
            entity_type=query.entity_type,
            protocol_source_ids=source_ids,
            library_item_id=None if is_new else best.library_id,
            library_version=None if is_new else best.library_version,
            library_level="Study" if is_new else (best.library_level or ("Shared" if best.is_shared else "Unknown")),
            classification=classification,
            score=best.score,
            raw_score=best.raw_score,
            lexical_score=best.lexical_score,
            structured_score=best.structured_score,
            embedding_score=best.embedding_score,
            ta_boost=best.ta_boost,
            active_weights=best.active_weights,
            match_method=effective_method,
            cross_ta_warning=cross_ta_effective,
            needs_reconciler=needs_reconciler,
            library_candidate=library_candidate,
            diff_from_library=[] if is_new else best.deltas,
            rationale=rationale,
            top_candidates=top_candidates,
        )

    def match(
        self,
        query: MatchQuery,
        ta_result: TABoostResult,
        *,
        embedding_similarity: EmbeddingSimilarityFn | None = None,
        top_k: int = 3,
    ) -> MatchResult:
        """Match a single ``MatchQuery`` and emit a full provenance ``MatchResult``."""
        ranked = self.rank_candidates(query, ta_result, embedding_similarity=embedding_similarity)
        return self._build_match_result(
            query,
            ta_result,
            ranked,
            has_embedding=embedding_similarity is not None,
            top_k=top_k,
        )


def _extract_entity_text_fields(data: dict[str, object]) -> list[str]:
    out: list[str] = []
    for key in ("name", "label", "text", "description"):
        val = data.get(key)
        if isinstance(val, str) and val.strip():
            out.append(val.strip())
    return out


def _protocol_text_for_ta_gate(protocol: ParsedProtocol) -> str:
    """Gather structured protocol intent text for strict RLT keyword gating.

    Excludes free-form ``narrativeContentItems`` so exclusion prose such as
    *"prior PSMA therapy is excluded"* cannot falsely gate in ``Radioligand Therapies``.
    """
    parts: list[str] = []
    if protocol.title:
        parts.append(protocol.title)
    for act in protocol.activities:
        parts.append(act.name)
        if act.category:
            parts.append(act.category)
    for bc in protocol.biomedical_concepts:
        parts.append(bc.name)
    for entity_type, _eid, _sec, data, _is_ph in protocol.entities:
        if entity_type in _RLT_STRUCTURED_ENTITY_TYPES and isinstance(data, dict):
            parts.extend(_extract_entity_text_fields(data))
    return " ".join(parts)


def extract_form_candidates(library: LibraryBundle) -> list[LibraryCandidate]:
    """Build normalized ``LibraryCandidate`` entries from ``eCRF`` ``Forms`` rows."""
    candidates: list[LibraryCandidate] = []
    for row in library.rows:
        if row.artifact != "ecrf" or row.source_sheet != "Forms":
            continue
        p = row.payload
        form_oid = str(p.get("FORMOID") or "").strip()
        if not form_oid:
            continue
        candidates.append(
            LibraryCandidate(
                library_id=form_oid,
                label=str(p.get("FORMNAME") or form_oid),
                library_version=str(p.get("VERSION") or _DEFAULT_LIBRARY_VERSION),
                library_level=row.library_level,
                is_shared=row.is_shared,
                description=str(p["DESCRIPTION"]) if p.get("DESCRIPTION") is not None else None,
                keywords=str(p["KEYWORDS"]) if p.get("KEYWORDS") is not None else None,
                sdtm_domain=str(p["PRIMARY_SDTM_DOMAIN"]) if p.get("PRIMARY_SDTM_DOMAIN") is not None else None,
                is_log=_parse_bool_flag(p.get("ISLOG")),
                source_sheet=row.source_sheet,
            )
        )
    return candidates


def extract_dta_bc_candidates(library: LibraryBundle) -> list[LibraryCandidate]:
    """Build normalized ``LibraryCandidate`` entries from ``DTA`` ``3_Biomedical_Concepts``.

    Inherits each concept's parent ``DTAID`` ``LIBRARYLEVEL`` from ``2_DTA_Data_Type``
    (case/whitespace-normalized). Only rows with no ``DTAID`` and no ``LIBRARYLEVEL`` are
    treated as unrestricted ``is_shared=True`` rows; non-null ``DTAID`` values missing from
    ``2_DTA_Data_Type`` stay ``is_shared=False`` and log a warning.
    """
    dta_type_levels: dict[str, str | None] = {}
    for row in library.rows:
        if row.artifact == "dta" and row.source_sheet == "2_DTA_Data_Type":
            type_dta_id = normalize_text(str(row.payload.get("DTAID") or "")).upper()
            if type_dta_id:
                dta_type_levels[type_dta_id] = row.library_level

    candidates: list[LibraryCandidate] = []
    for row in library.rows:
        if row.artifact != "dta" or row.source_sheet != "3_Biomedical_Concepts":
            continue
        p = row.payload
        concept_id = str(p.get("CONCEPTID") or "").strip()
        if not concept_id:
            continue
        raw_dta_id = str(p.get("DTAID") or "").strip()
        parent_dta_id: str | None = raw_dta_id or None
        dta_key = normalize_text(raw_dta_id).upper() if raw_dta_id else ""

        row_level = normalize_text(row.library_level) or None
        if row_level is not None:
            effective_level: str | None = row_level
            is_shared = False
        elif dta_key:
            if dta_key in dta_type_levels:
                effective_level = dta_type_levels[dta_key]
                is_shared = effective_level is None
            else:
                logger.warning(
                    "DTA concept %s references DTAID %r missing from 2_DTA_Data_Type; treating as non-shared.",
                    concept_id,
                    parent_dta_id,
                )
                effective_level = None
                is_shared = False
        else:
            effective_level = None
            is_shared = True

        clauses = parse_dta_specialization(p.get("DATASET_SPECIALIZATION"))
        domains = list(dict.fromkeys(c.domain for c in clauses if c.domain))
        sdtm_domain = domains[0] if len(domains) == 1 else None

        candidates.append(
            LibraryCandidate(
                library_id=concept_id,
                label=str(p.get("CONCEPTNAME") or concept_id),
                library_version=str(p.get("VERSION") or _DEFAULT_LIBRARY_VERSION),
                library_level=effective_level,
                is_shared=is_shared,
                proposed_test_code=str(p["VENDORTESTCODE"]) if p.get("VENDORTESTCODE") is not None else None,
                sdtm_domain=sdtm_domain,
                specimen=str(p["SPECIMEN"]) if p.get("SPECIMEN") is not None else None,
                unit=str(p["REPORTEDUNIT"]) if p.get("REPORTEDUNIT") is not None else None,
                extra_text=" ".join(
                    str(v)
                    for v in (p.get("PANEL"), p.get("DTAID"), p.get("DATASET_SPECIALIZATION"))
                    if v is not None
                )
                or None,
                source_sheet=row.source_sheet,
                parent_dta_id=parent_dta_id,
            )
        )
    return candidates


def match_activities_to_forms(
    protocol: ParsedProtocol,
    library: LibraryBundle,
    *,
    embedding_similarity: EmbeddingSimilarityFn | None = None,
    config: TrialForgeConfig | None = None,
    secondary_score_margin: float = 0.10,
    max_forms_per_activity: int = 6,
) -> ActivityFormMatchResult:
    """Match ``ParsedProtocol.activities`` against Library ``eCRF`` ``Forms`` (M:N)."""
    if max_forms_per_activity < 1:
        raise ValueError(f"max_forms_per_activity must be >= 1, got {max_forms_per_activity}")
    cfg = config or get_config()
    ta_result = resolve_ta_boost(
        protocol.therapeutic_area,
        _protocol_text_for_ta_gate(protocol),
        config=cfg,
    )
    matcher = HybridMatcher(extract_form_candidates(library), config=cfg)
    thresholds = _thresholds_for("form", cfg)
    bc_by_id = {bc.bc_id: bc for bc in protocol.biomedical_concepts}

    activity_results: list[MatchResult] = []
    links: list[ActivityFormLink] = []
    activities_to_forms: dict[str, list[str]] = {}
    forms_to_activities: dict[str, list[str]] = {}

    top_k = max(3, max_forms_per_activity)
    for act in sorted(protocol.activities, key=lambda a: a.activity_id):
        linked_bcs = [bc_by_id[bid] for bid in act.biomedical_concept_ids if bid in bc_by_id]
        bc_domains = sorted({bc.target_sdtm_domain for bc in linked_bcs if bc.target_sdtm_domain})
        primary_domain = bc_domains[0] if len(bc_domains) == 1 else None

        query = MatchQuery(
            query_id=act.activity_id,
            label=act.name,
            entity_type="form",
            protocol_source_ids=[act.activity_id, *act.biomedical_concept_ids],
            sdtm_domain=primary_domain,
            data_source=act.data_source_kind,
        )
        ranked = matcher.rank_candidates(query, ta_result, embedding_similarity=embedding_similarity)
        result = matcher._build_match_result(
            query,
            ta_result,
            ranked,
            has_embedding=embedding_similarity is not None,
            top_k=top_k,
        )
        activity_results.append(result)

        chosen_forms: list[str] = []
        if result.classification != "New" and ranked:
            best = ranked[0]
            primary_exact_label = best.match_quality_rank == 0
            for idx, cand in enumerate(ranked):
                if len(chosen_forms) >= max_forms_per_activity:
                    break
                if idx > 0:
                    if (best.raw_score - cand.raw_score) > secondary_score_margin:
                        continue
                    # When primary is an exact_label hit (e.g. IC, MH, RANDZ), do not attach weaker
                    # keyword/hybrid overlaps (e.g. CNSW, PROT, UNBL, FAMH) as secondary links.
                    if primary_exact_label and cand.match_quality_rank > 0:
                        continue
                cls = _classify_candidate(cand, thresholds)
                if cls == "New":
                    continue
                cross_ta = bool(cand.cross_ta_warning)
                near_band = (
                    abs(cand.raw_score - thresholds.modify) <= _BORDERLINE_BAND
                    or abs(cand.raw_score - thresholds.reuse) <= _BORDERLINE_BAND
                )
                links.append(
                    ActivityFormLink(
                        activity_id=act.activity_id,
                        activity_name=act.name,
                        form_oid=cand.library_id,
                        form_name=cand.label,
                        is_primary=(idx == 0),
                        classification=cls,
                        score=cand.score,
                        raw_score=cand.raw_score,
                        match_method=cand.match_method,
                        cross_ta_warning=cross_ta,
                        needs_reconciler=bool(cross_ta or near_band or (idx == 0 and result.needs_reconciler)),
                        diff_from_library=cand.deltas,
                    )
                )
                chosen_forms.append(cand.library_id)
                forms_to_activities.setdefault(cand.library_id, []).append(act.activity_id)

        activities_to_forms[act.activity_id] = chosen_forms

    forms_to_activities = {oid: sorted(dict.fromkeys(aids)) for oid, aids in sorted(forms_to_activities.items())}

    return ActivityFormMatchResult(
        ta_boost=ta_result,
        activity_results=activity_results,
        links=links,
        activities_to_forms=activities_to_forms,
        forms_to_activities=forms_to_activities,
    )


def match_biomedical_concepts(
    protocol: ParsedProtocol,
    library: LibraryBundle,
    *,
    embedding_similarity: EmbeddingSimilarityFn | None = None,
    config: TrialForgeConfig | None = None,
    top_k: int = 3,
) -> list[MatchResult]:
    """Match ``ParsedProtocol.biomedical_concepts`` against ``DTA`` ``3_Biomedical_Concepts``."""
    cfg = config or get_config()
    ta_result = resolve_ta_boost(
        protocol.therapeutic_area,
        _protocol_text_for_ta_gate(protocol),
        config=cfg,
    )
    matcher = HybridMatcher(extract_dta_bc_candidates(library), config=cfg)

    results: list[MatchResult] = []
    for bc in sorted(protocol.biomedical_concepts, key=lambda b: b.bc_id):
        query = MatchQuery(
            query_id=bc.bc_id,
            label=bc.name,
            entity_type="dta_bc",
            protocol_source_ids=[bc.bc_id],
            # Do not suppress valid extensionAttributes.proposedTestCode when bc.code is C17649;
            # canonicalize_test_code dynamically filters placeholder codes on proposed_test_code itself.
            proposed_test_code=bc.proposed_test_code,
            sdtm_domain=bc.target_sdtm_domain,
            specimen=bc.specimen,
            unit=bc.protocol_unit,
            extra_text=bc.panel,
        )
        results.append(matcher.match(query, ta_result, embedding_similarity=embedding_similarity, top_k=top_k))
    return results
