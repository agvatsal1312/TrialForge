"""Tests for deterministic python-docx ICH M11 parser and upload security guards."""

from __future__ import annotations

import io
import stat
import zipfile
from pathlib import Path

import pytest
from docx import Document

from app.config import DEFAULT_CONFIG_PATH, load_config
from app.core.ingest.docx_parser import parse_docx_bytes, parse_docx_file, persist_docx_sections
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


def _make_synthetic_docx_bytes() -> bytes:
    doc = Document()
    title_tbl = doc.add_table(rows=2, cols=2)
    title_tbl.rows[0].cells[0].text = "item"
    title_tbl.rows[0].cells[1].text = "entry"
    title_tbl.rows[1].cells[0].text = "Original Protocol:"
    title_tbl.rows[1].cells[1].text = "No"

    amd_tbl = doc.add_table(rows=2, cols=4)
    for i, h in enumerate(["Change", "Description", "Rationale", "Sections affected"]):
        amd_tbl.rows[0].cells[i].text = h
    amd_tbl.rows[1].cells[0].text = "C1"
    amd_tbl.rows[1].cells[1].text = "Add V2A"
    amd_tbl.rows[1].cells[2].text = "Safety"
    amd_tbl.rows[1].cells[3].text = "1.3"

    doc.add_heading("1.3 Schedule of Activities", level=2)
    soa = doc.add_table(rows=2, cols=2)
    soa.rows[0].cells[0].text = "Activity"
    soa.rows[0].cells[1].text = "V2A W1"
    soa.rows[1].cells[0].text = "Potassium"
    soa.rows[1].cells[1].text = "X"
    doc.add_paragraph("Notes: (a) Screening note; (e) Fasting note.")

    doc.add_heading("9.2 Reporting", level=2)
    ae = doc.add_table(rows=2, cols=2)
    ae.rows[0].cells[0].text = "Event Type"
    ae.rows[0].cells[1].text = "Reportable Period Start"
    ae.rows[1].cells[0].text = "SAE"
    ae.rows[1].cells[1].text = "ICF"

    doc.add_heading("1.3 Schedule of Activities", level=2)
    doc.add_paragraph("Extra duplicate section text")

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_upload_metadata_guards(tmp_path: Path) -> None:
    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=tmp_path / "none.env")

    assert validate_upload_metadata("study.json", 1024, content_type="application/json", config=cfg) == ".json"
    assert validate_upload_metadata("study.docx", 2048, config=cfg) == ".docx"

    with pytest.raises(SecurityError):
        validate_upload_metadata("study.docx", 0, config=cfg)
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


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "utf-16-le", "utf-32"])
def test_docx_xml_blocks_dtd_across_encodings(tmp_path: Path, encoding: str) -> None:
    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=tmp_path / "none.env")
    xml = '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe "boom">]><d/>'.encode(encoding)
    with pytest.raises(SecurityError):
        validate_docx_bytes(_make_zip_bytes({"word/document.xml": xml}), config=cfg)


def test_docx_zip_hygiene_and_corruption_guards(tmp_path: Path) -> None:
    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=tmp_path / "none.env")

    bomb = _make_zip_bytes({"word/document.xml": b"A" * (2 * 1024 * 1024)})
    with pytest.raises(SecurityError, match="decompression ratio"):
        validate_docx_bytes(bomb, config=cfg)

    too_many = _make_zip_bytes({f"word/p{i}.xml": b"<x/>" for i in range(cfg.uploads.max_zip_entries + 1)})
    with pytest.raises(SecurityError, match="max entry count"):
        validate_docx_bytes(too_many, config=cfg)

    dup_buf = io.BytesIO()
    with zipfile.ZipFile(dup_buf, "w") as zf:
        zf.writestr("word/document.xml", b"<a/>")
        zf.writestr("word/document.xml", b"<b/>")
    with pytest.raises(SecurityError, match="duplicate"):
        validate_docx_bytes(dup_buf.getvalue(), config=cfg)

    sym_buf = io.BytesIO()
    with zipfile.ZipFile(sym_buf, "w") as zf:
        zi = zipfile.ZipInfo("word/link.xml")
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi, b"../outside")
    with pytest.raises(SecurityError, match="symlink"):
        validate_docx_bytes(sym_buf.getvalue(), config=cfg)

    # Set general-purpose bit 0 (encrypted) directly in local + central headers since writestr clears it.
    enc_raw = bytearray(_make_zip_bytes({"word/secret.xml": b"<x/>"}))
    lh = enc_raw.index(b"PK\x03\x04")
    ch = enc_raw.index(b"PK\x01\x02")
    enc_raw[lh + 6] |= 0x01
    enc_raw[ch + 8] |= 0x01
    with pytest.raises(SecurityError, match="encrypted"):
        validate_docx_bytes(bytes(enc_raw), config=cfg)

    not_docx = _make_zip_bytes({"hello.txt": b"not a docx"})
    with pytest.raises(SecurityError, match="Invalid DOCX package"):
        parse_docx_bytes(not_docx, filename="fake.docx", config=cfg)

    for dup_pair in (
        ("word/document.xml", "WORD/DOCUMENT.XML"),
        ("word/document.xml", "word/./document.xml"),
        ("word/document.xml", "word//document.xml"),
    ):
        var_buf = io.BytesIO()
        with zipfile.ZipFile(var_buf, "w") as zf:
            zf.writestr(dup_pair[0], b"<a/>")
            zf.writestr(dup_pair[1], b"<b/>")
        with pytest.raises(SecurityError, match="duplicate"):
            validate_docx_bytes(var_buf.getvalue(), config=cfg)

    trailing_buf = _make_zip_bytes({"word/document.xml ": b'<!DOCTYPE foo><a/>'})
    with pytest.raises(SecurityError, match="trailing whitespace"):
        validate_docx_bytes(trailing_buf, config=cfg)

    disguised = _make_zip_bytes({"word/evil.bin": b'<?xml version="1.0"?><!DOCTYPE foo><a/>'})
    with pytest.raises(SecurityError, match="DOCTYPE"):
        validate_docx_bytes(disguised, config=cfg)

    dir_bomb = io.BytesIO()
    with zipfile.ZipFile(dir_bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/bomb/", b"A" * 1024)
    with pytest.raises(SecurityError, match="non-empty directory"):
        validate_docx_bytes(dir_bomb.getvalue(), config=cfg)


def test_parse_synthetic_docx_tables_footnotes_and_security(tmp_path: Path) -> None:
    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=tmp_path / "none.env")
    parsed = parse_docx_bytes(_make_synthetic_docx_bytes(), filename="syn.docx", config=cfg)

    assert parsed.title_metadata == {"Original Protocol": "No"}
    assert len(parsed.amendment_details) == 1
    assert len(parsed.ae_reporting_table) == 1
    assert parsed.soa_footnotes["a"] == "Screening note"
    assert parsed.soa_footnotes["e"] == "Fasting note."
    assert "V2A W1" in parsed.docx_sections["1.3"]
    assert "Potassium | X" in parsed.docx_sections["1.3"]
    assert "Extra duplicate section text" in parsed.docx_sections["1.3"]
    assert "SAE | ICF" in parsed.docx_sections["9.2"]

    with pytest.raises(SecurityError):
        parse_docx_file(Path("/tmp/Organiser Only/protocol.docx"), base_dir=None, config=cfg)
    with pytest.raises(SecurityError):
        parse_docx_file(Path("../../outside/protocol.docx"), base_dir=None, config=cfg)

    db_path = tmp_path / "syn.db"
    init_db(db_path)
    conn = connect(db_path)
    try:
        conn.execute("INSERT INTO studies (study_id) VALUES ('SYN-1')")
        conn.execute("INSERT INTO protocol_versions (study_id, version_id, input_mode) VALUES ('SYN-1', '1.0', 'A')")
        conn.commit()
    finally:
        conn.close()

    count = persist_docx_sections(db_path, "SYN-1", "1.0", parsed)
    assert count == len(parsed.docx_sections)
    conn = connect(db_path)
    try:
        stored = conn.execute(
            "SELECT COUNT(*) FROM narrative_sections WHERE study_id='SYN-1' AND version_id='1.0' AND source='docx'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert stored == count


def test_parse_docx_file_relative_base_dir_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=tmp_path / "none.env")
    safe_dir = tmp_path / "safe"
    cwd_dir = tmp_path / "cwd"
    safe_dir.mkdir()
    cwd_dir.mkdir()
    (safe_dir / "doc.docx").write_bytes(_make_synthetic_docx_bytes())
    (cwd_dir / "doc.docx").write_bytes(b"corrupt cwd decoy")

    bad_ext = safe_dir / "notes.txt"
    bad_ext.write_text("hi", encoding="utf-8")
    with pytest.raises(SecurityError, match="extension"):
        parse_docx_file("notes.txt", base_dir=safe_dir, config=cfg)

    monkeypatch.chdir(cwd_dir)
    parsed = parse_docx_file("doc.docx", base_dir=safe_dir, config=cfg)
    assert "V2A W1" in parsed.docx_sections["1.3"]


def test_parse_all_seven_ps03_docx_when_present(tmp_path: Path) -> None:
    if not PROTO_DIR.is_dir():
        pytest.skip("data/ps03/protocols not present locally")

    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=tmp_path / "none.env")
    files = sorted(PROTO_DIR.glob("*.docx"))
    assert len(files) == 7

    for fp in files:
        parsed = parse_docx_file(fp, base_dir=PROTO_DIR, config=cfg)
        assert parsed.title_metadata, f"Missing title metadata in {fp.name}"
        assert len(parsed.ae_reporting_table) == 5, f"Expected 5 §9.2 event types in {fp.name}"
        assert "1.3" in parsed.docx_sections
        assert "9.2" in parsed.docx_sections
        assert "|" in parsed.docx_sections["9.2"]
        assert "|" in parsed.docx_sections["12.4"]

    card1 = parse_docx_file(PROTO_DIR / "CARD-501_Protocol_V1.0_ICH-M11.docx", base_dir=PROTO_DIR, config=cfg)
    card2 = parse_docx_file(
        PROTO_DIR / "CARD-501_Protocol_V2.0_Amendment1_ICH-M11.docx", base_dir=PROTO_DIR, config=cfg
    )
    assert card1.amendment_details == []
    assert len(card2.amendment_details) == 6
    assert "V2A W1" in card2.docx_sections["1.3"]
    assert "e" in card2.soa_footnotes
    assert card1.soa_footnotes.get("e") == card2.soa_footnotes.get("e")
