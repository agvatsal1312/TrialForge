"""SQLite WAL initialization, schema, immutable audit triggers, and connection helpers."""

from __future__ import annotations

import logging
import sqlite3
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

# Single-process writer lock to avoid SQLITE_BUSY under async FastAPI jobs.
# shortcut: single-process lock only, move to a dedicated writer queue/Postgres if multi-worker is added.
_WRITE_LOCK = threading.Lock()

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS studies (
    study_id TEXT PRIMARY KEY,
    title TEXT,
    phase TEXT,
    therapeutic_area TEXT,
    blinding_schema TEXT,
    anchor_day INTEGER CHECK (anchor_day IN (0, 1) OR anchor_day IS NULL),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS protocol_versions (
    study_id TEXT NOT NULL,
    version_id TEXT NOT NULL,
    parent_version_id TEXT,
    input_mode TEXT NOT NULL CHECK (input_mode IN ('A', 'B', 'C')),
    is_hypothetical INTEGER NOT NULL DEFAULT 0 CHECK (is_hypothetical IN (0, 1)),
    change_request_json TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    expires_at TEXT,
    PRIMARY KEY (study_id, version_id),
    FOREIGN KEY (study_id) REFERENCES studies(study_id),
    FOREIGN KEY (study_id, parent_version_id) REFERENCES protocol_versions(study_id, version_id)
);

CREATE TABLE IF NOT EXISTS protocol_entities (
    study_id TEXT NOT NULL,
    version_id TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    m11_section TEXT,
    data_json TEXT NOT NULL,
    is_placeholder_code INTEGER NOT NULL DEFAULT 0 CHECK (is_placeholder_code IN (0, 1)),
    PRIMARY KEY (study_id, version_id, entity_type, entity_id),
    FOREIGN KEY (study_id, version_id) REFERENCES protocol_versions(study_id, version_id)
);

CREATE TABLE IF NOT EXISTS narrative_sections (
    study_id TEXT NOT NULL,
    version_id TEXT NOT NULL,
    section_id TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('docx', 'usdm')),
    text_plain TEXT NOT NULL,
    text_html_raw TEXT,
    PRIMARY KEY (study_id, version_id, section_id, source),
    FOREIGN KEY (study_id, version_id) REFERENCES protocol_versions(study_id, version_id)
);

CREATE TABLE IF NOT EXISTS protocol_enrichments (
    enrichment_id INTEGER PRIMARY KEY AUTOINCREMENT,
    study_id TEXT NOT NULL,
    version_id TEXT NOT NULL,
    target_entity_id TEXT NOT NULL,
    source_section TEXT,
    proposed_json TEXT NOT NULL,
    rationale TEXT,
    origin TEXT NOT NULL CHECK (origin IN ('deterministic', 'library', 'ai_generated', 'human_edited')),
    agent_run_id TEXT,
    review_status TEXT NOT NULL DEFAULT 'Needs review' CHECK (
        review_status IN ('Pending', 'Needs review', 'Changes requested', 'Approved', 'Blocked')
    ),
    row_version INTEGER NOT NULL DEFAULT 1 CHECK (row_version >= 1),
    FOREIGN KEY (study_id, version_id) REFERENCES protocol_versions(study_id, version_id)
);

CREATE TABLE IF NOT EXISTS artifact_rows (
    row_id INTEGER PRIMARY KEY AUTOINCREMENT,
    study_id TEXT NOT NULL,
    version_id TEXT NOT NULL,
    artifact_type TEXT NOT NULL,
    sheet_name TEXT,
    logical_key TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    ai_draft_json TEXT,
    classification TEXT CHECK (
        classification IN ('Reused', 'Reused with modification', 'New') OR classification IS NULL
    ),
    library_item_id TEXT,
    library_version TEXT,
    match_score REAL,
    match_rationale TEXT,
    diff_from_library_json TEXT,
    library_candidate INTEGER CHECK (library_candidate IN (0, 1) OR library_candidate IS NULL),
    unresolved_decision INTEGER NOT NULL DEFAULT 0 CHECK (unresolved_decision IN (0, 1)),
    cross_ta_warning INTEGER NOT NULL DEFAULT 0 CHECK (cross_ta_warning IN (0, 1)),
    origin TEXT NOT NULL CHECK (origin IN ('deterministic', 'library', 'ai_generated', 'human_edited')),
    agent_run_id TEXT,
    error_code TEXT,
    build_status TEXT NOT NULL CHECK (
        build_status IN ('Not started', 'Generating', 'Draft', 'Failed', 'Superseded')
    ),
    review_status TEXT CHECK (
        review_status IN ('Pending', 'Needs review', 'Changes requested', 'Approved', 'Blocked')
        OR review_status IS NULL
    ),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    replaces_row_id INTEGER,
    row_version INTEGER NOT NULL DEFAULT 1 CHECK (row_version >= 1),
    build_run_id TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    CHECK (build_status != 'Failed' OR review_status IS NULL),
    CHECK (replaces_row_id IS NULL OR replaces_row_id != row_id),
    FOREIGN KEY (study_id, version_id) REFERENCES protocol_versions(study_id, version_id),
    FOREIGN KEY (replaces_row_id) REFERENCES artifact_rows(row_id)
);

CREATE TABLE IF NOT EXISTS edit_check_test_cases (
    case_id INTEGER PRIMARY KEY AUTOINCREMENT,
    check_row_id INTEGER NOT NULL,
    origin TEXT NOT NULL DEFAULT 'generated',
    description TEXT NOT NULL,
    fixture_json TEXT NOT NULL,
    expected_result TEXT NOT NULL,
    test_execution_status TEXT NOT NULL CHECK (
        test_execution_status IN ('unexecuted', 'passed', 'failed', 'manual_only')
    ),
    FOREIGN KEY (check_row_id) REFERENCES artifact_rows(row_id)
);

CREATE TABLE IF NOT EXISTS lineage_edges (
    edge_id INTEGER PRIMARY KEY AUTOINCREMENT,
    study_id TEXT NOT NULL,
    version_id TEXT NOT NULL,
    src_type TEXT NOT NULL,
    src_id TEXT NOT NULL,
    edge_type TEXT NOT NULL CHECK (
        edge_type IN ('derived_from', 'reused_from', 'validates', 'uses_report', 'enriched_from')
    ),
    dst_type TEXT NOT NULL,
    dst_id TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    build_run_id TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (study_id, version_id, src_type, src_id, edge_type, dst_type, dst_id),
    FOREIGN KEY (study_id, version_id) REFERENCES protocol_versions(study_id, version_id)
);

CREATE TABLE IF NOT EXISTS diff_links (
    diff_id INTEGER PRIMARY KEY AUTOINCREMENT,
    study_id TEXT NOT NULL,
    src_version_id TEXT NOT NULL,
    dst_version_id TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    src_id TEXT,
    dst_id TEXT,
    change_type TEXT NOT NULL CHECK (
        change_type IN ('Added', 'Removed', 'Modified', 'Unchanged', 'structural_pointer_update')
    ),
    uncertain_match INTEGER NOT NULL DEFAULT 0 CHECK (uncertain_match IN (0, 1)),
    evidence_json TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    FOREIGN KEY (study_id) REFERENCES studies(study_id),
    FOREIGN KEY (study_id, src_version_id) REFERENCES protocol_versions(study_id, version_id),
    FOREIGN KEY (study_id, dst_version_id) REFERENCES protocol_versions(study_id, version_id)
);

CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    study_id TEXT,
    version_id TEXT,
    job_type TEXT NOT NULL,
    idempotency_key TEXT UNIQUE,
    status TEXT NOT NULL CHECK (status IN ('Queued', 'Running', 'Generating', 'Done', 'Failed', 'Cancelled')),
    step TEXT,
    progress REAL NOT NULL DEFAULT 0.0 CHECK (progress >= 0.0 AND progress <= 1.0),
    error_text TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS agent_runs (
    run_id TEXT PRIMARY KEY,
    study_id TEXT,
    version_id TEXT,
    compare_version_id TEXT,
    compare_study_id TEXT,
    parent_run_id TEXT,
    role TEXT NOT NULL,
    mode TEXT NOT NULL,
    model TEXT,
    prompt_version TEXT,
    prompt_hash TEXT,
    config_hash TEXT,
    schema_version TEXT,
    input_hash TEXT,
    tool_calls_json TEXT,
    output_json TEXT,
    status TEXT NOT NULL,
    error_code TEXT,
    repair_attempts INTEGER NOT NULL DEFAULT 0 CHECK (repair_attempts >= 0),
    truncated INTEGER NOT NULL DEFAULT 0 CHECK (truncated IN (0, 1)),
    latency_ms INTEGER CHECK (latency_ms IS NULL OR latency_ms >= 0),
    tokens_in INTEGER CHECK (tokens_in IS NULL OR tokens_in >= 0),
    tokens_out INTEGER CHECK (tokens_out IS NULL OR tokens_out >= 0),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS audit_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    study_id TEXT,
    version_id TEXT,
    entity_type TEXT NOT NULL,
    entity_id TEXT,
    action TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    actor_persona TEXT,
    before_json TEXT,
    after_json TEXT,
    reason TEXT,
    agent_run_id TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_artifact_rows_lookup
    ON artifact_rows (study_id, version_id, artifact_type, is_active);

CREATE INDEX IF NOT EXISTS idx_edit_check_test_cases_check_row
    ON edit_check_test_cases (check_row_id);

CREATE INDEX IF NOT EXISTS idx_lineage_edges_src
    ON lineage_edges (study_id, version_id, is_active, src_type, src_id);

CREATE INDEX IF NOT EXISTS idx_lineage_edges_dst
    ON lineage_edges (study_id, version_id, is_active, dst_type, dst_id);

CREATE INDEX IF NOT EXISTS idx_diff_links_pair
    ON diff_links (study_id, src_version_id, dst_version_id, entity_type);

CREATE INDEX IF NOT EXISTS idx_jobs_study_status
    ON jobs (study_id, version_id, status);

CREATE INDEX IF NOT EXISTS idx_audit_events_study
    ON audit_events (study_id, version_id, created_at);

CREATE TRIGGER IF NOT EXISTS trg_audit_events_no_update
BEFORE UPDATE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit_events is append-only: UPDATE forbidden');
END;

CREATE TRIGGER IF NOT EXISTS trg_audit_events_no_delete
BEFORE DELETE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit_events is append-only: DELETE forbidden');
END;
"""


def connect(db_path: Path) -> sqlite3.Connection:
    """Open a SQLite connection with required per-connection pragmas."""
    conn = sqlite3.connect(str(db_path), timeout=5.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    # Ensures INSERT OR REPLACE still fires DELETE triggers on append-only audit_events.
    conn.execute("PRAGMA recursive_triggers=ON;")
    return conn


def init_db(db_path: Path) -> None:
    """Create parent directory, enable WAL once, and initialize schema & triggers."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with _WRITE_LOCK:
        conn = connect(db_path)
        try:
            mode = conn.execute("PRAGMA journal_mode=WAL;").fetchone()[0]
            if str(mode).lower() != "wal":
                logger.warning("SQLite journal_mode for %s is %r (expected 'wal')", db_path, mode)
            conn.executescript(SCHEMA_SQL)
            conn.commit()
        finally:
            conn.close()


def recover_orphaned_jobs(db_path: Path) -> dict[str, int]:
    """Mark jobs and artifact rows left mid-flight during a crash as Failed on startup."""
    with _WRITE_LOCK:
        conn = connect(db_path)
        try:
            conn.execute("BEGIN IMMEDIATE;")
            jobs_cur = conn.execute(
                """
                UPDATE jobs
                SET status = 'Failed',
                    error_text = 'Failed (server restarted)',
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE status IN ('Queued', 'Running', 'Generating')
                """
            )
            rows_cur = conn.execute(
                """
                UPDATE artifact_rows
                SET build_status = 'Failed',
                    review_status = NULL,
                    error_code = 'server_restarted',
                    row_version = row_version + 1,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE build_status = 'Generating'
                """
            )
            conn.commit()
            return {"jobs": jobs_cur.rowcount, "artifact_rows": rows_cur.rowcount}
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
