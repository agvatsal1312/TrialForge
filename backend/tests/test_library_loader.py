"""Tests for Global Library Dataset-JSON v1.1.0 loader, normalizers, and SQLite views."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import DEFAULT_CONFIG_PATH, load_config
from app.core.normalize.library import (
    LibraryBundle,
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


def _write_dataset(path: Path, columns: list[str], rows: list[list[object]], records: int | None = None) -> None:
    payload = {
        "records": len(rows) if records is None else records,
        "columns": [{"name": c} for c in columns],
        "rows": rows,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_normalizer_helpers() -> None:
    assert strip_cl_prefix("CL.NY") == "NY"
    assert strip_cl_prefix("cl.SEX") == "SEX"
    assert strip_cl_prefix("   ") is None
    assert strip_cl_prefix("CL.") is None
    assert strip_cl_prefix("AGEU") == "AGEU"
    assert strip_cl_prefix(None) is None

    assert is_not_submitted("Not Submitted to SDTM") is True
    assert is_not_submitted("Not  submitted") is True
    assert is_not_submitted("Collected on site") is False

    assert is_valid_suppxx_target("SUPPAE", "AEACN2", {"ae", "dm"}) is True
    assert is_valid_suppxx_target("SUPPAE", "TOO_LONG_QNAM", {"AE"}) is False
    assert is_valid_suppxx_target("SUPPAE", "BAD Q!", {"AE"}) is False
    assert is_valid_suppxx_target("SUPPAE", "12345678", {"AE"}) is False
    assert is_valid_suppxx_target("SUPPSUPPAE", "Q1", {"SUPPAE", "AE"}) is False
    assert is_valid_suppxx_target("SUPPZZ", "Q1", {"AE"}) is False

    assert classify_codelist_or_unit("CL.NY", {"NY"}, {"mg"}) == "codelist"
    assert classify_codelist_or_unit("CL.", {""}, {"mg"}) == "unknown"
    assert classify_codelist_or_unit("mg", {"NY"}, {"mg"}) == "unit"
    assert classify_codelist_or_unit("???", {"NY"}, {"mg"}) == "unknown"
    assert classify_codelist_or_unit("", {"NY"}, {"mg"}) is None


def test_parse_dta_specialization_special_and_edge_rows() -> None:
    vis = parse_dta_specialization("SV: VISITNUM, SVSTDTC")
    assert vis[0].domain == "SV"
    assert vis[0].columns == ["VISITNUM", "SVSTDTC"]
    assert vis[0].unparsed == []

    susar = parse_dta_specialization('AE: AESER = "Y", AEREL = "RELATED"')
    assert susar[0].domain == "AE"
    assert susar[0].normalized_where == 'AESER EQ "Y" AND AEREL EQ "RELATED"'

    death = parse_dta_specialization('DS: DSDECOD = "DEATH"; AE: AEOUT = "FATAL"')
    assert len(death) == 2
    assert death[0].domain == "DS" and death[0].normalized_where == 'DSDECOD EQ "DEATH"'
    assert death[1].domain == "AE" and death[1].normalized_where == 'AEOUT EQ "FATAL"'

    aesi = parse_dta_specialization("AE: AESPID or CE flagged as special interest")
    assert aesi[0].columns == []
    assert aesi[0].unparsed == ["AESPID or CE flagged as special interest"]

    quoted = parse_dta_specialization('CE: CETERM = "MI, ACUTE"')
    assert quoted[0].conditions == ['CETERM EQ "MI, ACUTE"']
    assert quoted[0].columns == []

    bad_rhs = parse_dta_specialization("LB: LBTESTCD=A=B")
    assert bad_rhs[0].conditions == []
    assert bad_rhs[0].unparsed == ["LBTESTCD=A=B"]


def test_synthetic_library_loader_validation_and_sqlite_views(tmp_path: Path) -> None:
    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=tmp_path / "none.env")
    lib = tmp_path / "lib"
    lib.mkdir()

    _write_dataset(
        lib / cfg.library_files.ecrf,
        ["SOURCE_SHEET", "SHEET_SEQ", "LIBRARYLEVEL", "FORMOID", "CODELISTID"],
        [
            ["Forms", 1, "Global", "DM", None],
            ["Forms", True, None, "BAD", None],  # bool SHEET_SEQ rejected; null eCRF is NOT shared
            ["Fields", 1, "Global", "DM", None],
            ["Codelists", 1, "Global", None, "NY"],
        ],
    )
    _write_dataset(lib / cfg.library_files.cdash, ["LIBRARYLEVEL"], [["Global"]])
    _write_dataset(lib / cfg.library_files.edit_checks, ["LIBRARY_LEVEL"], [["Global"]])
    _write_dataset(lib / cfg.library_files.dmp, ["LIBRARYLEVEL"], [["Global"]])
    _write_dataset(lib / cfg.library_files.report_list, ["LIBRARYLEVEL"], [["Global"]])
    _write_dataset(
        lib / cfg.library_files.dta,
        ["SOURCE_SHEET", "SHEET_SEQ", "LIBRARYLEVEL"],
        [["2_DTA_Data_Type", 1, "Global"], ["3_Biomedical_Concepts", 1, None]],
    )
    _write_dataset(
        lib / cfg.library_files.sdtm,
        ["SOURCE_SHEET", "SHEET_SEQ", "LIBRARYLEVEL", "CODELISTID"],
        [
            ["Datasets", 1, "Global", None],
            ["Variables", 1, None, None],
            ["Codelists", 1, None, "CL.NY"],
            ["Codelists", 2, None, "CL.AGEU"],
        ],
    )

    bundle = load_library(lib, config=cfg)
    assert len(bundle.rows) == 14
    assert bundle.sdtm_only_codelists == ["AGEU"]
    ecrf_null = next(r for r in bundle.rows if r.artifact == "ecrf" and r.payload["FORMOID"] == "BAD")
    assert ecrf_null.sheet_seq is None
    assert ecrf_null.is_shared is False
    assert "library_level" not in ecrf_null.payload
    cdash_row = next(r for r in bundle.rows if r.artifact == "cdash")
    assert cdash_row.source_sheet == "Form_Templates"
    ec_row = next(r for r in bundle.rows if r.artifact == "edit_checks")
    assert ec_row.library_level == "Global"
    assert ec_row.source_sheet == "EditChecks"
    dta_null = next(r for r in bundle.rows if r.artifact == "dta" and r.source_sheet == "3_Biomedical_Concepts")
    assert dta_null.is_shared is True

    # Empty bundle wipe refused; fresh DB creates WAL & all 11 views
    db_path = tmp_path / "fresh" / "lib.db"
    with pytest.raises(ValueError, match="empty LibraryBundle"):
        load_library_into_sqlite(db_path, LibraryBundle())
    assert load_library_into_sqlite(db_path, bundle) == 14

    conn = connect(db_path)
    try:
        assert conn.execute("PRAGMA journal_mode;").fetchone()[0].lower() == "wal"
        assert conn.execute("SELECT COUNT(*) FROM v_library_ecrf_codelists").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM v_library_cdash").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM v_library_edit_checks").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM v_library_dmp").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM v_library_report_list").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM v_library_dta").fetchone()[0] == 2
    finally:
        conn.close()

    # records count mismatch rejected
    _write_dataset(lib / cfg.library_files.cdash, ["LIBRARYLEVEL"], [["Global"]], records=99)
    with pytest.raises(ValueError, match="record count mismatch"):
        load_library(lib, config=cfg)

    # NaN constant rejected
    (lib / cfg.library_files.cdash).write_text(
        '{"records":1,"columns":[{"name":"X"}],"rows":[[NaN]]}', encoding="utf-8"
    )
    with pytest.raises(ValueError, match="Non-standard JSON"):
        load_library(lib, config=cfg)


def test_load_real_library_and_sqlite_views(tmp_path: Path) -> None:
    if not LIB_DIR.is_dir():
        pytest.skip("data/ps03/library not present locally")

    cfg = load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=tmp_path / "none.env")
    bundle = load_library(LIB_DIR, config=cfg)

    assert len(bundle.rows) == 7123
    assert bundle.counts_by_artifact["ecrf"] == 1700
    assert bundle.counts_by_artifact["cdash"] == 896
    assert bundle.counts_by_artifact["edit_checks"] == 894
    assert bundle.counts_by_artifact["dmp"] == 578
    assert bundle.counts_by_artifact["report_list"] == 491
    assert bundle.counts_by_artifact["sdtm"] == 1498
    assert bundle.counts_by_artifact["dta"] == 1066
    assert len(bundle.ecrf_codelist_ids & bundle.sdtm_codelist_ids_stripped) == 155
    assert len(bundle.sdtm_only_codelists) == 10

    assert all(r.library_level for r in bundle.rows if r.artifact == "edit_checks")
    assert all(r.is_shared for r in bundle.rows if r.artifact == "sdtm")
    assert sum(1 for r in bundle.rows if r.artifact == "dta" and r.is_shared) == 1056

    units = set(cfg.normalization.unit_allow_list)
    unknowns = [
        r.payload["CODELIST_UNIT"]
        for r in bundle.rows
        if r.artifact == "ecrf" and r.source_sheet == "Fields"
        if classify_codelist_or_unit(r.payload.get("CODELIST_UNIT"), bundle.ecrf_codelist_ids, units) == "unknown"
    ]
    assert unknowns == []

    # Verify all 101 DTA 3_Biomedical_Concepts parse cleanly (only BC-SAF-AESI produces unparsed prose)
    dta_bcs = [r for r in bundle.rows if r.artifact == "dta" and r.source_sheet == "3_Biomedical_Concepts"]
    assert len(dta_bcs) == 101
    unparsed_ids = [
        r.payload["CONCEPTID"]
        for r in dta_bcs
        if any(c.unparsed for c in parse_dta_specialization(r.payload.get("DATASET_SPECIALIZATION")))
    ]
    assert unparsed_ids == ["BC-SAF-AESI"]

    db_path = tmp_path / "library.db"
    init_db(db_path)
    assert load_library_into_sqlite(db_path, bundle) == 7123

    conn = connect(db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM v_library_ecrf_forms").fetchone()[0] == 113
        assert conn.execute("SELECT COUNT(*) FROM v_library_ecrf_fields").fetchone()[0] == 896
        assert conn.execute("SELECT COUNT(*) FROM v_library_ecrf_codelists").fetchone()[0] == 691
        assert conn.execute("SELECT COUNT(*) FROM v_library_sdtm_datasets").fetchone()[0] == 35
        assert conn.execute("SELECT COUNT(*) FROM v_library_sdtm_variables").fetchone()[0] == 705
        assert conn.execute("SELECT COUNT(*) FROM v_library_sdtm_codelists").fetchone()[0] == 758
    finally:
        conn.close()
