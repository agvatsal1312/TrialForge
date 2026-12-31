"""Deterministic python-docx parser for ICH M11 clinical trial protocols."""

from __future__ import annotations

import io
import re
from pathlib import Path

from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph
from pydantic import BaseModel, Field

from app.config import TrialForgeConfig, get_config
from app.core.ingest.upload_guards import validate_docx_bytes, validate_upload_metadata
from app.core.security import SecurityError, assert_safe_path
from app.db.database import _WRITE_LOCK, connect

_BYTES_PER_MB = 1024 * 1024
_SECTION_HEADING_RE = re.compile(r"^(\d+(?:\.\d+)*)\s+\S")
_FOOTNOTE_SPLIT_RE = re.compile(r"\(([a-z])\)\s*", re.IGNORECASE)


class ParsedDocx(BaseModel):
    title_metadata: dict[str, str] = Field(default_factory=dict)
    amendment_details: list[dict[str, str]] = Field(default_factory=list)
    ae_reporting_table: list[dict[str, str]] = Field(default_factory=list)
    soa_footnotes: dict[str, str] = Field(default_factory=dict)
    docx_sections: dict[str, str] = Field(default_factory=dict)


def _table_as_dicts(table: Table) -> list[dict[str, str]]:
    if not table.rows:
        return []
    headers = [cell.text.strip().replace("\n", " ") for cell in table.rows[0].cells]
    rows: list[dict[str, str]] = []
    for row in table.rows[1:]:
        vals = [cell.text.strip() for cell in row.cells]
        if any(vals):
            rows.append(dict(zip(headers, vals, strict=False)))
    return rows


def _serialize_table(table: Table) -> str:
    lines: list[str] = []
    for row in table.rows:
        vals = [cell.text.strip().replace("\n", " ") for cell in row.cells]
        if any(vals):
            lines.append(" | ".join(vals))
    return "\n".join(lines)


def _extract_soa_footnotes(text: str) -> dict[str, str]:
    body = re.sub(r"^\s*notes?\s*:\s*", "", text, flags=re.IGNORECASE).strip()
    parts = _FOOTNOTE_SPLIT_RE.split(body)
    # split() produces: [prefix, key1, val1, key2, val2, ...]
    footnotes: dict[str, str] = {}
    for idx in range(1, len(parts) - 1, 2):
        key = parts[idx].lower()
        val = parts[idx + 1].strip().rstrip(";").strip()
        if val:
            footnotes[key] = val
    return footnotes


def _append_section(docx_sections: dict[str, str], section_id: str, buf: list[str]) -> None:
    content = "\n".join(buf).strip()
    if section_id in docx_sections and docx_sections[section_id] and content:
        docx_sections[section_id] = f"{docx_sections[section_id]}\n{content}"
    elif section_id not in docx_sections or content:
        docx_sections[section_id] = content


def parse_docx_bytes(
    payload: bytes,
    *,
    filename: str = "protocol.docx",
    content_type: str | None = None,
    config: TrialForgeConfig | None = None,
) -> ParsedDocx:
    """Validate and deterministically extract ICH M11 enrichment structures from DOCX bytes."""
    validate_upload_metadata(filename, len(payload), content_type=content_type, config=config)
    validate_docx_bytes(payload, config=config)

    try:
        doc = Document(io.BytesIO(payload))
    except (KeyError, PackageNotFoundError, ValueError) as exc:
        raise SecurityError(f"Invalid DOCX package structure: {exc}") from exc

    docx_sections: dict[str, str] = {}
    section_buf: list[str] = []
    current_sec: str | None = None
    soa_footnotes: dict[str, str] = {}
    title_metadata: dict[str, str] = {}
    amendment_details: list[dict[str, str]] = []
    ae_reporting_table: list[dict[str, str]] = []

    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            para = Paragraph(child, doc)
            text = para.text.strip()
            style_name = (para.style.name if para.style else "").lower()
            if "heading" in style_name:
                match = _SECTION_HEADING_RE.match(text)
                if match:
                    if current_sec is not None:
                        _append_section(docx_sections, current_sec, section_buf)
                    current_sec = match.group(1)
                    section_buf = []
                    continue
            if not text:
                continue
            if current_sec == "1.3" and text.lower().startswith(("note:", "notes:")):
                soa_footnotes.update(_extract_soa_footnotes(text))
            if current_sec is not None:
                section_buf.append(text)
        elif isinstance(child, CT_Tbl):
            table = Table(child, doc)
            if current_sec is not None:
                table_text = _serialize_table(table)
                if table_text:
                    section_buf.append(table_text)
            if not table.rows:
                continue
            headers = [c.text.strip().lower().replace("\n", " ") for c in table.rows[0].cells]
            if headers == ["item", "entry"] and not title_metadata:
                for row in table.rows[1:]:
                    if len(row.cells) >= 2:
                        k = row.cells[0].text.strip().rstrip(":").strip()
                        v = row.cells[1].text.strip()
                        if k:
                            title_metadata[k] = v
            elif "change" in headers and "sections affected" in headers and not amendment_details:
                amendment_details = _table_as_dicts(table)
            elif "event type" in headers and any("reportable period" in h for h in headers) and not ae_reporting_table:
                ae_reporting_table = _table_as_dicts(table)

    if current_sec is not None:
        _append_section(docx_sections, current_sec, section_buf)

    return ParsedDocx(
        title_metadata=title_metadata,
        amendment_details=amendment_details,
        ae_reporting_table=ae_reporting_table,
        soa_footnotes=soa_footnotes,
        docx_sections=docx_sections,
    )


def parse_docx_file(
    docx_path: Path | str,
    *,
    base_dir: Path | None = None,
    config: TrialForgeConfig | None = None,
) -> ParsedDocx:
    """Safely read and parse an ICH M11 DOCX file from disk."""
    cfg = config or get_config()
    path = Path(docx_path)
    assert_safe_path(path, base_dir=base_dir)

    effective_base = base_dir.resolve() if base_dir is not None else Path.cwd().resolve()
    target = (effective_base / path).resolve() if not path.is_absolute() else path.resolve()
    assert_safe_path(target, base_dir=effective_base)

    allowed_exts = {e.lower() for e in cfg.uploads.allowed_extensions}
    for candidate in (path, target):
        if candidate.suffix.lower() not in allowed_exts or candidate.suffix.lower() != ".docx":
            raise SecurityError(f"Unsupported DOCX file extension {candidate.suffix!r}")
    if not target.is_file():
        raise FileNotFoundError(f"DOCX file not found: {path.name}")
    max_bytes = cfg.uploads.max_docx_mb * _BYTES_PER_MB
    with target.open("rb") as fh:
        raw = fh.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise SecurityError(f"DOCX exceeds {cfg.uploads.max_docx_mb} MB limit")
    return parse_docx_bytes(raw, filename=target.name, config=cfg)


def persist_docx_sections(db_path: Path, study_id: str, version_id: str, parsed: ParsedDocx) -> int:
    """Store extracted ICH M11 DOCX sections in narrative_sections with source='docx'."""
    with _WRITE_LOCK:
        conn = connect(db_path)
        try:
            conn.execute("BEGIN IMMEDIATE;")
            for section_id, text_plain in parsed.docx_sections.items():
                conn.execute(
                    """
                    INSERT INTO narrative_sections
                        (study_id, version_id, section_id, source, text_plain, text_html_raw)
                    VALUES (?, ?, ?, 'docx', ?, NULL)
                    ON CONFLICT(study_id, version_id, section_id, source) DO UPDATE SET
                        text_plain = excluded.text_plain
                    """,
                    (study_id, version_id, section_id, text_plain),
                )
            conn.commit()
            return len(parsed.docx_sections)
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
