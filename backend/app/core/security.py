"""Anti-leak and path-safety guards for TrialForge runtime loaders and uploads."""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path, PurePosixPath, PureWindowsPath

DENIED_SUBSTRINGS: tuple[str, ...] = (
    "organiser only",
    "organizer only",
    "library traceability",
)

_NON_WORD_RE = re.compile(r"[\W_]+", re.UNICODE)


class SecurityError(ValueError):
    """Raised when a path or archive member violates TrialForge safety rules."""


def _normalize_for_match(text: str) -> tuple[str, str]:
    """Return (separator-collapsed, compact) NFKC-casefolded forms with format chars stripped."""
    nfkc = unicodedata.normalize("NFKC", text).casefold()
    cleaned = "".join(ch for ch in nfkc if unicodedata.category(ch) != "Cf")
    spaced = _NON_WORD_RE.sub(" ", cleaned).strip()
    compact = _NON_WORD_RE.sub("", cleaned)
    return spaced, compact


def _check_denied_substrings(text: str, denied_substrings: tuple[str, ...], raw: str) -> None:
    spaced, compact = _normalize_for_match(text)
    for token in denied_substrings:
        tok_spaced, tok_compact = _normalize_for_match(token)
        if not tok_compact:
            continue
        if tok_spaced in spaced or tok_compact in compact:
            raise SecurityError(f"Blocked forbidden file reference matching {token!r}: {raw}")


def _has_traversal(normalized_slashes: str) -> bool:
    if ".." in PurePosixPath(normalized_slashes).parts:
        return True
    win_path = PureWindowsPath(normalized_slashes)
    if ".." in win_path.parts:
        return True
    # Catch drive-relative traversal like "C:../secret.json".
    after_drive = normalized_slashes[2:] if len(normalized_slashes) >= 2 and normalized_slashes[1] == ":" else ""
    return bool(after_drive and ".." in PurePosixPath(after_drive).parts)


def _is_absolute_or_drive(raw: str, normalized_slashes: str) -> bool:
    if normalized_slashes.startswith("/"):
        return True
    if PureWindowsPath(raw).drive or PureWindowsPath(raw).is_absolute():
        return True
    return len(normalized_slashes) >= 2 and normalized_slashes[1] == ":" and normalized_slashes[0].isalpha()


def assert_safe_path(
    path: str | Path,
    *,
    base_dir: Path | None = None,
    denied_substrings: tuple[str, ...] = DENIED_SUBSTRINGS,
) -> None:
    """Validate that ``path`` has no null/control chars, traversal, escape, or denied substrings.

    When ``base_dir`` is provided, checks denied substrings against the resolved path
    relative to ``base_dir`` (prevents symlink aliases and parent-dir false positives).
    When ``base_dir`` is ``None``, also rejects absolute and drive-prefixed paths.
    """
    raw = str(path)
    if "\x00" in raw or "\r" in raw or "\n" in raw:
        raise SecurityError(f"Blocked control or null character in path: {raw!r}")

    normalized_slashes = raw.replace("\\", "/")
    if _has_traversal(normalized_slashes):
        raise SecurityError(f"Blocked path traversal in: {raw}")

    if base_dir is not None:
        resolved_base = base_dir.resolve()
        candidate = (resolved_base / Path(path)).resolve() if not Path(path).is_absolute() else Path(path).resolve()
        try:
            rel = candidate.relative_to(resolved_base)
        except ValueError as exc:
            raise SecurityError(f"Path escapes allowed base directory ({resolved_base}): {raw}") from exc
        _check_denied_substrings(rel.as_posix(), denied_substrings, raw)
        return

    if _is_absolute_or_drive(raw, normalized_slashes):
        raise SecurityError(f"Blocked absolute or drive-prefixed path: {raw}")

    _check_denied_substrings(normalized_slashes, denied_substrings, raw)


def assert_safe_zip_member(member_name: str, *, denied_substrings: tuple[str, ...] = DENIED_SUBSTRINGS) -> None:
    """Validate a zip archive member name before extraction."""
    assert_safe_path(member_name, base_dir=None, denied_substrings=denied_substrings)
