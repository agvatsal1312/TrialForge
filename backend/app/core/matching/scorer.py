"""Normalization, BC synonym lookup, stdlib BM25, structured scoring, and delta detection."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Protocol

from app.config import MatchingWeights
from app.core.normalize.text import fold_clinical_spelling_phrase, normalize_text

_PUNCT_TO_SPACE_RE = re.compile(r"[^a-z0-9]+")
_PAREN_SEGMENT_RE = re.compile(r"\(([^)]*)\)")
_MULTI_SPACE_RE = re.compile(r"\s+")

# Explicit allow-list of benign tube-additive / calculation qualifiers that do NOT alter the
# biological specimen matrix. Clinically distinct qualifiers (PBMC, 24-hour, spot, fasting,
# non-fasting, arterial, venous, first morning void, etc.) MUST be preserved for delta detection.
_BENIGN_SPECIMEN_QUALIFIERS: frozenset[str] = frozenset(
    {
        "calc",
        "calculated",
        "citrate",
        "edta",
        "fluoride",
        "heparin",
        "lithium heparin",
        "potassium oxalate",
        "sodium citrate",
        "sodium fluoride",
        "sodium heparin",
        "sodium-heparin",
    }
)

_STOP_WORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "and",
        "at",
        "by",
        "for",
        "from",
        "in",
        "is",
        "of",
        "on",
        "or",
        "the",
        "to",
        "with",
    }
)

_UNIT_ALIASES: dict[str, str] = {
    "msec": "ms",
    "mcg/ml": "μg/ml",
    "ug/ml": "μg/ml",
    "titre": "titer",
}

_STRUCTURED_FEATURE_WEIGHTS: dict[str, float] = {
    "proposed_test_code": 3.0,
    "sdtm_domain": 2.0,
    "specimen": 1.5,
    "unit": 1.0,
    "data_source": 1.0,
    "is_log": 1.0,
}

# Cap coarse domain-only structured weight so a 2-letter SDTM domain alone cannot drag weak
# lexical matches (e.g. CHOP INTEND -> SYMTOT) past T_MODIFY.
_DOMAIN_ONLY_STRUCT_WEIGHT_FACTOR = 0.25


class _HasMatchFields(Protocol):
    sdtm_domain: str | None
    specimen: str | None
    unit: str | None
    data_source: str | None
    is_log: bool | None
    proposed_test_code: str | None


_NON_APPLICABLE_CODES: frozenset[str] = frozenset(
    {
        "n/a",
        "n.a.",
        "n.a",
        "n-a",
        "n a",
        "not applicable",
        "none",
        "null",
        "nil",
        "tbd",
        "unknown",
    }
)


@dataclass(frozen=True)
class SynonymLookup:
    """Normalized alias lookup built from ``config.matching.bc_synonyms``."""

    code_to_canonical: dict[str, str]


def _should_store_compact(normalized_key: str, compact: str) -> bool:
    """Avoid space-compacting short aliases like ``"n a"`` -> ``"na"`` that collide with chemical codes."""
    return bool(compact) and (" " not in normalized_key or len(compact) > 2)


def normalize_for_match(text: str | None) -> str:
    """Unicode-normalize, lowercase, strip punctuation, and fold common UK/US clinical spellings."""
    if not text:
        return ""
    norm = normalize_text(text).lower()
    spaced = _PUNCT_TO_SPACE_RE.sub(" ", norm)
    return fold_clinical_spelling_phrase(spaced)


def normalize_tokens(
    text: str | None,
    *,
    drop_stopwords: bool = True,
) -> list[str]:
    """Tokenize free text for BM25 lexical scoring without test-code synonym injection.

    Test-code aliases (such as ``"NA"`` -> ``"SODIUM"``) are intentionally scoped strictly to
    ``proposed_test_code`` via :func:`canonicalize_test_code` so free text like
    ``"not applicable (NA)"`` never expands into unrelated clinical concepts.
    """
    norm = normalize_for_match(text)
    if not norm:
        return []
    return [tok for tok in norm.split() if tok and (not drop_stopwords or tok not in _STOP_WORDS)]


def build_synonym_lookup(bc_synonyms: dict[str, list[str]]) -> SynonymLookup:
    """Compile config-driven ``bc_synonyms`` into normalized alias-to-canonical lookup maps."""
    code_to_canonical: dict[str, str] = {}

    for raw_canon, aliases in bc_synonyms.items():
        canon_upper = normalize_text(raw_canon).upper()
        canon_key = normalize_for_match(raw_canon)
        if not canon_upper or not canon_key:
            continue
        code_to_canonical[canon_key] = canon_upper
        canon_compact = canon_key.replace(" ", "")
        if _should_store_compact(canon_key, canon_compact):
            code_to_canonical[canon_compact] = canon_upper
        for alias in aliases:
            alias_key = normalize_for_match(alias)
            if not alias_key:
                continue
            code_to_canonical[alias_key] = canon_upper
            compact = alias_key.replace(" ", "")
            if _should_store_compact(alias_key, compact):
                code_to_canonical[compact] = canon_upper

    return SynonymLookup(code_to_canonical=code_to_canonical)


def canonicalize_test_code(
    code: str | None,
    placeholder_codes: set[str],
    synonym_lookup: SynonymLookup | None = None,
) -> str | None:
    """Normalize a test/CDASH code, dropping dynamic placeholders and non-applicable sentinels."""
    if not code:
        return None
    norm_raw = normalize_text(code)
    if not norm_raw or norm_raw.lower() in _NON_APPLICABLE_CODES:
        return None
    raw = norm_raw.upper()
    if raw in placeholder_codes:
        return None
    key = normalize_for_match(raw)
    if not key or key in _NON_APPLICABLE_CODES:
        return None
    if synonym_lookup is not None:
        if key in synonym_lookup.code_to_canonical:
            if len(key) > 2 or norm_raw.lower() == key:
                return synonym_lookup.code_to_canonical[key]
        else:
            compact = key.replace(" ", "")
            if (
                compact != key
                and _should_store_compact(key, compact)
                and compact in synonym_lookup.code_to_canonical
            ):
                return synonym_lookup.code_to_canonical[compact]
    return raw


def normalize_specimen_base(specimen: str | None) -> str | None:
    """Normalize specimen name while preserving clinically distinct parenthetical qualifiers.

    Only explicit allow-listed container/calculation qualifiers (e.g. ``EDTA``, ``citrate``,
    ``fluoride``, ``sodium heparin``, ``calculated``) are stripped. Distinct qualifiers such as
    ``PBMC``, ``24-hour``, ``spot``, ``fasting``, ``arterial``, ``venous``, and
    ``first morning void`` are retained so mismatches produce a ``StructuralDelta``.
    """
    if not specimen:
        return None
    norm = normalize_text(specimen).lower()
    if not norm:
        return None

    def _filter_paren(match: re.Match[str]) -> str:
        inner = match.group(1)
        kept: list[str] = []
        for part in re.split(r"[,;]", inner):
            cleaned = fold_clinical_spelling_phrase(_MULTI_SPACE_RE.sub(" ", part).strip())
            if cleaned and cleaned not in _BENIGN_SPECIMEN_QUALIFIERS:
                kept.append(cleaned)
        if not kept:
            return " "
        return f" ({', '.join(kept)}) "

    filtered = _PAREN_SEGMENT_RE.sub(_filter_paren, norm)
    collapsed = _MULTI_SPACE_RE.sub(" ", filtered).strip()
    collapsed = re.sub(r"\(\s+", "(", collapsed)
    collapsed = re.sub(r"\s+\)", ")", collapsed)
    if not collapsed:
        return None
    return fold_clinical_spelling_phrase(collapsed)


def _specimen_matrix(specimen: str | None) -> str | None:
    """Return base biological specimen matrix before any parenthetical qualifier."""
    if not specimen:
        return None
    base = _PAREN_SEGMENT_RE.sub(" ", normalize_text(specimen).lower())
    collapsed = _MULTI_SPACE_RE.sub(" ", base).strip()
    return fold_clinical_spelling_phrase(collapsed) if collapsed else None


def normalize_unit_value(unit: str | None) -> str | None:
    """Normalize measurement units using ``normalize_text`` (case, whitespace, Unicode micro/superscript)."""
    if not unit:
        return None
    compact = normalize_text(unit).replace(" ", "").lower()
    if not compact:
        return None
    return _UNIT_ALIASES.get(compact, compact)


def normalize_domain_value(domain: str | None) -> str | None:
    """Normalize SDTM domain identifiers to uppercase stripped form."""
    if not domain:
        return None
    val = normalize_text(domain).upper()
    return val or None


def normalize_data_source_kind(data_source: str | None) -> str | None:
    """Normalize data source text into ``edc``, ``external``, ``hybrid``, or lowercased token."""
    if not data_source:
        return None
    val = normalize_text(data_source).lower()
    return val or None


class BM25Index:
    """Deterministic stdlib BM25 (k1=1.5, b=0.75) scorer smoothly bounded in ``[0.0, 1.0)``."""

    def __init__(self, documents: list[list[str]], *, k1: float = 1.5, b: float = 0.75) -> None:
        if not math.isfinite(k1) or k1 < 0.0:
            raise ValueError(f"BM25 k1 must be finite and >= 0.0, got {k1!r}")
        if not math.isfinite(b) or not (0.0 <= b <= 1.0):
            raise ValueError(f"BM25 b must be finite and in [0.0, 1.0], got {b!r}")
        self.k1 = k1
        self.b = b
        self.n_docs = len(documents)
        self.doc_freqs: list[Counter[str]] = [Counter(doc) for doc in documents]
        self.doc_lengths: list[int] = [len(doc) for doc in documents]
        total_len = sum(self.doc_lengths)
        self.avgdl: float = (total_len / self.n_docs) if self.n_docs > 0 else 0.0

        df_counts: Counter[str] = Counter()
        for freqs in self.doc_freqs:
            for term in freqs:
                df_counts[term] += 1
        # BM25+ style log(1 + ...) guarantees non-negative IDF even when df == N on tiny corpora.
        self.idf: dict[str, float] = {
            term: math.log(1.0 + (self.n_docs - df + 0.5) / (df + 0.5))
            for term, df in df_counts.items()
        }
        self._oov_idf: float = (sum(self.idf.values()) / len(self.idf)) if self.idf else 0.0

    def score_all(self, query_tokens: list[str]) -> list[float]:
        """Score every document against ``query_tokens`` smoothly in ``[0.0, 1.0)``.

        Divides each term's BM25 weight by its ``(k1 + 1.0)`` asymptote
        (equivalent to ``tf / (tf + denom_norm)``) so TF saturation stays smooth
        and higher term frequency strictly outranks ``tf=1`` without clamping.
        """
        if self.n_docs == 0 or not query_tokens or self.avgdl <= 0.0:
            return [0.0] * self.n_docs

        unique_q = list(dict.fromkeys(query_tokens))
        ideal = sum(self.idf.get(term, self._oov_idf) for term in unique_q)
        if ideal <= 0.0:
            return [0.0] * self.n_docs

        scores: list[float] = []
        k1 = self.k1
        b = self.b
        avgdl = self.avgdl
        for freqs, dl in zip(self.doc_freqs, self.doc_lengths, strict=True):
            if dl == 0:
                scores.append(0.0)
                continue
            denom_norm = k1 * (1.0 - b + b * (dl / avgdl))
            raw = 0.0
            for term in unique_q:
                tf = freqs.get(term, 0)
                if tf > 0:
                    idf = self.idf.get(term, 0.0)
                    term_norm = tf / (tf + denom_norm)
                    raw += idf * term_norm
            p = max(0.0, min(1.0, raw / ideal))
            # Smooth strictly-monotonic calibration aligned to config thresholds (no per-term clamp).
            norm = 1.0 - (1.0 - p) ** (k1 + 1.0)
            scores.append(max(0.0, min(1.0, norm)))
        return scores


def resolve_weights(
    weights: MatchingWeights,
    *,
    has_structured: bool,
    has_embedding: bool,
    domain_only_structured: bool = False,
) -> dict[str, float]:
    """Dynamically renormalize active weights so their sum is always ``1.0``.

    When ``sdtm_domain`` is the sole structured feature scored on a candidate,
    its effective weight is dampened by ``_DOMAIN_ONLY_STRUCT_WEIGHT_FACTOR`` so a
    coarse 2-letter domain match cannot push weak lexical matches past ``T_MODIFY``.
    """
    active: dict[str, float] = {"lexical": weights.lexical}
    if has_structured:
        w_struct = weights.structured
        if domain_only_structured:
            w_struct *= _DOMAIN_ONLY_STRUCT_WEIGHT_FACTOR
        active["structured"] = w_struct
    if has_embedding:
        active["embedding"] = weights.embedding

    total = sum(active.values())
    if total <= 0.0:
        return {"lexical": 1.0}
    return {k: v / total for k, v in active.items()}


def has_query_structured_features(
    query: _HasMatchFields,
    placeholder_codes: set[str],
    synonym_lookup: SynonymLookup,
) -> bool:
    """Return True if the query carries at least one non-placeholder structured attribute."""
    return any(
        (
            canonicalize_test_code(query.proposed_test_code, placeholder_codes, synonym_lookup) is not None,
            normalize_domain_value(query.sdtm_domain) is not None,
            normalize_specimen_base(query.specimen) is not None,
            normalize_unit_value(query.unit) is not None,
            normalize_data_source_kind(query.data_source) is not None,
            query.is_log is not None,
        )
    )


def compute_structured_score(
    query: _HasMatchFields,
    candidate: _HasMatchFields,
    placeholder_codes: set[str],
    synonym_lookup: SynonymLookup,
) -> tuple[float | None, bool]:
    """Compute weighted structured similarity and whether only ``sdtm_domain`` participated.

    Returns ``(score_or_none, domain_only)``. ``data_source`` is scored only when both query
    and candidate populate it so Library sheets without a ``data_source`` column (e.g. eCRF
    ``Forms``) are not penalized.
    """
    num = 0.0
    den = 0.0
    matched_keys: list[str] = []

    q_code = canonicalize_test_code(query.proposed_test_code, placeholder_codes, synonym_lookup)
    if q_code is not None:
        w = _STRUCTURED_FEATURE_WEIGHTS["proposed_test_code"]
        c_code = canonicalize_test_code(candidate.proposed_test_code, placeholder_codes, synonym_lookup)
        den += w
        matched_keys.append("proposed_test_code")
        if c_code is not None and c_code == q_code:
            num += w

    q_dom = normalize_domain_value(query.sdtm_domain)
    if q_dom is not None:
        w = _STRUCTURED_FEATURE_WEIGHTS["sdtm_domain"]
        c_dom = normalize_domain_value(candidate.sdtm_domain)
        den += w
        matched_keys.append("sdtm_domain")
        if c_dom is not None and c_dom == q_dom:
            num += w

    q_spec = normalize_specimen_base(query.specimen)
    if q_spec is not None:
        w = _STRUCTURED_FEATURE_WEIGHTS["specimen"]
        c_spec = normalize_specimen_base(candidate.specimen)
        den += w
        matched_keys.append("specimen")
        if c_spec is not None:
            if c_spec == q_spec:
                num += w
            else:
                q_mat = _specimen_matrix(query.specimen)
                c_mat = _specimen_matrix(candidate.specimen)
                if q_mat is not None and c_mat is not None and q_mat == c_mat:
                    num += 0.7 * w

    q_unit = normalize_unit_value(query.unit)
    if q_unit is not None:
        w = _STRUCTURED_FEATURE_WEIGHTS["unit"]
        c_unit = normalize_unit_value(candidate.unit)
        den += w
        matched_keys.append("unit")
        if c_unit is not None and c_unit == q_unit:
            num += w

    q_ds = normalize_data_source_kind(query.data_source)
    c_ds = normalize_data_source_kind(candidate.data_source)
    if q_ds is not None and c_ds is not None:
        w = _STRUCTURED_FEATURE_WEIGHTS["data_source"]
        den += w
        matched_keys.append("data_source")
        if c_ds == q_ds or (q_ds == "hybrid" and c_ds in ("edc", "external")):
            num += w

    if query.is_log is not None:
        w = _STRUCTURED_FEATURE_WEIGHTS["is_log"]
        den += w
        matched_keys.append("is_log")
        if candidate.is_log is not None and candidate.is_log == query.is_log:
            num += w

    if den <= 0.0:
        return (None, False)
    return (num / den, matched_keys == ["sdtm_domain"])


def detect_structural_deltas(
    query: _HasMatchFields,
    candidate: _HasMatchFields,
    placeholder_codes: set[str],
    synonym_lookup: SynonymLookup | None = None,
) -> list[tuple[str, str | None, str | None]]:
    """Detect structured incompatibilities requiring ``Reused with modification``.

    Checks ``specimen``, ``unit``, ``sdtm_domain``, ``is_log``, and canonicalized
    ``proposed_test_code`` whenever both sides supply a non-placeholder value.
    Returns ``[(field, protocol_value, library_value), ...]``.
    """
    deltas: list[tuple[str, str | None, str | None]] = []

    q_spec = normalize_specimen_base(query.specimen)
    c_spec = normalize_specimen_base(candidate.specimen)
    if q_spec and c_spec and q_spec != c_spec:
        deltas.append(("specimen", query.specimen, candidate.specimen))

    q_unit = normalize_unit_value(query.unit)
    c_unit = normalize_unit_value(candidate.unit)
    if q_unit and c_unit and q_unit != c_unit:
        deltas.append(("unit", query.unit, candidate.unit))

    q_dom = normalize_domain_value(query.sdtm_domain)
    c_dom = normalize_domain_value(candidate.sdtm_domain)
    if q_dom and c_dom and q_dom != c_dom:
        deltas.append(("sdtm_domain", query.sdtm_domain, candidate.sdtm_domain))

    if query.is_log is not None and candidate.is_log is not None and query.is_log != candidate.is_log:
        deltas.append(("is_log", str(query.is_log), str(candidate.is_log)))

    q_code = canonicalize_test_code(query.proposed_test_code, placeholder_codes, synonym_lookup)
    c_code = canonicalize_test_code(candidate.proposed_test_code, placeholder_codes, synonym_lookup)
    if q_code and c_code and q_code != c_code:
        deltas.append(("proposed_test_code", query.proposed_test_code, candidate.proposed_test_code))

    return deltas
