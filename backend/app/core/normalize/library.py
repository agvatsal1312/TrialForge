"""Global Library Dataset-JSON v1.1.0 loader, normalizers, and SQLite view builder."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.config import REPO_ROOT, TrialForgeConfig, get_config
from app.core.security import SecurityError, assert_safe_path
from app.db.database import _WRITE_LOCK, connect, init_db

_BYTES_PER_MB = 1024 * 1024
_COND_RE = re.compile(r'([A-Za-z0-9_]+)\s*(?:=|EQ)\s*("[^"]*"|\'[^\']*\'|[^\s,;=]+)', re.IGNORECASE)
_COLUMN_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_DOMAIN_PREFIX_RE = re.compile(r"^([A-Za-z0-9_]+)\s*:\s*(.*)$")
_QNAM_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,7}$")
_NOT_SUBMITTED_RE = re.compile(r"\bnot\s+submitted\b", re.IGNORECASE)

_CANONICAL_SINGLE_SHEETS: dict[str, str] = {
    "cdash": "Form_Templates",
    "edit_checks": "EditChecks",
    "dmp": "DMP_Items",
    "report_list": "ReviewReports",
}


class DtaSpecClause(BaseModel):
    domain: str | None = None
    conditions: list[str] = Field(default_factory=list)
    columns: list[str] = Field(default_factory=list)
    unparsed: list[str] = Field(default_factory=list)
    normalized_where: str | None = None


class LibraryRow(BaseModel):
    artifact: str
    source_sheet: str
    sheet_seq: int | None = None
    library_level: str | None = None
    is_shared: bool = False
    payload: dict[str, Any]


class LibraryBundle(BaseModel):
    rows: list[LibraryRow] = Field(default_factory=list)
    counts_by_artifact: dict[str, int] = Field(default_factory=dict)
    ecrf_codelist_ids: set[str] = Field(default_factory=set)
    sdtm_codelist_ids_stripped: set[str] = Field(default_factory=set)
    sdtm_only_codelists: list[str] = Field(default_factory=list)


def _resolve_repo_path(raw: str) -> Path:
    path = Path(raw)
    return path if path.is_absolute() else REPO_ROOT / path


def _reject_nan_constant(token: str) -> Any:
    raise ValueError(f"Non-standard JSON numeric constant not allowed: {token}")


def _split_quote_aware(text: str, delimiter: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    in_quote: str | None = None
    for idx, ch in enumerate(text):
        if ch in ('"', "'") and (idx == 0 or text[idx - 1] != "\\"):
            if in_quote is None:
                in_quote = ch
            elif in_quote == ch:
                in_quote = None
            buf.append(ch)
        elif ch == delimiter and in_quote is None:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    return parts


def strip_cl_prefix(codelist_id: str | None) -> str | None:
    """Normalize SDTM 'CL.<code>' IDs (case-insensitive) to match eCRF codelist IDs."""
    if codelist_id is None:
        return None
    val = str(codelist_id).strip()
    if val[:3].upper() == "CL.":
        val = val[3:].strip()
    return val or None


def is_not_submitted(annotation: str | None) -> bool:
    """Rule-based check for fields intentionally excluded from SDTM submission."""
    return bool(annotation and _NOT_SUBMITTED_RE.search(annotation))


def is_valid_suppxx_target(domain: str | None, variable: str | None, sdtm_domains: set[str]) -> bool:
    """Validate SUPP<DOMAIN> supplemental qualifier target (valid CDISC QNAM <= 8 chars)."""
    if not domain or not variable:
        return False
    dom = domain.strip().upper()
    var = variable.strip().upper()
    if not dom.startswith("SUPP") or len(dom) <= 4:
        return False
    parent = dom[4:]
    if parent.startswith("SUPP"):
        return False
    upper_domains = {d.strip().upper() for d in sdtm_domains if d and d.strip()}
    return parent in upper_domains and bool(_QNAM_RE.fullmatch(var))


def classify_codelist_or_unit(
    value: str | None,
    ecrf_codelist_ids: set[str],
    unit_allow_list: set[str],
) -> Literal["codelist", "unit", "unknown"] | None:
    """Split eCRF CODELIST_UNIT values into codelist references vs real unit strings."""
    if value is None or not str(value).strip():
        return None
    val = str(value).strip()
    stripped = strip_cl_prefix(val)
    if val in ecrf_codelist_ids or (stripped is not None and stripped in ecrf_codelist_ids):
        return "codelist"
    if val in unit_allow_list:
        return "unit"
    return "unknown"


def parse_dta_specialization(spec: str | None) -> list[DtaSpecClause]:
    """Parse DTA DATASET_SPECIALIZATION strings (quote-aware; '=' -> 'EQ'; prose -> unparsed)."""
    if not spec or not str(spec).strip():
        return []
    clauses: list[DtaSpecClause] = []
    for segment in _split_quote_aware(str(spec), ";"):
        seg = segment.strip()
        if not seg:
            continue
        domain: str | None = None
        body = seg
        m_dom = _DOMAIN_PREFIX_RE.match(seg)
        if m_dom:
            domain = m_dom.group(1).upper()
            body = m_dom.group(2).strip()

        conditions: list[str] = []
        columns: list[str] = []
        unparsed: list[str] = []
        for part in _split_quote_aware(body, ","):
            item = part.strip()
            if not item:
                continue
            m_cond = _COND_RE.fullmatch(item)
            if m_cond:
                lhs, rhs = m_cond.group(1).upper(), m_cond.group(2).strip()
                conditions.append(f"{lhs} EQ {rhs}")
            elif _COLUMN_RE.fullmatch(item):
                columns.append(item.upper())
            else:
                unparsed.append(item)

        normalized_where = " AND ".join(conditions) if conditions else None
        clauses.append(
            DtaSpecClause(
                domain=domain,
                conditions=conditions,
                columns=columns,
                unparsed=unparsed,
                normalized_where=normalized_where,
            )
        )
    return clauses


def load_library(
    library_dir: Path | None = None,
    *,
    config: TrialForgeConfig | None = None,
) -> LibraryBundle:
    """Load all 7 Dataset-JSON v1.1.0 Library files with normalized columns and metadata."""
    cfg = config or get_config()
    base = (library_dir if library_dir is not None else _resolve_repo_path(cfg.paths.library_dir)).resolve()
    max_bytes = cfg.uploads.max_json_mb * _BYTES_PER_MB
    file_map = {
        "ecrf": cfg.library_files.ecrf,
        "cdash": cfg.library_files.cdash,
        "edit_checks": cfg.library_files.edit_checks,
        "dmp": cfg.library_files.dmp,
        "report_list": cfg.library_files.report_list,
        "dta": cfg.library_files.dta,
        "sdtm": cfg.library_files.sdtm,
    }

    rows: list[LibraryRow] = []
    counts: dict[str, int] = {}
    ecrf_cl: set[str] = set()
    sdtm_cl: set[str] = set()

    for artifact, filename in file_map.items():
        # Validate relative filename against resolved base (avoids double-nesting relative paths).
        assert_safe_path(filename, base_dir=base)
        path = base / filename
        if not path.is_file():
            raise FileNotFoundError(f"Library Dataset-JSON file not found: {path}")
        if path.stat().st_size > max_bytes:
            raise SecurityError(f"Library file exceeds {cfg.uploads.max_json_mb} MB limit: {filename}")

        ds = json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_nan_constant)
        if not isinstance(ds, dict):
            raise ValueError(f"Library Dataset-JSON root must be an object: {filename}")
        cols_raw = ds.get("columns")
        raw_rows = ds.get("rows")
        if not isinstance(cols_raw, list) or not isinstance(raw_rows, list):
            raise ValueError(f"Library Dataset-JSON missing list columns/rows: {filename}")
        cols = [col["name"] for col in cols_raw]
        expected_records = ds.get("records")
        if isinstance(expected_records, int) and not isinstance(expected_records, bool):
            if expected_records != len(raw_rows):
                raise ValueError(
                    f"Library Dataset-JSON record count mismatch in {filename}: "
                    f"records={expected_records}, actual={len(raw_rows)}"
                )
        counts[artifact] = len(raw_rows)

        for raw in raw_rows:
            payload = dict(zip(cols, raw, strict=True))
            # EditChecks uses LIBRARY_LEVEL while the other 6 files use LIBRARYLEVEL.
            raw_ll = (
                payload.get("LIBRARY_LEVEL")
                if payload.get("LIBRARY_LEVEL") is not None
                else payload.get("LIBRARYLEVEL")
            )
            library_level = str(raw_ll).strip() if raw_ll is not None and str(raw_ll).strip() else None

            raw_sheet = payload.get("SOURCE_SHEET")
            source_sheet = str(raw_sheet) if raw_sheet else _CANONICAL_SINGLE_SHEETS.get(artifact, artifact)
            seq_raw = payload.get("SHEET_SEQ")
            sheet_seq = seq_raw if isinstance(seq_raw, int) and not isinstance(seq_raw, bool) else None
            is_shared = artifact == "sdtm" or (artifact == "dta" and library_level is None)

            if artifact == "ecrf" and source_sheet == "Codelists":
                cid = strip_cl_prefix(payload.get("CODELISTID"))
                if cid:
                    ecrf_cl.add(cid)
            elif artifact == "sdtm" and source_sheet == "Codelists":
                stripped = strip_cl_prefix(payload.get("CODELISTID"))
                if stripped:
                    sdtm_cl.add(stripped)

            rows.append(
                LibraryRow(
                    artifact=artifact,
                    source_sheet=source_sheet,
                    sheet_seq=sheet_seq,
                    library_level=library_level,
                    is_shared=is_shared,
                    payload=payload,
                )
            )

    return LibraryBundle(
        rows=rows,
        counts_by_artifact=counts,
        ecrf_codelist_ids=ecrf_cl,
        sdtm_codelist_ids_stripped=sdtm_cl,
        sdtm_only_codelists=sorted(sdtm_cl - ecrf_cl),
    )


_LIBRARY_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS library_rows (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    artifact TEXT NOT NULL,
    source_sheet TEXT NOT NULL,
    sheet_seq INTEGER,
    library_level TEXT,
    is_shared INTEGER NOT NULL DEFAULT 0 CHECK (is_shared IN (0, 1)),
    payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_library_rows_lookup
    ON library_rows (artifact, source_sheet, library_level);

DROP VIEW IF EXISTS v_library_ecrf_forms;
CREATE VIEW v_library_ecrf_forms AS
    SELECT id, sheet_seq, library_level, is_shared, payload_json
    FROM library_rows WHERE artifact = 'ecrf' AND source_sheet = 'Forms';

DROP VIEW IF EXISTS v_library_ecrf_fields;
CREATE VIEW v_library_ecrf_fields AS
    SELECT id, sheet_seq, library_level, is_shared, payload_json
    FROM library_rows WHERE artifact = 'ecrf' AND source_sheet = 'Fields';

DROP VIEW IF EXISTS v_library_ecrf_codelists;
CREATE VIEW v_library_ecrf_codelists AS
    SELECT id, sheet_seq, library_level, is_shared, payload_json
    FROM library_rows WHERE artifact = 'ecrf' AND source_sheet = 'Codelists';

DROP VIEW IF EXISTS v_library_cdash;
CREATE VIEW v_library_cdash AS
    SELECT id, sheet_seq, library_level, is_shared, payload_json
    FROM library_rows WHERE artifact = 'cdash';

DROP VIEW IF EXISTS v_library_edit_checks;
CREATE VIEW v_library_edit_checks AS
    SELECT id, sheet_seq, library_level, is_shared, payload_json
    FROM library_rows WHERE artifact = 'edit_checks';

DROP VIEW IF EXISTS v_library_dmp;
CREATE VIEW v_library_dmp AS
    SELECT id, sheet_seq, library_level, is_shared, payload_json
    FROM library_rows WHERE artifact = 'dmp';

DROP VIEW IF EXISTS v_library_report_list;
CREATE VIEW v_library_report_list AS
    SELECT id, sheet_seq, library_level, is_shared, payload_json
    FROM library_rows WHERE artifact = 'report_list';

DROP VIEW IF EXISTS v_library_dta;
CREATE VIEW v_library_dta AS
    SELECT id, source_sheet, sheet_seq, library_level, is_shared, payload_json
    FROM library_rows WHERE artifact = 'dta';

DROP VIEW IF EXISTS v_library_sdtm_datasets;
CREATE VIEW v_library_sdtm_datasets AS
    SELECT id, sheet_seq, library_level, is_shared, payload_json
    FROM library_rows WHERE artifact = 'sdtm' AND source_sheet = 'Datasets';

DROP VIEW IF EXISTS v_library_sdtm_variables;
CREATE VIEW v_library_sdtm_variables AS
    SELECT id, sheet_seq, library_level, is_shared, payload_json
    FROM library_rows WHERE artifact = 'sdtm' AND source_sheet = 'Variables';

DROP VIEW IF EXISTS v_library_sdtm_codelists;
CREATE VIEW v_library_sdtm_codelists AS
    SELECT id, sheet_seq, library_level, is_shared, payload_json
    FROM library_rows WHERE artifact = 'sdtm' AND source_sheet = 'Codelists';
"""


def load_library_into_sqlite(db_path: Path, bundle: LibraryBundle, *, allow_empty: bool = False) -> int:
    """Replace ``library_rows`` and normalized SQLite views with ``bundle``."""
    if not bundle.rows and not allow_empty:
        raise ValueError("Refusing to wipe library_rows with an empty LibraryBundle (pass allow_empty=True).")
    if not db_path.is_file():
        init_db(db_path)

    with _WRITE_LOCK:
        conn: sqlite3.Connection = connect(db_path)
        try:
            conn.executescript(_LIBRARY_SCHEMA_SQL)
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute("DELETE FROM library_rows;")
            conn.executemany(
                """
                INSERT INTO library_rows (artifact, source_sheet, sheet_seq, library_level, is_shared, payload_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        row.artifact,
                        row.source_sheet,
                        row.sheet_seq,
                        row.library_level,
                        int(row.is_shared),
                        json.dumps(row.payload, ensure_ascii=False, allow_nan=False),
                    )
                    for row in bundle.rows
                ],
            )
            conn.commit()
            return len(bundle.rows)
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
