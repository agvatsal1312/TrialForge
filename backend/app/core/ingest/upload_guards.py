"""Upload validation and stdlib XML/zip safety guards for TrialForge protocol uploads."""

from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path

from app.config import TrialForgeConfig, get_config
from app.core.security import SecurityError, assert_safe_path, assert_safe_zip_member

_BYTES_PER_MB = 1024 * 1024
_FORBIDDEN_XML_RE = re.compile(rb"<!\s*(DOCTYPE|ENTITY)\b", re.IGNORECASE)
_CHUNK_SIZE = 65_536
_ALLOWED_MIME_TYPES: dict[str, set[str]] = {
    ".json": {"application/json", "text/json", "text/plain", "application/octet-stream"},
    ".docx": {
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/zip",
        "application/octet-stream",
    },
}


def validate_upload_metadata(
    filename: str,
    size_bytes: int,
    *,
    content_type: str | None = None,
    config: TrialForgeConfig | None = None,
) -> str:
    """Validate upload filename, extension, optional MIME type, and compressed size cap."""
    cfg = config or get_config()
    assert_safe_path(filename, base_dir=None)

    ext = Path(filename).suffix.lower()
    allowed = {e.lower() for e in cfg.uploads.allowed_extensions}
    if ext not in allowed:
        raise SecurityError(f"Unsupported upload extension {ext!r}. Allowed: {sorted(allowed)}")

    if content_type:
        mime = content_type.split(";", 1)[0].strip().lower()
        valid_mimes = _ALLOWED_MIME_TYPES.get(ext, set())
        if valid_mimes and mime not in valid_mimes:
            raise SecurityError(f"Unsupported MIME type {mime!r} for extension {ext!r}")

    limit_mb = cfg.uploads.max_json_mb if ext == ".json" else cfg.uploads.max_docx_mb
    if size_bytes > limit_mb * _BYTES_PER_MB:
        raise SecurityError(f"Upload exceeds {limit_mb} MB limit for {ext}: {size_bytes} bytes")
    return ext


def validate_docx_bytes(payload: bytes, *, config: TrialForgeConfig | None = None) -> None:
    """Check DOCX zip entry cap, streaming decompression ratio, and reject XXE/DTD XML."""
    cfg = config or get_config()
    max_entries = cfg.uploads.max_zip_entries
    max_ratio = cfg.uploads.max_zip_ratio
    max_uncompressed = max(1, int(len(payload) * max_ratio))

    if len(payload) > cfg.uploads.max_docx_mb * _BYTES_PER_MB:
        raise SecurityError(f"DOCX exceeds {cfg.uploads.max_docx_mb} MB limit: {len(payload)} bytes")

    try:
        zf = zipfile.ZipFile(io.BytesIO(payload), "r")
    except zipfile.BadZipFile as exc:
        raise SecurityError("Invalid DOCX archive (not a readable zip file)") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > max_entries:
            raise SecurityError(f"DOCX zip exceeds max entry count ({max_entries}): {len(infos)}")

        total_uncompressed = 0
        for info in infos:
            assert_safe_zip_member(info.filename)
            if info.is_dir():
                continue
            low = info.filename.lower()
            is_xml = low.endswith((".xml", ".rels"))
            tail = b""
            with zf.open(info, "r") as stream:
                while True:
                    chunk = stream.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    total_uncompressed += len(chunk)
                    if total_uncompressed > max_uncompressed:
                        raise SecurityError(
                            f"DOCX zip decompression ratio exceeds {max_ratio}x limit"
                        )
                    if is_xml:
                        window = tail + chunk
                        if _FORBIDDEN_XML_RE.search(window):
                            raise SecurityError(
                                f"Blocked forbidden XML declaration (DOCTYPE/ENTITY) in {info.filename}"
                            )
                        tail = window[-32:]
