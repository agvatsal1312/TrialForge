"""Anti-leak and path-safety guards for TrialForge runtime loaders and uploads."""

from __future__ import annotations

from pathlib import Path, PurePosixPath

DENIED_SUBSTRINGS: tuple[str, ...] = (
    "organiser only",
    "organizer only",
    "library traceability",
)


class SecurityError(ValueError):
    """Raised when a path or archive member violates TrialForge safety rules."""


def assert_safe_path(
    path: str | Path,
    *,
    base_dir: Path | None = None,
    denied_substrings: tuple[str, ...] = DENIED_SUBSTRINGS,
) -> None:
    """Validate that ``path`` has no traversal, absolute escape, or denied substrings.

    Raises:
        SecurityError: If any safety rule is violated.
    """
    raw = str(path)
    normalized_slashes = raw.replace("\\", "/")
    lowered = normalized_slashes.lower()

    for token in denied_substrings:
        if token in lowered:
            raise SecurityError(f"Blocked forbidden file reference matching {token!r}: {raw}")

    # Check POSIX-style traversal segments (works for zip member names and local paths).
    parts = PurePosixPath(normalized_slashes).parts
    if ".." in parts:
        raise SecurityError(f"Blocked path traversal in: {raw}")

    if base_dir is not None:
        resolved_base = base_dir.resolve()
        candidate = (resolved_base / Path(path)).resolve() if not Path(path).is_absolute() else Path(path).resolve()
        try:
            candidate.relative_to(resolved_base)
        except ValueError as exc:
            raise SecurityError(f"Path escapes allowed base directory ({resolved_base}): {raw}") from exc


def assert_safe_zip_member(member_name: str, *, denied_substrings: tuple[str, ...] = DENIED_SUBSTRINGS) -> None:
    """Validate a zip archive member name before extraction."""
    normalized = member_name.replace("\\", "/")
    if normalized.startswith("/") or (len(normalized) >= 2 and normalized[1] == ":"):
        raise SecurityError(f"Blocked absolute path in archive member: {member_name}")
    assert_safe_path(normalized, denied_substrings=denied_substrings)
