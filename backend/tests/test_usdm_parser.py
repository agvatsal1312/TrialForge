"""Tests for USDM v4 JSON parser, VisitSchedule, normalization helpers, and DB persistence."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import DEFAULT_CONFIG_PATH, load_config
from app.core.ingest.usdm import (
    _parse_iso_days,
    classify_data_source,
    parse_usdm_dict,
    parse_usdm_file,
    persist_parsed_protocol,
)
from app.core.normalize.text import is_placeholder_code, normalize_text, strip_html, strip_wrapper_ids
from app.core.security import SecurityError
from app.db.database import connect, init_db

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
PROTO_DIR = REPO_ROOT / "data" / "ps03" / "protocols"


def test_normalization_helpers() -> None:
    assert normalize_text("eGFR  m²  K⁺ – range\u200b") == "eGFR m2 K+ - range"
    assert normalize_text(None) == ""
    assert strip_html("<p>Hello <b>world</b> &amp; Day&nbsp;1</p>") == "Hello world & Day 1"
    assert strip_html("<p>eGFR &lt; 25 and CRP &gt; 10 mg/L</p>") == "eGFR < 25 and CRP > 10 mg/L"
    assert strip_html("<p>&amp;lt;script&amp;gt;</p>") == "&lt;script&gt;"

    assert is_placeholder_code({"code": "C17649", "decode": "X"}, {"C17649"}) is True
    assert is_placeholder_code({"standardCode": {"code": "C17649"}}, {"C17649"}) is True
    assert is_placeholder_code({"code": {"code": "C17649"}}, {"C17649"}) is True
    assert is_placeholder_code({"code": "C25716"}, {"C17649"}) is False

    stripped = strip_wrapper_ids(
        {
            "id": "ENC-01",
            "type": {"id": "Code_32", "decode": "Visit"},
            "ext": [{"id": "ExtensionAttribute_1"}],
            "qty": {"id": "Quantity_3"},
            "geo": {"id": "GeographicScope_1"},
            "rng": {"id": "Range_2"},
            "keep": {"id": "Range_HQ"},
            "addr": {"id": "Address_1"},
        }
    )
    assert stripped == {
        "id": "ENC-01",
        "type": {"decode": "Visit"},
        "ext": [{}],
        "qty": {},
        "geo": {},
        "rng": {},
        "keep": {"id": "Range_HQ"},
        "addr": {},
    }


def test_classify_data_source() -> None:
    assert classify_data_source("EDC") == "edc"
    assert classify_data_source("Central laboratory (external)") == "external"
    assert classify_data_source("IRT (external)") == "external"
    assert classify_data_source("Serum: central laboratory; Urine: EDC (local)") == "hybrid"
    assert classify_data_source("EDC; Clinical events committee (external)") == "hybrid"
    assert classify_data_source(None) == "edc"


def test_parse_iso_days_edge_cases() -> None:
    warnings: list[str] = []
    assert _parse_iso_days("P14D", warnings) == 14
    assert _parse_iso_days("P2W", warnings) == 14
    assert _parse_iso_days("P", warnings, "ENC-X") is None
    assert _parse_iso_days("PT2H", warnings, "ENC-Y") is None
    assert _parse_iso_days("-P3D", warnings, "ENC-Z") is None
    assert len(warnings) == 3


def test_parse_usdm_file_security_and_decode_guards(tmp_path: Path) -> None:
    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=tmp_path / "none.env")

    with pytest.raises(SecurityError):
        parse_usdm_file(Path(r"C:\Windows\System32\drivers\etc\hosts"), base_dir=None, config=cfg)
    with pytest.raises(SecurityError):
        parse_usdm_file(Path("../outside.json"), base_dir=None, config=cfg)
    with pytest.raises(SecurityError):
        parse_usdm_file(Path("Organiser Only/study.json"), base_dir=None, config=cfg)

    bad_ext = tmp_path / "proto.txt"
    bad_ext.write_text("{}", encoding="utf-8")
    with pytest.raises(SecurityError):
        parse_usdm_file(str(bad_ext), base_dir=tmp_path, config=cfg)

    bad_utf8 = tmp_path / "bad_utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(ValueError, match="Invalid USDM JSON"):
        parse_usdm_file(bad_utf8, base_dir=tmp_path, config=cfg)

    big = tmp_path / "big.json"
    big.write_bytes(b"{}" + b" " * (16 * 1024 * 1024))
    with pytest.raises(SecurityError, match="MB limit"):
        parse_usdm_file(big, base_dir=tmp_path, config=cfg)

    not_dict = tmp_path / "list.json"
    not_dict.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="must be an object"):
        parse_usdm_file(not_dict, base_dir=tmp_path, config=cfg)

    bad_json = tmp_path / "broken.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid USDM JSON"):
        parse_usdm_file(bad_json, base_dir=tmp_path, config=cfg)


def test_parse_usdm_file_relative_base_dir_and_cwd_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=tmp_path / "none.env")
    safe_dir = tmp_path / "safe"
    cwd_dir = tmp_path / "cwd"
    safe_dir.mkdir()
    cwd_dir.mkdir()

    minimal = {
        "study": {
            "name": "SAFE-BASE",
            "versions": [
                {
                    "versionIdentifier": "1.0",
                    "studyIdentifiers": [{"text": "SAFE-BASE"}],
                    "studyDesigns": [{"encounters": [], "scheduleTimelines": [], "activities": []}],
                }
            ],
        }
    }
    wrong = {
        "study": {
            "name": "WRONG-CWD",
            "versions": [
                {
                    "versionIdentifier": "1.0",
                    "studyIdentifiers": [{"text": "WRONG-CWD"}],
                    "studyDesigns": [{"encounters": [], "scheduleTimelines": [], "activities": []}],
                }
            ],
        }
    }
    (safe_dir / "study.json").write_text(json.dumps(minimal), encoding="utf-8")
    (cwd_dir / "study.json").write_text(json.dumps(wrong), encoding="utf-8")

    monkeypatch.chdir(cwd_dir)
    parsed = parse_usdm_file("study.json", base_dir=safe_dir, config=cfg)
    assert parsed.study_id == "SAFE-BASE"

    # Relative symlink pointing outside CWD or to a forbidden file is blocked when platform supports symlinks.
    link = cwd_dir / "link.json"
    secret = tmp_path / "Organiser Only" / "secret.json"
    secret.parent.mkdir()
    secret.write_text("{}", encoding="utf-8")
    try:
        link.symlink_to(secret)
    except OSError:
        pytest.skip("Platform does not permit symlink creation")
    with pytest.raises(SecurityError):
        parse_usdm_file("link.json", base_dir=None, config=cfg)


def test_parse_synthetic_regressions_and_persist(tmp_path: Path) -> None:
    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=tmp_path / "none.env")
    doc = {
        "study": {
            "name": "SYN-1",
            "versions": [
                {
                    "versionIdentifier": "1.0",
                    "studyIdentifiers": [{"text": "SYN-1"}],
                    "titles": [{"name": "missing text key"}],
                    "biomedicalConcepts": [],
                    "eligibilityCriterionItems": [{"id": "ECI-1", "text": "Age >= 18"}],
                    "conditions": [],
                    "amendments": [
                        {
                            "id": "AMD-01",
                            "primaryReason": {"code": {"code": "C17649", "decode": "Other"}},
                        }
                    ],
                    "narrativeContentItems": [
                        {"id": "NCI-1.1", "name": "Section 1.1", "text": "<p>eGFR &lt; 25</p>"},
                        {"id": "NCI-APP-1.1", "name": "Appendix 1.1", "text": "<p>Second</p>"},
                    ],
                    "studyDesigns": [
                        {
                            "therapeuticAreas": [{"decode": "Cardiovascular"}],
                            "blindingSchema": {"standardCode": {"decode": "Open Label Study"}},
                            "encounters": [
                                {"id": "ENC-01", "label": "Day 2 anchor", "scheduledAtId": "TIM-1"},
                                {
                                    "id": "ENC-02",
                                    "label": "Visits 14.x Follow-up",
                                    "description": "Day 29 ± 3 days (and Day 85, Day 141 ± 3 days)",
                                },
                                {
                                    "id": "ENC-03",
                                    "label": "Day 1 PK",
                                    "description": "Day 1 (PK ± 30 min)",
                                },
                                {"id": "ENC-04", "label": "Early Termination (ET)"},
                            ],
                            "scheduleTimelines": [
                                {
                                    "timings": [
                                        {
                                            "id": "TIM-1",
                                            "type": {"decode": "Fixed Reference"},
                                            "valueLabel": "Day 2",
                                        }
                                    ],
                                    "instances": [
                                        {"id": "SAI-2A", "encounterId": "ENC-02", "activityIds": ["ACT-1"]},
                                        {"id": "SAI-2B", "encounterId": "ENC-02", "activityIds": ["ACT-2"]},
                                    ],
                                },
                                {"timings": [], "instances": []},
                            ],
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
    parsed = parse_usdm_dict(doc, config=cfg, input_mode="A")
    assert parsed.title is None
    assert parsed.visit_schedule.anchor_day is None
    assert any("scheduleTimelines" in w for w in parsed.warnings)
    assert any("Section ID collision" in w for w in parsed.warnings)
    assert any("anchor_day=2" in w for w in parsed.warnings)
    assert parsed.narrative_sections[0].text_plain == "eGFR < 25"

    by_enc = {v.encounter_id: v for v in parsed.visit_schedule.visits}
    assert by_enc["ENC-02"].folder_oid == "V14"
    assert by_enc["ENC-02"].visit_type == "Repeating"
    assert by_enc["ENC-02"].activity_window_override is None
    assert by_enc["ENC-02"].activity_ids == ["ACT-1", "ACT-2"]
    assert by_enc["ENC-03"].activity_window_override == "PK ± 30 min"
    assert by_enc["ENC-04"].visit_type == "Unscheduled"

    amd_entity = next(e for e in parsed.entities if e[0] == "amendment")
    assert amd_entity[4] is True

    db_path = tmp_path / "usdm.db"
    init_db(db_path)
    persist_parsed_protocol(db_path, parsed)
    # Re-ingest same version as Mode B must NOT downgrade Mode A.
    parsed_b = parsed.model_copy(update={"input_mode": "B"})
    persist_parsed_protocol(db_path, parsed_b)

    conn = connect(db_path)
    try:
        assert conn.execute("SELECT input_mode FROM protocol_versions").fetchone()[0] == "A"
        assert conn.execute("SELECT COUNT(*) FROM narrative_sections WHERE source='usdm'").fetchone()[0] == 2
        etypes = {
            r[0]
            for r in conn.execute("SELECT DISTINCT entity_type FROM protocol_entities").fetchall()
        }
        assert {"eligibility_criterion_item", "timing", "scheduled_instance", "visit_schedule"}.issubset(etypes)
        vs_row = conn.execute(
            "SELECT data_json FROM protocol_entities WHERE entity_type='visit_schedule'"
        ).fetchone()[0]
        assert json.loads(vs_row)["visit_schedule"]["visits"]
    finally:
        conn.close()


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
    nci_51 = next(s for s in card2.narrative_sections if s.section_id == "5.1")
    assert "eGFR < 25" in nci_51.text_plain
    amd = next(e for e in card2.entities if e[0] == "amendment")
    assert amd[4] is True

    pros = by_key[("PROS-302", "1.0")]
    enc04 = next(v for v in pros.visit_schedule.visits if v.encounter_id == "ENC-04")
    assert enc04.visit_type == "Repeating"
    assert enc04.activity_window_override is None
    ltfu = next(v for v in pros.visit_schedule.visits if v.encounter_id == "ENC-11")
    assert ltfu.target_day is None
    assert ltfu.visit_type == "Repeating"
    assert any(v.activity_window_override for v in pros.visit_schedule.visits)
    assert any(v.arm_qualifier for v in pros.visit_schedule.visits)

    sma = by_key[("SMA-201", "1.0")]
    assert any(v.age_note for v in sma.visit_schedule.visits)
    assert any(v.encounter_id == "ENC-02" and v.target_day == -1 for v in sma.visit_schedule.visits)
    nci_924 = next(s for s in sma.narrative_sections if s.section_id == "9.2.4")
    assert "75" in nci_924.text_plain
