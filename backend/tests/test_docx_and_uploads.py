"""Tests for deterministic python-docx ICH M11 parser and upload security guards."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from app.config import DEFAULT_CONFIG_PATH, load_config
from app.core.ingest.docx_parser import parse_docx_file, persist_docx_sections
from app.core.ingest.upload_guards import validate_docx_bytes, validate_upload_metadata
from app.core.security import SecurityError
from app.db.database import connect, init_db

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
PROTO_DIR = REPO_ROOT / "data" / "ps03" / "protocols"


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_upload_metadata_guards(tmp_path: Path) -> None:
    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=tmp_path / "none.env")

    assert validate_upload_metadata("study.json", 1024, content_type="application/json", config=cfg) == ".json"
    assert validate_upload_metadata("study.docx", 2048, config=cfg) == ".docx"

    with pytest.raises(SecurityError):
        validate_upload_metadata("evil.exe", 100, config=cfg)
    with pytest.raises(SecurityError):
        validate_upload_metadata("study.json", 100, content_type="text/html", config=cfg)
    with pytest.raises(SecurityError):
        validate_upload_metadata("study.json", 16 * 1024 * 1024, config=cfg)
    with pytest.raises(SecurityError):
        validate_upload_metadata("study.docx", 21 * 1024 * 1024, config=cfg)
    with pytest.raises(SecurityError):
        validate_upload_metadata("Organiser_Only.docx", 100, config=cfg)
    with pytest.raises(SecurityError):
        validate_upload_metadata("../escape.json", 100, config=cfg)


def test_docx_xml_and_zip_guards(tmp_path: Path) -> None:
    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=tmp_path / "none.env")

    xxe = _make_zip_bytes(
        {"word/document.xml": b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><d/>'}
    )
    with pytest.raises(SecurityError, match="DOCTYPE/ENTITY"):
        validate_docx_bytes(xxe, config=cfg)

    bomb = _make_zip_bytes({"word/document.xml": b"A" * (512 * 1024)})
    with pytest.raises(SecurityError, match="decompression ratio"):
        validate_docx_bytes(bomb, config=cfg)

    too_many = _make_zip_bytes({f"word/p{i}.xml": b"<x/>" for i in range(cfg.uploads.max_zip_entries + 1)})
    with pytest.raises(SecurityError, match="max entry count"):
        validate_docx_bytes(too_many, config=cfg)


def test_parse_all_seven_ps03_docx_when_present(tmp_path: Path) -> None:
    if not PROTO_DIR.is_dir():
        pytest.skip("data/ps03/protocols not present locally")

    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=tmp_path / "none.env")
    files = sorted(PROTO_DIR.glob("*.docx"))
    assert len(files) == 7

    for fp in files:
        parsed = parse_docx_file(fp, base_dir=PROTO_DIR, config=cfg)
        assert parsed.title_metadata, f"Missing title metadata in {fp.name}"
        assert parsed.ae_reporting_table, f"Missing §9.2 AE reporting table in {fp.name}"
        assert "1.3" in parsed.docx_sections
        assert "9.2.4" in parsed.docx_sections or "9.2" in parsed.docx_sections

    card1 = parse_docx_file(PROTO_DIR / "CARD-501_Protocol_V1.0_ICH-M11.docx", base_dir=PROTO_DIR, config=cfg)
    card2 = parse_docx_file(
        PROTO_DIR / "CARD-501_Protocol_V2.0_Amendment1_ICH-M11.docx", base_dir=PROTO_DIR, config=cfg
    )
    assert card1.amendment_details == []
    assert len(card2.amendment_details) == 6
    assert "e" in card2.soa_footnotes
    assert card1.soa_footnotes.get("e") == card2.soa_footnotes.get("e")

    # Persist docx sections into SQLite
    db_path = tmp_path / "docx.db"
    init_db(db_path)
    conn = connect(db_path)
    try:
        conn.execute("INSERT INTO studies (study_id) VALUES ('CARD-501')")
        conn.execute("INSERT INTO protocol_versions (study_id, version_id, input_mode) VALUES ('CARD-501', '2.0', 'A')")
        conn.commit()
    finally:
        conn.close()

    count = persist_docx_sections(db_path, "CARD-501", "2.0", card2)
    assert count == len(card2.docx_sections)
    conn = connect(db_path)
    try:
        stored = conn.execute(
            "SELECT COUNT(*) FROM narrative_sections WHERE study_id='CARD-501' AND version_id='2.0' AND source='docx'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert stored == count
