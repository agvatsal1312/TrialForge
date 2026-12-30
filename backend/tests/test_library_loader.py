"""Tests for Global Library Dataset-JSON v1.1.0 loader, normalizers, and SQLite views."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import DEFAULT_CONFIG_PATH, load_config
from app.core.normalize.library import (
    classify_codelist_or_unit,
    is_not_submitted,
    is_valid_suppxx_target,
    load_library,
    load_library_into_sqlite,
    parse_dta_specialization,
    strip_cl_prefix,
)
from app.db.database import connect, init_db

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
LIB_DIR = REPO_ROOT / "data" / "ps03" / "library"


def test_normalizer_helpers() -> None:
    assert strip_cl_prefix("CL.NY") == "NY"
    assert strip_cl_prefix("AGEU") == "AGEU"
    assert strip_cl_prefix(None) is None

    assert is_not_submitted("Not Submitted to SDTM") is True
    assert is_not_submitted("Collected on site") is False

    assert is_valid_suppxx_target("SUPPAE", "AEACN2", {"AE", "DM"}) is True
    assert is_valid_suppxx_target("SUPPAE", "TOO_LONG_QNAM", {"AE"}) is False
    assert is_valid_suppxx_target("SUPPZZ", "Q1", {"AE"}) is False

    assert classify_codelist_or_unit("CL.NY", {"NY"}, {"mg"}) == "codelist"
    assert classify_codelist_or_unit("mg", {"NY"}, {"mg"}) == "unit"
    assert classify_codelist_or_unit("???", {"NY"}, {"mg"}) == "unknown"
    assert classify_codelist_or_unit("", {"NY"}, {"mg"}) is None


def test_parse_dta_specialization_special_rows() -> None:
    vis = parse_dta_specialization("SV: VISITNUM, SVSTDTC")
    assert len(vis) == 1
    assert vis[0].domain == "SV"
    assert vis[0].columns == ["VISITNUM", "SVSTDTC"]

    susar = parse_dta_specialization('AE: AESER = "Y", AEREL = "RELATED"')
    assert len(susar) == 1
    assert susar[0].domain == "AE"
    assert susar[0].normalized_where == 'AESER EQ "Y" AND AEREL EQ "RELATED"'

    death = parse_dta_specialization('DS: DSDECOD = "DEATH"; AE: AEOUT = "FATAL"')
    assert len(death) == 2
    assert death[0].domain == "DS" and death[0].normalized_where == 'DSDECOD EQ "DEATH"'
    assert death[1].domain == "AE" and death[1].normalized_where == 'AEOUT EQ "FATAL"'


def test_load_real_library_and_sqlite_views(tmp_path: Path) -> None:
    if not LIB_DIR.is_dir():
        pytest.skip("data/ps03/library not present locally")

    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=tmp_path / "none.env")
    bundle = load_library(LIB_DIR, config=cfg)

    assert len(bundle.rows) == 7123
    assert bundle.counts_by_artifact["ecrf"] == 1700
    assert bundle.counts_by_artifact["edit_checks"] == 894
    assert bundle.counts_by_artifact["sdtm"] == 1498
    assert bundle.counts_by_artifact["dta"] == 1066
    assert len(bundle.ecrf_codelist_ids & bundle.sdtm_codelist_ids_stripped) == 155
    assert len(bundle.sdtm_only_codelists) == 10

    # Verify EditChecks LIBRARY_LEVEL normalized to library_level
    ec_rows = [r for r in bundle.rows if r.artifact == "edit_checks"]
    assert all(r.library_level for r in ec_rows)
    # Verify all SDTM rows marked shared (unrestricted across TAs)
    assert all(r.is_shared for r in bundle.rows if r.artifact == "sdtm")

    # Verify CODELIST_UNIT split matches 42 verified units with zero unknowns
    units = set(cfg.normalization.unit_allow_list)
    unknowns = [
        r.payload["CODELIST_UNIT"]
        for r in bundle.rows
        if r.artifact == "ecrf" and r.source_sheet == "Fields"
        if classify_codelist_or_unit(r.payload.get("CODELIST_UNIT"), bundle.ecrf_codelist_ids, units) == "unknown"
    ]
    assert unknowns == []

    db_path = tmp_path / "library.db"
    init_db(db_path)
    inserted = load_library_into_sqlite(db_path, bundle)
    assert inserted == 7123

    conn = connect(db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM v_library_ecrf_forms").fetchone()[0] == 113
        assert conn.execute("SELECT COUNT(*) FROM v_library_ecrf_fields").fetchone()[0] == 896
        assert conn.execute("SELECT COUNT(*) FROM v_library_sdtm_datasets").fetchone()[0] == 35
        assert conn.execute("SELECT COUNT(*) FROM v_library_sdtm_variables").fetchone()[0] == 705
        assert conn.execute("SELECT COUNT(*) FROM v_library_sdtm_codelists").fetchone()[0] == 758
    finally:
        conn.close()
