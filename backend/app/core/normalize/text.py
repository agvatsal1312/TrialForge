"""Shared text, code, HTML, and USDM wrapper-ID normalization helpers."""

from __future__ import annotations

import html
import re
import unicodedata
from typing import Any

_TAG_RE = re.compile(r"<[^>]+>")
_MULTI_SPACE_RE = re.compile(r"\s+")
_WRAPPER_ID_RE = re.compile(
    r"^(?:Code|AliasCode|ExtensionAttribute|ResponseCode|Quantity|GeographicScope|Range|Address)_\d+$"
)
_HYPHEN_MAP = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u2212": "-"})
_SUPERSCRIPT_MAP = str.maketrans({"²": "2", "³": "3", "⁺": "+", "⁻": "-"})


def normalize_text(text: str | None) -> str:
    """Normalize Unicode typography for search/matching without altering stored source citations."""
    if not text:
        return ""
    nfkc = unicodedata.normalize("NFKC", text)
    cleaned = "".join(ch for ch in nfkc if unicodedata.category(ch) != "Cf")
    out = cleaned.translate(_HYPHEN_MAP).translate(_SUPERSCRIPT_MAP)
    return _MULTI_SPACE_RE.sub(" ", out).strip()


# Minimal UK -> US clinical spelling harmonization shared by config validation and matching.
_CLINICAL_SPELLING_MAP: dict[str, str] = {
    "aetiology": "etiology",
    "anaemia": "anemia",
    "anaemic": "anemic",
    "analogue": "analog",
    "diarrhoea": "diarrhea",
    "enrolment": "enrollment",
    "haem": "heme",
    "haematology": "hematology",
    "haemoglobin": "hemoglobin",
    "haemolysis": "hemolysis",
    "haemorrhage": "hemorrhage",
    "hospitalisation": "hospitalization",
    "hypoglycaemia": "hypoglycemia",
    "leukaemia": "leukemia",
    "normalised": "normalized",
    "oedema": "edema",
    "oestradiol": "estradiol",
    "optimised": "optimized",
    "paediatric": "pediatric",
    "randomisation": "randomization",
    "randomised": "randomized",
    "revascularisation": "revascularization",
    "tumour": "tumor",
}


def fold_clinical_spelling_phrase(text: str) -> str:
    """Fold common UK -> US clinical spellings token-by-token (source strings stay verbatim)."""
    return " ".join(_CLINICAL_SPELLING_MAP.get(tok, tok) for tok in text.split() if tok)


def strip_html(raw_html: str | None) -> str:
    """Strip HTML tags first, then unescape entities once so '&lt;' comparators are never eaten."""
    if not raw_html:
        return ""
    no_tags = _TAG_RE.sub(" ", raw_html)
    unescaped = html.unescape(no_tags)
    return _MULTI_SPACE_RE.sub(" ", unescaped).strip()


def is_placeholder_code(code_obj: Any, placeholder_codes: set[str]) -> bool:
    """Detect USDM placeholder codes (e.g., C17649) dynamically on Code, AliasCode, or nested dicts/lists."""
    if isinstance(code_obj, list):
        return any(is_placeholder_code(item, placeholder_codes) for item in code_obj)
    if not isinstance(code_obj, dict):
        return False
    code_val = code_obj.get("code")
    if isinstance(code_val, str) and code_val in placeholder_codes:
        return True
    if isinstance(code_val, dict) and is_placeholder_code(code_val, placeholder_codes):
        return True
    std = code_obj.get("standardCode")
    return isinstance(std, dict) and is_placeholder_code(std, placeholder_codes)


def has_placeholder_code_recursive(obj: Any, placeholder_codes: set[str]) -> bool:
    """Recursively check any USDM entity subtree for placeholder codes."""
    if isinstance(obj, list):
        return any(has_placeholder_code_recursive(item, placeholder_codes) for item in obj)
    if isinstance(obj, dict):
        if is_placeholder_code(obj, placeholder_codes):
            return True
        return any(has_placeholder_code_recursive(val, placeholder_codes) for val in obj.values())
    return False


def extract_code_decode(code_obj: dict[str, Any] | None) -> str | None:
    """Read human-readable decode from either a USDM Code or AliasCode object."""
    if not isinstance(code_obj, dict):
        return None
    if isinstance(code_obj.get("decode"), str):
        return code_obj["decode"]
    std = code_obj.get("standardCode")
    if isinstance(std, dict) and isinstance(std.get("decode"), str):
        return std["decode"]
    return None


def is_wrapper_id(value: Any) -> bool:
    """Return True for synthetic USDM wrapper IDs that churn across versions."""
    return isinstance(value, str) and bool(_WRAPPER_ID_RE.match(value))


def strip_wrapper_ids(obj: Any) -> Any:
    """Recursively drop synthetic USDM wrapper IDs before semantic comparison."""
    if isinstance(obj, list):
        return [strip_wrapper_ids(item) for item in obj]
    if isinstance(obj, dict):
        return {
            key: strip_wrapper_ids(val)
            for key, val in obj.items()
            if not (key == "id" and is_wrapper_id(val))
        }
    return obj
