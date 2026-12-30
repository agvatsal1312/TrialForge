"""Tests for USDM v4 JSON parser, VisitSchedule, normalization helpers, and DB persistence."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import DEFAULT_CONFIG_PATH, load_config
from app.core.ingest.usdm import (
    classify_data_source,
    parse_usdm_dict,
    parse_usdm_file,
    persist_parsed_protocol,
)
from app.core.normalize.text import is_placeholder_code, normalize_text, strip_html, strip_wrapper_ids
from app.db.database import connect, init_db

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
PROTO_DIR = REPO_ROOT / "data" / "ps03" / "protocols"


def test_normalization_helpers() -> None:
    assert normalize_text("eGFR  m²  K⁺ – range") == "eGFR m2 K+ - range"
    assert strip_html("<p>Hello <b>world</b> &amp; Day&nbsp;1</p>") == "Hello world & Day 1"
    assert is_placeholder_code({"code": "C17649", "decode": "X"}, {"C17649"}) is True
    assert is_placeholder_code({"standardCode": {"code": "C17649"}}, {"C17649"}) is True
    assert is_placeholder_code({"code": "C25716"}, {"C17649"}) is False

    stripped = strip_wrapper_ids(
        {"id": "ENC-01", "type": {"id": "Code_32", "decode": "Visit"}, "ext": [{"id": "ExtensionAttribute_1"}]}
    )
    assert stripped == {"id": "ENC-01", "type": {"decode": "Visit"}, "ext": [{}]}


def test_classify_data_source() -> None:
    assert classify_data_source("EDC") == "edc"
    assert classify_data_source("Central laboratory (external)") == "external"
    assert classify_data_source("IRT (external)") == "external"
    assert classify_data_source("Serum: central laboratory; Urine: EDC (local)") == "hybrid"
    assert classify_data_source("EDC; Clinical events committee (external)") == "hybrid"
    assert classify_data_source(None) == "edc"


def test_parse_all_seven_ps03_protocols_when_present(tmp_path: Path) -> None:
    if not PROTO_DIR.is_dir():
        pytest.skip("data/ps03/protocols not present locally")

    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=tmp_path / "none.env")
    files = sorted(PROTO_DIR.glob("*USDM*.json"))
    assert len(files) == 7

    by_key = {}
    for fp in files:
        parsed = parse_usdm_file(fp, base_dir=PROTO_DIR, config=cfg)
        assert len(parsed.narrative_sections) == 112
        oids = [v.folder_oid for v in parsed.visit_schedule.visits]
        assert len(oids) == len(set(oids)), f"Duplicate FolderOIDs in {fp.name}: {oids}"
        by_key[(parsed.study_id, parsed.version_id)] = parsed

    mal = by_key[("MAL-203", "1.0")]
    assert mal.visit_schedule.anchor_day == 0
    assert mal.blinding_schema == "Open Label Study"
    assert any(v.sub_day_window for v in mal.visit_schedule.visits)

    card2 = by_key[("CARD-501", "2.0")]
    assert card2.visit_schedule.anchor_day == 1
    assert card2.blinding_schema == "Double Blind Study"
    assert any(v.encounter_id == "ENC-02A" and v.target_day == 8 for v in card2.visit_schedule.visits)

    pros = by_key[("PROS-302", "1.0")]
    ltfu = next(v for v in pros.visit_schedule.visits if v.encounter_id == "ENC-11")
    assert ltfu.target_day is None
    assert ltfu.visit_type == "Repeating"
    assert any(v.activity_window_override for v in pros.visit_schedule.visits)
    assert any(v.arm_qualifier for v in pros.visit_schedule.visits)

    sma = by_key[("SMA-201", "1.0")]
    assert any(v.age_note for v in sma.visit_schedule.visits)
    assert any(v.encounter_id == "ENC-02" and v.target_day == -1 for v in sma.visit_schedule.visits)


def test_parse_synthetic_multiple_timelines_and_persist(tmp_path: Path) -> None:
    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=tmp_path / "none.env")
    doc = {
        "study": {
            "name": "SYN-1",
            "versions": [
                {
                    "versionIdentifier": "1.0",
                    "studyIdentifiers": [{"text": "SYN-1"}],
                    "titles": [{"text": "Synthetic Trial"}],
                    "biomedicalConcepts": [],
                    "conditions": [],
                    "amendments": [],
                    "narrativeContentItems": [{"id": "NCI-1.1", "name": "Section 1.1", "text": "<p>Intro</p>"}],
                    "studyDesigns": [
                        {
                            "therapeuticAreas": [{"decode": "Cardiovascular"}],
                            "blindingSchema": {"standardCode": {"decode": "Open Label Study"}},
                            "encounters": [{"id": "ENC-01", "label": "Day 1", "extensionAttributes": []}],
                            "scheduleTimelines": [{"timings": [], "instances": []}, {"timings": [], "instances": []}],
                            "activities": [{"id": "ACT-01", "label": "Vitals", "extensionAttributes": []}],
                            "eligibilityCriteria": [],
                            "objectives": [],
                            "arms": [],
                            "epochs": [],
                        }
                    ],
                }
            ],
        }
    }
    parsed = parse_usdm_dict(doc, config=cfg, input_mode="B")
    assert any("scheduleTimelines" in w for w in parsed.warnings)
    assert parsed.visit_schedule.visits[0].target_day is None

    db_path = tmp_path / "usdm.db"
    init_db(db_path)
    persist_parsed_protocol(db_path, parsed)
    conn = connect(db_path)
    try:
        assert conn.execute("SELECT study_id FROM studies").fetchone()[0] == "SYN-1"
        assert conn.execute("SELECT COUNT(*) FROM narrative_sections WHERE source='usdm'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM protocol_entities").fetchone()[0] == 2
    finally:
        conn.close()
