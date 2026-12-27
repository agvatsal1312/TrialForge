"""Tests for SQLite schema, WAL init, audit triggers, orphan recovery, health & actor dep."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.api.deps import Actor, Persona, get_current_actor  # noqa: E402
from app.config import get_config  # noqa: E402
from app.db.database import connect, init_db, recover_orphaned_jobs  # noqa: E402
from app.main import create_app  # noqa: E402


EXPECTED_TABLES = {
    "studies",
    "protocol_versions",
    "protocol_entities",
    "narrative_sections",
    "protocol_enrichments",
    "artifact_rows",
    "edit_check_test_cases",
    "lineage_edges",
    "diff_links",
    "jobs",
    "agent_runs",
    "audit_events",
}


def test_init_db_creates_wal_schema_and_indexes(tmp_path: Path) -> None:
    db_path = tmp_path / "trialforge.db"
    init_db(db_path)

    conn = connect(db_path)
    try:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        fk = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    finally:
        conn.close()

    assert mode.lower() == "wal"
    assert fk == 1
    assert EXPECTED_TABLES.issubset(tables)
    assert {"idx_lineage_edges_src", "idx_lineage_edges_dst"}.issubset(indexes)


def test_audit_events_is_immutable(tmp_path: Path) -> None:
    db_path = tmp_path / "trialforge.db"
    init_db(db_path)

    conn = connect(db_path)
    try:
        conn.execute(
            "INSERT INTO audit_events (entity_type, action, actor_id) VALUES (?, ?, ?)",
            ("artifact_row", "approve", "demo-user"),
        )
        conn.commit()

        with pytest.raises(sqlite3.IntegrityError, match="UPDATE forbidden"):
            conn.execute("UPDATE audit_events SET action = 'tampered'")
        with pytest.raises(sqlite3.IntegrityError, match="DELETE forbidden"):
            conn.execute("DELETE FROM audit_events")
    finally:
        conn.close()


def test_recover_orphaned_jobs_and_rows(tmp_path: Path) -> None:
    db_path = tmp_path / "trialforge.db"
    init_db(db_path)

    conn = connect(db_path)
    try:
        conn.execute("INSERT INTO studies (study_id) VALUES ('CARD-501')")
        conn.execute(
            "INSERT INTO protocol_versions (study_id, version_id, input_mode) VALUES ('CARD-501', 'V1.0', 'A')"
        )
        conn.execute(
            "INSERT INTO jobs (job_id, job_type, status) VALUES ('j1', 'build', 'Running'), ('j2', 'build', 'Done')"
        )
        conn.execute(
            """
            INSERT INTO artifact_rows
                (study_id, version_id, artifact_type, logical_key, payload_json, origin, build_status, review_status)
            VALUES ('CARD-501', 'V1.0', 'eCRF', 'DM', '{}', 'deterministic', 'Generating', 'Pending')
            """
        )
        conn.commit()
    finally:
        conn.close()

    recovered = recover_orphaned_jobs(db_path)
    assert recovered == 1

    conn = connect(db_path)
    try:
        j1 = conn.execute("SELECT status, error_text FROM jobs WHERE job_id='j1'").fetchone()
        j2 = conn.execute("SELECT status FROM jobs WHERE job_id='j2'").fetchone()
        row = conn.execute("SELECT build_status, review_status FROM artifact_rows").fetchone()
    finally:
        conn.close()

    assert j1["status"] == "Failed"
    assert "restarted" in j1["error_text"]
    assert j2["status"] == "Done"
    assert row["build_status"] == "Failed"
    assert row["review_status"] is None


def test_health_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "health.db"
    monkeypatch.setenv("TRIALFORGE_DB_PATH", str(db_path))
    monkeypatch.setenv("LLM_MODE", "off")
    get_config.cache_clear()
    try:
        app = create_app()
        with TestClient(app) as client:
            resp = client.get("/api/v1/health")
            assert resp.status_code == 200
            body = resp.json()
            assert body["status"] == "ok"
            assert body["db_ok"] is True
            assert body["llm_mode"] == "off"
            assert len(body["config_hash"]) == 64
    finally:
        get_config.cache_clear()


def test_get_current_actor_persona_validation() -> None:
    probe = FastAPI()

    @probe.get("/whoami")
    def whoami(actor: Actor = Depends(get_current_actor)) -> dict[str, str]:
        return {"actor_id": actor.actor_id, "persona": actor.persona.value}

    client = TestClient(probe)
    assert client.get("/whoami").json()["persona"] == Persona.CLINICAL_DATA_MANAGER.value
    assert (
        client.get("/whoami", headers={"X-TrialForge-Persona": "Vendor Manager"}).json()["persona"]
        == "Vendor Manager"
    )
    assert client.get("/whoami", headers={"X-TrialForge-Persona": "Hacker"}).status_code == 400
