"""Global Library Dataset-JSON v1.1.0 loader, normalizers, and SQLite view builder."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.config import TrialForgeConfig, get_config
from app.core.security import assert_safe_path
from app.db.database import _WRITE_LOCK, connect

_COND_RE = re.compile(r'([A-Za-z0-9_]+)\s*(?:=|EQ)\s*("[^"]*"|\'[^\']*\'|[^\s,;]+)', re.IGNORECASE)
_DOMAIN_PREFIX_RE = re.compile(r"^([A-Za-z0-9_]+)\s*:\s*(.*)$")


class DtaSpecClause(BaseModel):
    domain: str | None = None
    conditions: list[str] = Field(default_factory=list)
    columns: list[str] = Field(default_factory=list)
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


def strip_cl_prefix(codelist_id: str | None) -> str | None:
    """Normalize SDTM 'CL.<code>' IDs to match eCRF codelist IDs."""
    if not codelist_id:
        return None
    val = str(codelist_id).strip()
    return val[3:] if val.startswith("CL.") else val


def is_not_submitted(annotation: str | None) -> bool:
    """Rule-based check for fields intentionally excluded from SDTM submission."""
    return bool(annotation and "not submitted" in annotation.lower())


def is_valid_suppxx_target(domain: str | None, variable: str | None, sdtm_domains: set[str]) -> bool:
    """Validate SUPP<DOMAIN> supplemental qualifier target (QNAM <= 8 chars)."""
    if not domain or not variable:
        return False
    dom = domain.strip().upper()
    var = variable.strip().upper()
    if not dom.startswith("SUPP") or len(dom) <= 4:
        return False
    parent = dom[4:]
    return parent in sdtm_domains and 1 <= len(var) <= 8


def classify_codelist_or_unit(
    value: str | None,
    ecrf_codelist_ids: set[str],
    unit_allow_list: set[str],
) -> Literal["codelist", "unit", "unknown"] | None:
    """Split eCRF CODELIST_UNIT values into codelist references vs real unit strings."""
    if value is None or not str(value).strip():
        return None
    val = str(value).strip()
    if val in ecrf_codelist_ids or strip_cl_prefix(val) in ecrf_codelist_ids:
        return "codelist"
    if val in unit_allow_list:
        return "unit"
    return "unknown"


def parse_dta_specialization(spec: str | None) -> list[DtaSpecClause]:
    """Parse DTA DATASET_SPECIALIZATION strings (normalizes '=' to 'EQ', handles multi-domain/AND/col lists)."""
    if not spec or not str(spec).strip():
        return []
    clauses: list[DtaSpecClause] = []
    for segment in str(spec).split(";"):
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
        for part in body.split(","):
            item = part.strip()
            if not item:
                continue
            m_cond = _COND_RE.fullmatch(item)
            if m_cond:
                lhs, rhs = m_cond.group(1).upper(), m_cond.group(2).strip()
                conditions.append(f"{lhs} EQ {rhs}")
            else:
                columns.append(item.upper())

        normalized_where = " AND ".join(conditions) if conditions else None
        clauses.append(
            DtaSpecClause(
                domain=domain,
                conditions=conditions,
                columns=columns,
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
    base = library_dir or Path(cfg.paths.library_dir)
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
        path = base / filename
        assert_safe_path(path, base_dir=base)
        ds = json.loads(path.read_text(encoding="utf-8"))
        cols = [col["name"] for col in ds.get("columns") or []]
        raw_rows = ds.get("rows") or []
        counts[artifact] = len(raw_rows)

        for raw in raw_rows:
            payload = dict(zip(cols, raw, strict=True))
            # EditChecks uses LIBRARY_LEVEL while the other 6 files use LIBRARYLEVEL.
            raw_ll = payload.get("LIBRARY_LEVEL") if "LIBRARY_LEVEL" in payload else payload.get("LIBRARYLEVEL")
            library_level = str(raw_ll).strip() if raw_ll is not None and str(raw_ll).strip() else None
            payload["library_level"] = library_level

            source_sheet = str(payload.get("SOURCE_SHEET") or artifact)
            seq_raw = payload.get("SHEET_SEQ")
            sheet_seq = int(seq_raw) if isinstance(seq_raw, int) else None
            is_shared = artifact == "sdtm" or library_level is None

            if artifact == "ecrf" and source_sheet == "Codelists" and payload.get("CODELISTID"):
                ecrf_cl.add(str(payload["CODELISTID"]).strip())
            elif artifact == "sdtm" and source_sheet == "Codelists" and payload.get("CODELISTID"):
                stripped = strip_cl_prefix(str(payload["CODELISTID"]))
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

CREATE VIEW IF NOT EXISTS v_library_ecrf_forms AS
    SELECT id, sheet_seq, library_level, payload_json
    FROM library_rows WHERE artifact = 'ecrf' AND source_sheet = 'Forms';

CREATE VIEW IF NOT EXISTS v_library_ecrf_fields AS
    SELECT id, sheet_seq, library_level, payload_json
    FROM library_rows WHERE artifact = 'ecrf' AND source_sheet = 'Fields';

CREATE VIEW IF NOT EXISTS v_library_sdtm_datasets AS
    SELECT id, sheet_seq, library_level, is_shared, payload_json
    FROM library_rows WHERE artifact = 'sdtm' AND source_sheet = 'Datasets';

CREATE VIEW IF NOT EXISTS v_library_sdtm_variables AS
    SELECT id, sheet_seq, library_level, is_shared, payload_json
    FROM library_rows WHERE artifact = 'sdtm' AND source_sheet = 'Variables';

CREATE VIEW IF NOT EXISTS v_library_sdtm_codelists AS
    SELECT id, sheet_seq, library_level, is_shared, payload_json
    FROM library_rows WHERE artifact = 'sdtm' AND source_sheet = 'Codelists';
"""


def load_library_into_sqlite(db_path: Path, bundle: LibraryBundle) -> int:
    """Replace ``library_rows`` and normalized SQLite views with ``bundle``."""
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
                        json.dumps(row.payload, ensure_ascii=False),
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
