"""Upload validation and stdlib XML/zip safety guards for TrialForge protocol uploads."""

from __future__ import annotations

import io
import posixpath
import stat
import xml.parsers.expat as expat
import zipfile
import zlib
from pathlib import Path

from app.config import TrialForgeConfig, get_config
from app.core.security import SecurityError, assert_safe_path, assert_safe_zip_member

_BYTES_PER_MB = 1024 * 1024
_CHUNK_SIZE = 65_536
_BOMS = (b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff", b"\x00\x00\xfe\xff", b"\xff\xfe\x00\x00")
_ALLOWED_MIME_TYPES: dict[str, set[str]] = {
    ".json": {"application/json", "text/json", "text/plain", "application/octet-stream"},
    ".docx": {
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/zip",
        "application/octet-stream",
    },
}


def _new_xml_dtd_guard(member_name: str) -> expat.XMLParserType:
    """Create an incremental expat parser that blocks DOCTYPE/ENTITY (UTF-8/UTF-16; UTF-32 fails closed)."""
    parser = expat.ParserCreate()

    def _reject_doctype(*_args: object) -> None:
        raise SecurityError(f"Blocked forbidden XML DOCTYPE declaration in {member_name}")

    def _reject_entity(*_args: object) -> None:
        raise SecurityError(f"Blocked forbidden XML ENTITY declaration in {member_name}")

    parser.StartDoctypeDeclHandler = _reject_doctype
    parser.EntityDeclHandler = _reject_entity
    parser.UnparsedEntityDeclHandler = _reject_entity
    return parser


def _looks_like_xml(head: bytes) -> bool:
    sample = head
    for bom in _BOMS:
        if sample.startswith(bom):
            sample = sample[len(bom) :]
            break
    stripped = sample.lstrip(b" \t\r\n\x00")
    return stripped.startswith(b"<")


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

    if size_bytes <= 0:
        raise SecurityError(f"Upload file must be non-empty: {size_bytes} bytes")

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
    """Check DOCX zip hygiene, streaming decompression ratio, and reject XXE/DTD XML incrementally."""
    cfg = config or get_config()
    max_entries = cfg.uploads.max_zip_entries
    max_ratio = cfg.uploads.max_zip_ratio
    # 1 MiB floor avoids false positives on tiny legitimate Word docs with repetitive XML styles.
    max_uncompressed = max(_BYTES_PER_MB, int(len(payload) * max_ratio))

    if len(payload) > cfg.uploads.max_docx_mb * _BYTES_PER_MB:
        raise SecurityError(f"DOCX exceeds {cfg.uploads.max_docx_mb} MB limit: {len(payload)} bytes")

    try:
        zf = zipfile.ZipFile(io.BytesIO(payload), "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise SecurityError("Invalid DOCX archive (not a readable zip file)") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > max_entries:
            raise SecurityError(f"DOCX zip exceeds max entry count ({max_entries}): {len(infos)}")

        seen_names: set[str] = set()
        total_uncompressed = 0
        for info in infos:
            if not info.filename:
                raise SecurityError("Blocked empty archive member name in DOCX")
            if info.filename != info.filename.rstrip():
                raise SecurityError(f"Blocked archive member with trailing whitespace in DOCX: {info.filename!r}")
            assert_safe_zip_member(info.filename)

            if info.flag_bits & 0x1:
                raise SecurityError(f"Blocked encrypted archive member in DOCX: {info.filename}")

            mode = info.external_attr >> 16
            ftype = stat.S_IFMT(mode)
            if ftype == stat.S_IFLNK:
                raise SecurityError(f"Blocked symlink entry in DOCX: {info.filename}")
            if ftype and ftype not in (stat.S_IFREG, stat.S_IFDIR):
                raise SecurityError(f"Blocked non-regular entry in DOCX: {info.filename}")

            norm_name = posixpath.normpath(info.filename.replace("\\", "/")).lstrip("/").casefold()
            if norm_name in ("", "."):
                raise SecurityError(f"Blocked degenerate archive member name in DOCX: {info.filename!r}")
            if norm_name in seen_names:
                raise SecurityError(f"Blocked duplicate archive member in DOCX: {info.filename}")
            seen_names.add(norm_name)

            if info.is_dir():
                if info.file_size > 0 or info.compress_size > 0:
                    raise SecurityError(f"Blocked non-empty directory entry in DOCX: {info.filename}")
                continue

            ext_is_xml = info.filename.lower().endswith((".xml", ".rels"))
            parser: expat.XMLParserType | None = _new_xml_dtd_guard(info.filename) if ext_is_xml else None
            first_chunk = True
            try:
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
                        if first_chunk and parser is None and _looks_like_xml(chunk):
                            parser = _new_xml_dtd_guard(info.filename)
                        first_chunk = False
                        if parser is not None:
                            parser.Parse(chunk, False)
                if parser is not None:
                    parser.Parse(b"", True)
            except SecurityError:
                raise
            except (expat.ExpatError, ValueError) as exc:
                raise SecurityError(f"Blocked invalid or unsupported XML in {info.filename}: {exc}") from exc
            except (zipfile.BadZipFile, zlib.error, RuntimeError, NotImplementedError, EOFError) as exc:
                raise SecurityError(f"Corrupt or unreadable DOCX member {info.filename}: {exc}") from exc
