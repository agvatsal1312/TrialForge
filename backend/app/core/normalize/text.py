"""Shared text, code, HTML, and USDM wrapper-ID normalization helpers."""

from __future__ import annotations

import html
import re
import unicodedata
from typing import Any

_TAG_RE = re.compile(r"<[^>]+>")
_MULTI_SPACE_RE = re.compile(r"\s+")
_WRAPPER_ID_PREFIXES = ("Code_", "AliasCode_", "ExtensionAttribute_", "ResponseCode_")
_HYPHEN_MAP = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u2212": "-"})
_SUPERSCRIPT_MAP = str.maketrans({"²": "2", "³": "3", "⁺": "+", "⁻": "-"})


def normalize_text(text: str) -> str:
    """Normalize Unicode typography for search/matching without altering stored source citations."""
    out = unicodedata.normalize("NFKC", text).translate(_HYPHEN_MAP).translate(_SUPERSCRIPT_MAP)
    return _MULTI_SPACE_RE.sub(" ", out).strip()


def strip_html(raw_html: str) -> str:
    """Convert simple USDM narrative HTML into clean plain text."""
    unescaped = html.unescape(raw_html or "")
    text = _TAG_RE.sub(" ", unescaped)
    return _MULTI_SPACE_RE.sub(" ", html.unescape(text)).strip()


def is_placeholder_code(code_obj: dict[str, Any] | None, placeholder_codes: set[str]) -> bool:
    """Detect USDM placeholder codes (e.g., C17649) dynamically on Code or AliasCode dicts."""
    if not isinstance(code_obj, dict):
        return False
    if code_obj.get("code") in placeholder_codes:
        return True
    std = code_obj.get("standardCode")
    return isinstance(std, dict) and std.get("code") in placeholder_codes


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
    return isinstance(value, str) and value.startswith(_WRAPPER_ID_PREFIXES)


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
