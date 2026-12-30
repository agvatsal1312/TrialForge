"""Tests for SQLite schema, WAL init, audit triggers, orphan recovery, health, SPA & actor dep."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

import app.main as main_mod  # noqa: E402
from app.api.deps import Actor, Persona, get_current_actor  # noqa: E402
from app.config import get_config  # noqa: E402
from app.db.database import connect, init_db, recover_orphaned_jobs  # noqa: E402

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

EXPECTED_INDEXES = {
    "idx_artifact_rows_lookup",
    "idx_edit_check_test_cases_check_row",
    "idx_lineage_edges_src",
    "idx_lineage_edges_dst",
    "idx_diff_links_pair",
    "idx_jobs_study_status",
    "idx_audit_events_study",
}


def test_init_db_creates_wal_schema_and_indexes(tmp_path: Path) -> None:
    db_path = tmp_path / "trialforge.db"
    init_db(db_path)

    conn = connect(db_path)
    try:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        fk = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        recursive = conn.execute("PRAGMA recursive_triggers;").fetchone()[0]
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    finally:
        conn.close()

    assert mode.lower() == "wal"
    assert fk == 1
    assert recursive == 1
    assert EXPECTED_TABLES.issubset(tables)
    assert EXPECTED_INDEXES.issubset(indexes)


def test_audit_events_is_immutable_including_insert_or_replace(tmp_path: Path) -> None:
    db_path = tmp_path / "trialforge.db"
    init_db(db_path)

    conn = connect(db_path)
    try:
        conn.execute(
            "INSERT INTO audit_events (event_id, entity_type, action, actor_id) VALUES (?, ?, ?, ?)",
            (1, "artifact_row", "approve", "demo-user"),
        )
        conn.commit()

        with pytest.raises(sqlite3.IntegrityError, match="UPDATE forbidden"):
            conn.execute("UPDATE audit_events SET action = 'tampered'")
        with pytest.raises(sqlite3.IntegrityError, match="DELETE forbidden"):
            conn.execute("DELETE FROM audit_events")
        with pytest.raises(sqlite3.IntegrityError, match="DELETE forbidden"):
            conn.execute(
                "INSERT OR REPLACE INTO audit_events (event_id, entity_type, action, actor_id) VALUES (?, ?, ?, ?)",
                (1, "artifact_row", "TAMPERED", "mallory"),
            )
    finally:
        conn.close()


def test_schema_check_and_fk_constraints(tmp_path: Path) -> None:
    db_path = tmp_path / "trialforge.db"
    init_db(db_path)

    conn = connect(db_path)
    try:
        conn.execute("INSERT INTO studies (study_id, anchor_day) VALUES ('CARD-501', 1)")
        conn.execute(
            "INSERT INTO protocol_versions (study_id, version_id, input_mode) VALUES ('CARD-501', 'V1.0', 'A')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO studies (study_id, anchor_day) VALUES ('BAD', 99)")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO artifact_rows
                    (study_id, version_id, artifact_type, logical_key, payload_json,
                     origin, build_status, review_status)
                VALUES ('CARD-501', 'V1.0', 'eCRF', 'DM', '{}', 'deterministic', 'Failed', 'Approved')
                """
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO lineage_edges
                    (study_id, version_id, src_type, src_id, edge_type, dst_type, dst_id)
                VALUES ('CARD-501', 'V1.0', 'field', 'F1', 'bogus_edge', 'activity', 'A1')
                """
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO diff_links
                    (study_id, src_version_id, dst_version_id, entity_type, change_type)
                VALUES ('CARD-501', 'NO_V1', 'NO_V2', 'encounter', 'Added')
                """
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO jobs (job_id, job_type, status, progress) VALUES ('jbad', 'build', 'Running', 2.0)"
            )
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
            "INSERT INTO jobs (job_id, job_type, status) VALUES ('j1', 'build', 'Running'), "
            "('j2', 'build', 'Queued'), ('j3', 'build', 'Done')"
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
    assert recovered == {"jobs": 2, "artifact_rows": 1}
    assert recover_orphaned_jobs(db_path) == {"jobs": 0, "artifact_rows": 0}

    conn = connect(db_path)
    try:
        j1 = conn.execute("SELECT status, error_text FROM jobs WHERE job_id='j1'").fetchone()
        j2 = conn.execute("SELECT status FROM jobs WHERE job_id='j2'").fetchone()
        j3 = conn.execute("SELECT status FROM jobs WHERE job_id='j3'").fetchone()
        row = conn.execute("SELECT build_status, review_status, row_version FROM artifact_rows").fetchone()
    finally:
        conn.close()

    assert j1["status"] == "Failed"
    assert "restarted" in j1["error_text"]
    assert j2["status"] == "Failed"
    assert j3["status"] == "Done"
    assert row["build_status"] == "Failed"
    assert row["review_status"] is None
    assert row["row_version"] == 2


def test_health_endpoint_ok_and_503_without_creating_empty_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_data = tmp_path / "empty_data"
    empty_data.mkdir()
    missing_db = tmp_path / "missing.db"
    monkeypatch.setenv("TRIALFORGE_DB_PATH", str(missing_db))
    monkeypatch.setenv("TRIALFORGE_DATA_DIR", str(empty_data))
    monkeypatch.setenv("LLM_MODE", "off")
    get_config.cache_clear()
    try:
        app = main_mod.create_app()
        client = TestClient(app)
        resp = client.get("/api/v1/health")
        assert resp.status_code == 503
        assert not missing_db.exists()
        assert resp.json()["db_ok"] is False
        assert resp.json()["dataset_present"] is False

        (empty_data / "manifest.json").write_text("{}", encoding="utf-8")
        with TestClient(app) as live_client:
            ok_resp = live_client.get("/api/v1/health")
            assert ok_resp.status_code == 200
            body = ok_resp.json()
            assert body["status"] == "ok"
            assert body["db_ok"] is True
            assert body["llm_mode"] == "off"
            assert body["dataset_present"] is True
            assert len(body["config_hash"]) == 64

            real_open = Path.open

            def _deny_manifest(self: Path, *args: object, **kwargs: object):
                if self == empty_data / "manifest.json":
                    raise PermissionError("simulated 0600 root-owned manifest")
                return real_open(self, *args, **kwargs)  # type: ignore[arg-type]

            monkeypatch.setattr(Path, "open", _deny_manifest)
            unreadable_resp = live_client.get("/api/v1/health")
            assert unreadable_resp.status_code == 200
            assert unreadable_resp.json()["dataset_present"] is False

            real_is_file = Path.is_file

            def _deny_manifest_stat(self: Path) -> bool:
                if self == empty_data / "manifest.json":
                    raise PermissionError("simulated 0000 parent dir")
                return real_is_file(self)

            monkeypatch.setattr(Path, "is_file", _deny_manifest_stat)
            stat_err_resp = live_client.get("/api/v1/health")
            assert stat_err_resp.status_code == 200
            assert stat_err_resp.json()["dataset_present"] is False

            def _deny_db_stat(self: Path) -> bool:
                if self == missing_db:
                    raise PermissionError("simulated 0000 db parent dir")
                return real_is_file(self)

            monkeypatch.setattr(Path, "is_file", _deny_db_stat)
            db_err_resp = live_client.get("/api/v1/health")
            assert db_err_resp.status_code == 503
            assert db_err_resp.json()["db_ok"] is False
    finally:
        get_config.cache_clear()


def test_spa_fallback_routing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html><body>TrialForge</body></html>", encoding="utf-8")
    monkeypatch.setattr(main_mod, "FRONTEND_DIST", dist)
    monkeypatch.setenv("TRIALFORGE_DB_PATH", str(tmp_path / "spa.db"))
    get_config.cache_clear()
    try:
        app = main_mod.create_app()
        with TestClient(app) as client:
            assert client.get("/studies/CARD-501").status_code == 200
            assert "TrialForge" in client.get("/studies/CARD-501").text
            assert client.get("/api").status_code == 404
            assert client.get("/api/v1/typo").status_code == 404
            assert client.get("/assets/missing.js").status_code == 404
    finally:
        get_config.cache_clear()


def test_get_current_actor_persona_validation() -> None:
    probe = FastAPI()

    @probe.get("/whoami")
    def whoami(actor: Actor = Depends(get_current_actor)) -> dict[str, str]:
        return {"actor_id": actor.actor_id, "persona": str(actor.persona)}

    client = TestClient(probe)
    assert client.get("/whoami").json()["persona"] == Persona.CLINICAL_DATA_MANAGER.value
    assert str(Persona.TRIAL_LEAD) == "Trial Lead"
    assert (
        client.get("/whoami", headers={"X-TrialForge-Persona": "Vendor Manager"}).json()["persona"]
        == "Vendor Manager"
    )
    assert client.get("/whoami", headers={"X-TrialForge-Persona": "Hacker"}).status_code == 400
