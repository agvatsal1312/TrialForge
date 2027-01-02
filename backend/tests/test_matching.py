"""Tests for the hybrid Library matching engine, soft TA boost, and cross-TA fallback."""

from __future__ import annotations

import logging
import math
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from app.config import DEFAULT_CONFIG_PATH, MatchingWeights, load_config
from app.core.ingest.usdm import (
    ParsedActivity,
    ParsedBiomedicalConcept,
    ParsedNarrativeSection,
    ParsedProtocol,
    VisitSchedule,
    parse_usdm_file,
)
from app.core.matching import (
    BM25Index,
    HybridMatcher,
    LibraryCandidate,
    MatchQuery,
    build_synonym_lookup,
    canonicalize_test_code,
    evaluate_candidate_ta,
    extract_dta_bc_candidates,
    match_activities_to_forms,
    match_biomedical_concepts,
    normalize_for_match,
    normalize_tokens,
    resolve_ta_boost,
    resolve_weights,
)
from app.core.matching.scorer import normalize_specimen_base, normalize_unit_value
from app.core.normalize.library import LibraryBundle, LibraryRow, load_library

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
LIB_DIR = REPO_ROOT / "data" / "ps03" / "library"
PROTO_DIR = REPO_ROOT / "data" / "ps03" / "protocols"


def _cfg(tmp_path: Path):
    return load_config(DEFAULT_CONFIG_PATH, env={}, dotenv_path=tmp_path / "none.env")


def test_resolve_ta_boost_and_strict_rlt_gate(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)

    card = resolve_ta_boost("Cardiovascular", config=cfg)
    assert card.boosted_levels == ["Cardiometabolic"]
    assert card.unmapped_ta is False
    assert card.rlt_gated_in is False

    diab = resolve_ta_boost("Endocrinology / Metabolism", config=cfg)
    assert diab.boosted_levels == ["Cardiometabolic"]
    assert diab.unmapped_ta is False

    brca = resolve_ta_boost("Oncology", "ACT-11 Prior adjuvant radiotherapy", config=cfg)
    assert brca.boosted_levels == ["Oncology"]
    assert brca.rlt_gated_in is False
    assert brca.rlt_matched_keywords == []

    near_miss = resolve_ta_boost("Oncology", "psmax myradioligand dosimetryroom", config=cfg)
    assert near_miss.boosted_levels == ["Oncology"]
    assert near_miss.rlt_gated_in is False

    pros = resolve_ta_boost(
        "Oncology",
        "PSMA PET/CT with quantitative SPECT/CT dosimetry and radiation safety release",
        config=cfg,
    )
    assert pros.boosted_levels == ["Oncology", "Radioligand Therapies"]
    assert pros.rlt_gated_in is True
    assert set(pros.rlt_matched_keywords) == {"dosimetry", "radiation safety", "psma", "spect/ct"}

    sma = resolve_ta_boost("Neurology / Gene Therapy", "AAV capsid vector infusion", config=cfg)
    assert sma.boosted_levels == ["Gene Therapy"]
    assert "Immunology" not in sma.boosted_levels

    mal = resolve_ta_boost("Infectious Diseases", config=cfg)
    assert mal.boosted_levels == []
    assert mal.unmapped_ta is True
    assert mal.warnings and "Infectious Diseases" in mal.warnings[0]

    for missing in (None, "   ", "Rare Dermatology X"):
        res = resolve_ta_boost(missing, config=cfg)
        assert res.boosted_levels == []
        assert res.unmapped_ta is True
        assert res.warnings


def test_rlt_gate_ignores_exclusion_prose_in_narrative_sections(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    lib = LibraryBundle(
        rows=[
            LibraryRow(
                artifact="ecrf",
                source_sheet="Forms",
                library_level="Radioligand Therapies",
                payload={"FORMOID": "DOSIM", "FORMNAME": "Radioligand Administration", "PRIMARY_SDTM_DOMAIN": "EX"},
            )
        ]
    )
    proto = ParsedProtocol(
        study_id="EX-ONC",
        version_id="1.0",
        therapeutic_area="Oncology",
        title="Phase 3 Kinase Inhibitor Study",
        visit_schedule=VisitSchedule(anchor_day=1, visits=[]),
        activities=[ParsedActivity(activity_id="ACT-1", name="Oral tablet dosing")],
        narrative_sections=[
            ParsedNarrativeSection(
                section_id="5.2",
                text_html_raw="<p>Prior PSMA radioligand therapy or dosimetry is excluded.</p>",
                text_plain="Prior PSMA radioligand therapy or dosimetry is excluded.",
            )
        ],
    )
    af = match_activities_to_forms(proto, lib, config=cfg)
    assert af.ta_boost.rlt_gated_in is False
    assert af.ta_boost.boosted_levels == ["Oncology"]


def test_evaluate_candidate_ta_shared_global_boosted_and_cross_ta(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    ta = resolve_ta_boost("Cardiovascular", config=cfg)

    assert evaluate_candidate_ta("Oncology", True, ta) == (False, False, 0)
    assert evaluate_candidate_ta(None, True, ta) == (False, False, 0)
    assert evaluate_candidate_ta(None, False, ta) == (False, True, 2)
    assert evaluate_candidate_ta("   ", False, ta) == (False, True, 2)
    assert evaluate_candidate_ta("Global", False, ta) == (False, False, 0)
    assert evaluate_candidate_ta("Cardiometabolic", False, ta) == (True, False, 1)
    assert evaluate_candidate_ta("Immunology", False, ta) == (False, True, 2)


def test_weight_renormalization_and_embedding_guards(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    w_no_emb = resolve_weights(cfg.matching.weights, has_structured=True, has_embedding=False)
    assert math.isclose(w_no_emb["lexical"], 0.55 / 0.85, rel_tol=1e-9)
    assert math.isclose(w_no_emb["structured"], 0.30 / 0.85, rel_tol=1e-9)
    assert "embedding" not in w_no_emb
    assert math.isclose(sum(w_no_emb.values()), 1.0, rel_tol=1e-9)

    w_full = resolve_weights(cfg.matching.weights, has_structured=True, has_embedding=True)
    assert math.isclose(w_full["lexical"], 0.55, rel_tol=1e-9)
    assert math.isclose(w_full["structured"], 0.30, rel_tol=1e-9)
    assert math.isclose(w_full["embedding"], 0.15, rel_tol=1e-9)

    w_lex_only = resolve_weights(cfg.matching.weights, has_structured=False, has_embedding=False)
    assert w_lex_only == {"lexical": 1.0}

    assert resolve_weights(
        MatchingWeights(lexical=0.0, structured=1.0, embedding=0.0),
        has_structured=False,
        has_embedding=False,
    ) == {"lexical": 1.0}

    cand = LibraryCandidate(library_id="F1", label="Vital Signs", sdtm_domain="VS", library_level="Global")
    q = MatchQuery(query_id="Q1", label="Vital Signs", entity_type="form", sdtm_domain="VS")
    matcher = HybridMatcher([cand], config=cfg)
    ta = resolve_ta_boost("Cardiovascular", config=cfg)

    r_high = matcher.match(q, ta, embedding_similarity=lambda _a, _b: 2.5)
    assert r_high.embedding_score == 1.0
    assert r_high.score == 1.0
    assert r_high.active_weights["embedding"] > 0.0

    r_low = matcher.match(q, ta, embedding_similarity=lambda _a, _b: -0.4)
    assert r_low.embedding_score == 0.0
    assert r_low.raw_score < 1.0

    def _boom(_a: str, _b: str) -> float:
        raise RuntimeError("API timeout")

    r_err = matcher.match(q, ta, embedding_similarity=_boom)
    assert r_err.embedding_score is None
    assert "embedding" not in r_err.active_weights

    def _net_timeout(_a: str, _b: str) -> float:
        raise TimeoutError("connection timed out")

    r_timeout = matcher.match(q, ta, embedding_similarity=_net_timeout)
    assert r_timeout.embedding_score is None
    assert "embedding" not in r_timeout.active_weights

    r_nan = matcher.match(q, ta, embedding_similarity=lambda _a, _b: float("nan"))
    assert r_nan.embedding_score is None
    assert "embedding" not in r_nan.active_weights


def test_cross_ta_fallback_and_demoted_exact_method(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    ta = resolve_ta_boost("Infectious Diseases", config=cfg)
    cands = [
        LibraryCandidate(library_id="DM", label="Demographics", library_level="Global", sdtm_domain="DM"),
        LibraryCandidate(
            library_id="BLED",
            label="Bleeding Event",
            library_level="Hematology",
            sdtm_domain="CE",
            keywords="bleeding; haemorrhage; transfusion",
        ),
    ]
    matcher = HybridMatcher(cands, config=cfg)
    q = MatchQuery(query_id="ACT-27", label="Bleeding event", entity_type="form", sdtm_domain="CE")
    res = matcher.match(q, ta)
    assert res.library_item_id == "BLED"
    assert res.classification == "Reused"
    assert res.cross_ta_warning is True
    assert res.needs_reconciler is True
    assert "Cross-TA warning" in res.rationale
    assert "not approval" in res.rationale
    assert res.review_status == "Needs review"

    # Exact pre-pass hit with NO deltas demoted to New by structured+embedding disagreement
    # must report match_method="hybrid" and needs_reconciler=True.
    bc_cand = LibraryCandidate(
        library_id="DEMOTE",
        label="Exact Name",
        library_level="Global",
        data_source="edc",
    )
    q_demote = MatchQuery(
        query_id="QD",
        label="Exact Name",
        entity_type="dta_bc",
        data_source="external",
    )
    r_demote = HybridMatcher([bc_cand], config=cfg).match(
        q_demote,
        resolve_ta_boost("Cardiovascular", config=cfg),
        embedding_similarity=lambda _a, _b: 0.0,
    )
    assert r_demote.classification == "New"
    assert r_demote.match_method == "hybrid"
    assert r_demote.needs_reconciler is True

    # Differing non-placeholder proposed_test_code forces Reused with modification delta.
    bc_code = LibraryCandidate(
        library_id="BC-LB-GLUF",
        label="Glucose",
        library_level="Global",
        proposed_test_code="GLUF",
    )
    r_code_delta = HybridMatcher([bc_code], config=cfg).match(
        MatchQuery(query_id="BC-11", label="Glucose", entity_type="dta_bc", proposed_test_code="GLUC"),
        resolve_ta_boost("Endocrinology / Metabolism", config=cfg),
    )
    assert r_code_delta.classification == "Reused with modification"
    assert [(d.field, d.protocol_value, d.library_value) for d in r_code_delta.diff_from_library] == [
        ("proposed_test_code", "GLUC", "GLUF")
    ]


def test_placeholder_code_ignored_in_label_keyword_code_and_cdash(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    syn = build_synonym_lookup(cfg.matching.bc_synonyms)
    assert canonicalize_test_code("C17649", {"C17649"}, syn) is None
    assert canonicalize_test_code("CPEPTIDE", {"C17649"}, syn) == "CPEP"
    assert canonicalize_test_code("BNPPRONT", {"C17649"}, syn) == "NTPROBNP"
    assert canonicalize_test_code("TROPONT", {"C17649"}, syn) == "TROPHS"
    assert canonicalize_test_code("MALB", {"C17649"}, syn) == "UALB"
    assert canonicalize_test_code("GLUC", {"C17649"}, syn) == "GLUC"
    assert canonicalize_test_code("GLUF", {"C17649"}, syn) == "GLUF"

    # "NA" in free text or non-applicable sentinels must NEVER map to "SODIUM".
    assert "sodium" not in normalize_tokens("not applicable (NA)")
    for sentinel in (
        "N/A",
        "n/a",
        "N.A.",
        "N.A",
        "N-A",
        "N / A",
        "N/ A",
        "not applicable",
        "None",
        "null",
        "nil",
        "tbd",
        "unknown",
    ):
        assert canonicalize_test_code(sentinel, {"C17649"}, syn) is None
    # Punctuation-wrapped "NA" variants must NOT collapse to bare chemical symbol "SODIUM".
    for wrapped_na in ("NA.", "NA/", "(NA)", "NA?", "-NA", "NA-"):
        assert canonicalize_test_code(wrapped_na, {"C17649"}, syn) != "SODIUM"
    assert canonicalize_test_code("NA", {"C17649"}, syn) == "SODIUM"
    assert canonicalize_test_code("na", {"C17649"}, syn) == "SODIUM"
    # Punctuated 2-letter tokens must not space-compact into a 2-char chemical code collision in either direction.
    ca_syn = build_synonym_lookup({"CALCIUM": ["CA"]})
    assert canonicalize_test_code("C/A", {"C17649"}, ca_syn) == "C/A"
    assert canonicalize_test_code("CA", {"C17649"}, ca_syn) == "CALCIUM"
    rev_syn = build_synonym_lookup({"OTHER": ["C/A"]})
    assert canonicalize_test_code("CA", {"C17649"}, rev_syn) == "CA"

    cand = LibraryCandidate(
        library_id="OTHER",
        label="C17649",
        keywords="C17649; unrelated",
        proposed_test_code="C17649",
        cdash_variable="C17649",
        library_level="Global",
    )
    q = MatchQuery(
        query_id="Q-PH",
        label="C17649",
        entity_type="dta_bc",
        proposed_test_code="C17649",
        cdash_variable="C17649",
    )
    ranked_ph = HybridMatcher([cand], config=cfg).rank_candidates(q, resolve_ta_boost("Cardiovascular", config=cfg))
    assert ranked_ph[0].exact_reasons == []
    assert ranked_ph[0].match_method == "hybrid"

    cand_diff = LibraryCandidate(
        library_id="OTHER2",
        label="Completely Unrelated Enzyme",
        proposed_test_code="C17649",
        cdash_variable="C17649",
        library_level="Global",
    )
    q_diff = MatchQuery(
        query_id="Q-PH2",
        label="Infant Motor Score",
        entity_type="dta_bc",
        proposed_test_code="C17649",
        cdash_variable="C17649",
    )
    res = HybridMatcher([cand_diff], config=cfg).match(q_diff, resolve_ta_boost("Cardiovascular", config=cfg))
    assert res.match_method == "hybrid"
    assert res.classification == "New"
    assert res.library_item_id is None
    assert res.library_level == "Study"
    assert res.library_candidate is None


def test_duplicate_bc_synonyms_validator_rejects_collisions(tmp_path: Path) -> None:
    def _load_with(overrides: dict[str, list[str]], name: str) -> None:
        raw = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
        raw["matching"]["bc_synonyms"].update(overrides)
        bad_yaml = tmp_path / name
        bad_yaml.write_text(yaml.safe_dump(raw), encoding="utf-8")
        load_config(bad_yaml, env={}, dotenv_path=tmp_path / "none.env")

    with pytest.raises(ValidationError, match="Duplicate bc_synonyms alias"):
        _load_with({"FOO": ["c-peptide"]}, "dup_syn.yaml")
    with pytest.raises(ValidationError, match="Duplicate bc_synonyms alias"):
        _load_with({"FOO": ["haemoglobin"], "BAR": ["hemoglobin"]}, "uk_us_dup.yaml")
    with pytest.raises(ValidationError, match="Duplicate bc_synonyms alias"):
        _load_with({"FOO": ["ＣＰＥＰ"]}, "nfkc_dup.yaml")
    with pytest.raises(ValidationError, match="blank/punctuation-only"):
        _load_with({"FOO": [""]}, "blank_alias.yaml")
    with pytest.raises(ValidationError, match="blank/punctuation-only"):
        _load_with({"FOO": ["---"]}, "punct_alias.yaml")
    with pytest.raises(ValidationError, match="self-alias"):
        _load_with({"FOO": ["foo"]}, "self_alias.yaml")


def test_bc_synonyms_specimen_conflict_and_deltas(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    ta = resolve_ta_boost("Cardiovascular", config=cfg)
    cands = [
        LibraryCandidate(
            library_id="BC-BMK-NTPROBNP",
            label="N-terminal pro B-type natriuretic peptide",
            library_level="Immunology",
            proposed_test_code="NTPROBNP",
            sdtm_domain="LB",
            specimen="Plasma",
            unit="pg/mL",
        ),
        LibraryCandidate(
            library_id="BC-BMK-TROPHS",
            label="High sensitivity troponin",
            library_level="Immunology",
            proposed_test_code="TROPHS",
            sdtm_domain="LB",
            specimen="Plasma",
            unit="ng/L",
        ),
        LibraryCandidate(
            library_id="BC-LB-CPEP",
            label="C-peptide",
            library_level="Global",
            proposed_test_code="CPEP",
            sdtm_domain="LB",
            specimen="Serum",
            unit="ng/mL",
        ),
        LibraryCandidate(
            library_id="BC-LB-CREAT",
            label="Creatinine",
            library_level="Global",
            proposed_test_code="CREAT",
            sdtm_domain="LB",
            specimen="Serum",
            unit="mg/dL",
        ),
        LibraryCandidate(
            library_id="BC-LB-UCREAT",
            label="Urine creatinine",
            library_level="Global",
            proposed_test_code="UCREAT",
            sdtm_domain="LB",
            specimen="Urine",
            unit="mg/dL",
        ),
        LibraryCandidate(
            library_id="BC-LB-GLUF",
            label="Glucose (fasting)",
            library_level="Global",
            proposed_test_code="GLUF",
            sdtm_domain="LB",
            specimen="Plasma",
            unit="mg/dL",
        ),
    ]
    matcher = HybridMatcher(cands, config=cfg)

    r_bnp = matcher.match(
        MatchQuery(
            query_id="BC-13",
            label="N-terminal pro-B-type natriuretic peptide",
            entity_type="dta_bc",
            proposed_test_code="BNPPRONT",
            sdtm_domain="LB",
            specimen="Serum",
            unit="pg/mL",
        ),
        ta,
    )
    assert r_bnp.library_item_id == "BC-BMK-NTPROBNP"
    assert r_bnp.match_method == "exact"
    assert r_bnp.classification == "Reused with modification"
    assert r_bnp.cross_ta_warning is True
    assert r_bnp.needs_reconciler is True
    assert [(d.field, d.protocol_value, d.library_value) for d in r_bnp.diff_from_library] == [
        ("specimen", "Serum", "Plasma")
    ]

    # Unit mismatch on exact synonym match with compatible specimen forces Reused with modification.
    r_trop = matcher.match(
        MatchQuery(
            query_id="BC-14",
            label="Troponin T (high-sensitivity)",
            entity_type="dta_bc",
            proposed_test_code="TROPONT",
            sdtm_domain="LB",
            specimen="Plasma",
            unit="pg/mL",
        ),
        ta,
    )
    assert r_trop.library_item_id == "BC-BMK-TROPHS"
    assert r_trop.match_method == "exact"
    assert r_trop.classification == "Reused with modification"
    assert [(d.field, d.protocol_value, d.library_value) for d in r_trop.diff_from_library] == [
        ("unit", "pg/mL", "ng/L")
    ]

    # Urine creatinine must NOT short-circuit to serum BC-LB-CREAT; picks BC-LB-UCREAT with deltas.
    r_ucreat = matcher.match(
        MatchQuery(
            query_id="BC-26",
            label="Creatinine (urine)",
            entity_type="dta_bc",
            proposed_test_code="CREAT",
            sdtm_domain="LB",
            specimen="Urine (first morning void)",
            unit="mg/dL",
        ),
        ta,
    )
    assert r_ucreat.library_item_id == "BC-LB-UCREAT"
    assert r_ucreat.classification == "Reused with modification"
    assert [(d.field, d.protocol_value, d.library_value) for d in r_ucreat.diff_from_library] == [
        ("specimen", "Urine (first morning void)", "Urine"),
        ("proposed_test_code", "CREAT", "UCREAT"),
    ]

    # Same biological matrix with distinct qualifier keeps exact code/synonym hit (lexical_score=1.0)
    # while detect_structural_deltas() still forces Reused with modification.
    r_ucreat_exact = matcher.match(
        MatchQuery(
            query_id="BC-26-EX",
            label="Creatinine (urine)",
            entity_type="dta_bc",
            proposed_test_code="UCREAT",
            sdtm_domain="LB",
            specimen="Urine (first morning void)",
            unit="mg/dL",
        ),
        ta,
    )
    assert r_ucreat_exact.library_item_id == "BC-LB-UCREAT"
    assert r_ucreat_exact.match_method == "exact"
    assert "exact_test_code(UCREAT)" in r_ucreat_exact.top_candidates[0].exact_reasons
    assert r_ucreat_exact.lexical_score == 1.0
    assert r_ucreat_exact.classification == "Reused with modification"
    assert [(d.field, d.protocol_value, d.library_value) for d in r_ucreat_exact.diff_from_library] == [
        ("specimen", "Urine (first morning void)", "Urine")
    ]

    # Glucose must NOT silently Reused-match Glucose (fasting).
    r_gluc = matcher.match(
        MatchQuery(
            query_id="BC-22",
            label="Glucose",
            entity_type="dta_bc",
            proposed_test_code="GLUC",
            sdtm_domain="LB",
            specimen="Plasma (fluoride)",
            unit="mg/dL",
        ),
        ta,
    )
    assert r_gluc.classification != "Reused"

    # CPEPTIDE <-> CPEP exact synonym with zero deltas classifies as Reused.
    r_cpep = matcher.match(
        MatchQuery(
            query_id="BC-31",
            label="C-peptide (fasting)",
            entity_type="dta_bc",
            proposed_test_code="CPEPTIDE",
            sdtm_domain="LB",
            specimen="Serum",
            unit="ng/mL",
        ),
        resolve_ta_boost("Endocrinology / Metabolism", config=cfg),
    )
    assert r_cpep.library_item_id == "BC-LB-CPEP"
    assert r_cpep.match_method == "exact"
    assert r_cpep.classification == "Reused"
    assert r_cpep.diff_from_library == []
    assert r_cpep.cross_ta_warning is False


def test_specimen_qualifiers_unicode_units_and_deltas(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    # Benign container/calculation qualifiers strip cleanly.
    assert normalize_specimen_base("Whole blood (EDTA)") == normalize_specimen_base("Whole blood")
    assert normalize_specimen_base("Plasma (fluoride)") == "plasma"
    assert normalize_specimen_base("Plasma (citrate)") == "plasma"
    assert normalize_specimen_base("Serum (calculated)") == "serum"
    assert normalize_specimen_base("Whole blood (PBMC, sodium heparin)") == "whole blood (pbmc)"
    assert normalize_specimen_base("Whole blood (PBMC, sodium-heparin)") == "whole blood (pbmc)"

    # Clinically distinct qualifiers MUST be preserved.
    assert normalize_specimen_base("Urine (24-hour)") != normalize_specimen_base("Urine (spot)")
    assert normalize_specimen_base("Serum (fasting)") != normalize_specimen_base("Serum (non-fasting)")
    assert normalize_specimen_base("Blood (arterial)") != normalize_specimen_base("Blood (venous)")
    assert normalize_specimen_base("Urine (first morning void)") != normalize_specimen_base("Urine")
    assert normalize_specimen_base("Serum") != normalize_specimen_base("Plasma")
    assert normalize_specimen_base("Haemoglobin (EDTA)") == "hemoglobin"

    assert normalize_unit_value("mL/min/1.73m²") == normalize_unit_value("mL/min/1.73m2")
    assert normalize_unit_value("µg/mL") == normalize_unit_value("ug/mL")
    assert normalize_unit_value("msec") == normalize_unit_value("ms")
    assert normalize_for_match("Haemoglobin – K⁺\u200b") == "hemoglobin k"

    cand = LibraryCandidate(
        library_id="LOGF",
        label="Adverse Events",
        library_level="Global",
        sdtm_domain="AE",
        is_log=True,
    )
    q = MatchQuery(query_id="AEQ", label="Adverse Events", entity_type="form", sdtm_domain="CE", is_log=False)
    res = HybridMatcher([cand], config=cfg).match(q, resolve_ta_boost("Cardiovascular", config=cfg))
    assert res.classification == "Reused with modification"
    assert {d.field for d in res.diff_from_library} == {"sdtm_domain", "is_log"}
    assert res.library_candidate is False


def test_ta_boost_ranking_only_and_zero_raw_guard(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    ta = resolve_ta_boost("Cardiovascular", config=cfg)

    # Zero raw_score must NOT receive TA boost and unrelated ties must NOT spam needs_reconciler.
    c_cm = LibraryCandidate(library_id="CM1", label="Alpha One", library_level="Cardiometabolic")
    c_cm2 = LibraryCandidate(library_id="CM2", label="Alpha Two", library_level="Cardiometabolic")
    r_zero = HybridMatcher([c_cm, c_cm2], config=cfg).match(
        MatchQuery(query_id="QZ", label="Unrelated Zeta", entity_type="dta_bc"),
        ta,
    )
    assert r_zero.raw_score == 0.0
    assert r_zero.ta_boost == 0.0
    assert r_zero.score == 0.0
    assert r_zero.classification == "New"
    assert r_zero.needs_reconciler is False

    # Non-zero raw_score gets TA boost for ranking only — never flips New -> Modified!
    c_glb = LibraryCandidate(library_id="A_GLB", label="Gamma Delta", library_level="Global", sdtm_domain="QS")
    c_boost = LibraryCandidate(
        library_id="B_CM", label="Gamma Delta", library_level="Cardiometabolic", sdtm_domain="QS"
    )
    # Match 1 of 2 tokens (raw_score < T_MODIFY=0.58) so boost lifts ranked score ONLY.
    q_partial = MatchQuery(query_id="QP", label="Gamma Epsilon Zeta", entity_type="dta_bc", sdtm_domain="QS")
    ranked = HybridMatcher([c_glb, c_boost], config=cfg).rank_candidates(q_partial, ta)
    assert ranked[0].library_id == "B_CM"
    assert ranked[0].ta_boost == cfg.ta_ranking.soft_boost_weight
    assert ranked[0].score > ranked[1].score
    assert ranked[0].raw_score == ranked[1].raw_score
    res_partial = HybridMatcher([c_glb, c_boost], config=cfg).match(q_partial, ta)
    assert res_partial.raw_score < cfg.matching.thresholds.dta_bc.modify
    assert res_partial.classification == "New"

    # raw_score close_tie MUST still flag needs_reconciler=True even when ta_boost separates boosted scores.
    # Add shared structured fields so raw_score sits cleanly between T_MODIFY+0.05 (0.63) and T_REUSE-0.05 (0.80).
    c_mod_glb = LibraryCandidate(
        library_id="A_MOD",
        label="Delta Alpha Beta Kappa",
        library_level="Global",
        sdtm_domain="LB",
        specimen="Serum",
        unit="mg/dL",
    )
    c_mod_boost = LibraryCandidate(
        library_id="B_MOD",
        label="Delta Alpha Beta Kappa",
        library_level="Cardiometabolic",
        sdtm_domain="LB",
        specimen="Serum",
        unit="mg/dL",
    )
    r_tie = HybridMatcher([c_mod_glb, c_mod_boost], config=cfg).match(
        MatchQuery(
            query_id="QT",
            label="Delta Alpha Beta Gamma",
            entity_type="dta_bc",
            sdtm_domain="LB",
            specimen="Serum",
            unit="mg/dL",
        ),
        ta,
    )
    assert r_tie.classification == "Reused with modification"
    assert abs(r_tie.raw_score - 0.58) > 0.05
    assert abs(r_tie.raw_score - 0.85) > 0.05
    assert math.isclose(r_tie.score - r_tie.top_candidates[1].score, 0.08, abs_tol=1e-6)
    assert abs(r_tie.raw_score - r_tie.top_candidates[1].raw_score) < 0.03
    assert r_tie.needs_reconciler is True

    # secondary_score_margin compares raw_score (boosted primary must NOT exclude equal-raw Global secondary).
    lib_margin = LibraryBundle(
        rows=[
            LibraryRow(
                artifact="ecrf",
                source_sheet="Forms",
                library_level="Cardiometabolic",
                payload={"FORMOID": "CM_F", "FORMNAME": "Delta Alpha Beta Kappa", "PRIMARY_SDTM_DOMAIN": "LB"},
            ),
            LibraryRow(
                artifact="ecrf",
                source_sheet="Forms",
                library_level="Global",
                payload={"FORMOID": "GL_F", "FORMNAME": "Delta Alpha Beta Kappa", "PRIMARY_SDTM_DOMAIN": "LB"},
            ),
        ]
    )
    proto_margin = ParsedProtocol(
        study_id="T-MARG",
        version_id="1.0",
        therapeutic_area="Cardiovascular",
        visit_schedule=VisitSchedule(anchor_day=1, visits=[]),
        activities=[ParsedActivity(activity_id="A1", name="Delta Alpha Beta Gamma", biomedical_concept_ids=["B1"])],
        biomedical_concepts=[ParsedBiomedicalConcept(bc_id="B1", name="Delta", target_sdtm_domain="LB")],
    )
    af_margin = match_activities_to_forms(proto_margin, lib_margin, config=cfg, secondary_score_margin=0.05)
    assert set(af_margin.activities_to_forms["A1"]) == {"CM_F", "GL_F"}

    # Clamped exact match: raw_score ties at 1.0 so applied ta_boost is clamped to 0.0 and Global wins tie-break.
    q_exact = MatchQuery(query_id="QE", label="Gamma Delta", entity_type="form")
    r_exact = HybridMatcher([c_glb, c_boost], config=cfg).rank_candidates(q_exact, ta)
    assert r_exact[0].library_id == "A_GLB"
    assert r_exact[1].ta_boost == 0.0

    # Zero-lexical domain-only, metadata-only, and low-similarity embedding noise must NOT receive ta_boost.
    c_dom_only = LibraryCandidate(
        library_id="SMBG",
        label="Self-monitoring blood glucose",
        library_level="Cardiometabolic",
        sdtm_domain="LB",
    )
    r_dom = HybridMatcher([c_dom_only], config=cfg).match(
        MatchQuery(query_id="ACT-18", label="Local laboratory", entity_type="form", sdtm_domain="LB"),
        ta,
    )
    assert r_dom.lexical_score == 0.0
    assert r_dom.ta_boost == 0.0
    assert r_dom.score == r_dom.raw_score

    c_meta_only = LibraryCandidate(
        library_id="BC-DEV-GLUCV",
        label="Glucose coefficient of variation",
        library_level="Cardiometabolic",
        sdtm_domain="LB",
        unit="%",
    )
    r_meta = HybridMatcher([c_meta_only], config=cfg).match(
        MatchQuery(query_id="BC-10", label="Hemoglobin A1C", entity_type="dta_bc", sdtm_domain="LB", unit="%"),
        ta,
    )
    assert r_meta.lexical_score == 0.0
    assert r_meta.ta_boost == 0.0
    assert r_meta.score == r_meta.raw_score

    r_emb_noise = HybridMatcher([c_meta_only], config=cfg).match(
        MatchQuery(query_id="BC-10-N", label="Hemoglobin A1C", entity_type="dta_bc", sdtm_domain="LB", unit="%"),
        ta,
        embedding_similarity=lambda _a, _b: 0.05,
    )
    assert r_emb_noise.lexical_score == 0.0
    assert r_emb_noise.ta_boost == 0.0

    # Raw-score threshold tier must prevent TA-boosted New from crossing T_MODIFY...
    c_inv_glb = LibraryCandidate(
        library_id="GLB_MOD", label="Alpha Beta Gamma", description="refglb", library_level="Global"
    )
    c_inv_cm = LibraryCandidate(
        library_id="CM_NEW", label="Alpha Beta Gamma", description="refcm", library_level="Cardiometabolic"
    )
    q_inv = MatchQuery(query_id="QINV", label="Alpha Beta Delta", entity_type="dta_bc")

    def _inv_emb(_q: str, c: str) -> float:
        return 1.0 if "refglb" in c else 0.72

    inv_ranked = HybridMatcher([c_inv_glb, c_inv_cm], config=cfg).rank_candidates(
        q_inv, ta, embedding_similarity=_inv_emb
    )
    assert inv_ranked[0].library_id == "GLB_MOD"
    assert inv_ranked[1].library_id == "CM_NEW"
    assert inv_ranked[1].raw_score < cfg.matching.thresholds.dta_bc.modify <= inv_ranked[0].raw_score
    assert inv_ranked[1].score > inv_ranked[0].score
    inv_res = HybridMatcher([c_inv_glb, c_inv_cm], config=cfg).match(
        q_inv, ta, embedding_similarity=_inv_emb
    )
    assert inv_res.classification == "Reused with modification"
    assert inv_res.library_item_id == "GLB_MOD"

    # ...WITHOUT letting a weaker Reused hybrid (deltas=[]) beat a higher-raw exact_label match with a delta.
    c_exact_delta = LibraryCandidate(
        library_id="EX_DELTA",
        label="Serum Troponin",
        library_level="Global",
        sdtm_domain="LB",
        specimen="Serum",
        unit="ng/L",
    )
    c_weak_reused = LibraryCandidate(
        library_id="HYB_OK",
        label="Serum Troponin Assay",
        library_level="Global",
        sdtm_domain="LB",
        specimen="Serum",
        unit="pg/mL",
    )
    c_noise = [
        LibraryCandidate(
            library_id=f"NOISE_{i}",
            label="Glucose Plasma Hemoglobin Potassium Creatinine Albumin Bilirubin",
            library_level="Global",
        )
        for i in range(12)
    ]
    q_delta_rank = MatchQuery(
        query_id="QDR",
        label="Serum Troponin",
        entity_type="dta_bc",
        sdtm_domain="LB",
        specimen="Serum",
        unit="pg/mL",
    )
    dr_matcher = HybridMatcher([c_exact_delta, c_weak_reused, *c_noise], config=cfg)
    dr_ranked = dr_matcher.rank_candidates(q_delta_rank, ta, embedding_similarity=lambda _q, _c: 1.0)
    assert dr_ranked[0].library_id == "EX_DELTA"
    assert dr_ranked[1].library_id == "HYB_OK"
    assert dr_ranked[0].raw_score > dr_ranked[1].raw_score >= cfg.matching.thresholds.dta_bc.reuse
    assert dr_ranked[1].deltas == []
    dr_res = dr_matcher.match(q_delta_rank, ta, embedding_similarity=lambda _q, _c: 1.0)
    assert dr_res.library_item_id == "EX_DELTA"
    assert dr_res.classification == "Reused with modification"
    assert [(d.field, d.protocol_value, d.library_value) for d in dr_res.diff_from_library] == [
        ("unit", "pg/mL", "ng/L")
    ]

    with pytest.raises(ValueError, match="max_forms_per_activity"):
        match_activities_to_forms(proto_margin, lib_margin, config=cfg, max_forms_per_activity=0)


def test_match_quality_rank_and_sdtm_domain_only_resistance(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    ta = resolve_ta_boost("Cardiovascular", config=cfg)

    # exact_label (IC/MH/RANDZ) MUST outrank exact_keyword (CNSW/FAMH/UNBL) regardless of alphabetical ID.
    lib = LibraryBundle(
        rows=[
            LibraryRow(
                artifact="ecrf",
                source_sheet="Forms",
                library_level="Global",
                payload={
                    "FORMOID": "CNSW",
                    "FORMNAME": "Consent Withdrawal",
                    "KEYWORDS": "consent withdrawal; informed consent",
                    "PRIMARY_SDTM_DOMAIN": "DS",
                },
            ),
            LibraryRow(
                artifact="ecrf",
                source_sheet="Forms",
                library_level="Global",
                payload={
                    "FORMOID": "IC",
                    "FORMNAME": "Informed Consent",
                    "KEYWORDS": "consent; ICF",
                    "PRIMARY_SDTM_DOMAIN": "DS",
                },
            ),
            LibraryRow(
                artifact="ecrf",
                source_sheet="Forms",
                library_level="Global",
                payload={
                    "FORMOID": "PROT",
                    "FORMNAME": "Protocol Amendment Acknowledgement",
                    "KEYWORDS": "informed consent; re-consent",
                    "PRIMARY_SDTM_DOMAIN": "DS",
                },
            ),
        ]
    )
    proto = ParsedProtocol(
        study_id="T-EXACT",
        version_id="1.0",
        therapeutic_area="Cardiovascular",
        visit_schedule=VisitSchedule(anchor_day=1, visits=[]),
        activities=[ParsedActivity(activity_id="ACT-01", name="Informed consent", data_source_kind="edc")],
    )
    af = match_activities_to_forms(proto, lib, config=cfg)
    assert af.activity_results[0].library_item_id == "IC"
    assert af.activities_to_forms["ACT-01"] == ["IC"]  # CNSW and PROT must NOT attach as secondary links!

    # Coarse sdtm_domain="QS" alone must NOT pull weak lexical overlap past T_MODIFY.
    bc_matcher = HybridMatcher(
        [
            LibraryCandidate(
                library_id="BC-EPRO-SYMTOT",
                label="Symptom total score",
                library_level="Global",
                sdtm_domain="QS",
            ),
            LibraryCandidate(
                library_id="BC-EPRO-QOLTOT",
                label="Quality of life total score",
                library_level="Global",
                sdtm_domain="QS",
            ),
        ],
        config=cfg,
    )
    r_chop = bc_matcher.match(
        MatchQuery(query_id="BC-28", label="CHOP INTEND total score", entity_type="dta_bc", sdtm_domain="QS"),
        ta,
    )
    assert r_chop.classification == "New"


def test_per_entity_thresholds_and_library_candidate_scope(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    ta = resolve_ta_boost("Cardiovascular", config=cfg)

    for etype in ("form", "field", "dta_bc", "dmp_item", "edit_check"):
        cand = LibraryCandidate(library_id="ITEM1", label="Alpha Beta Gamma", library_level="Global")
        q_exact = MatchQuery(query_id="Q1", label="Alpha Beta Gamma", entity_type=etype)  # type: ignore[arg-type]
        r_hit = HybridMatcher([cand], config=cfg).match(q_exact, ta)
        assert r_hit.classification == "Reused"
        assert r_hit.library_candidate == (False if etype == "form" else None)

        q_miss = MatchQuery(query_id="Q2", label="Unrelated Zeta Omega", entity_type=etype)  # type: ignore[arg-type]
        r_new = HybridMatcher([cand], config=cfg).match(q_miss, ta)
        assert r_new.classification == "New"
        assert r_new.library_item_id is None
        assert r_new.library_level == "Study"
        assert r_new.library_candidate == (True if etype == "form" else None)


def test_mn_activity_to_form_and_dta_parent_level_normalization(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = _cfg(tmp_path)
    lib = LibraryBundle(
        rows=[
            LibraryRow(
                artifact="ecrf",
                source_sheet="Forms",
                library_level="Global",
                payload={
                    "FORMOID": "LBC",
                    "FORMNAME": "Laboratory Sample Collection",
                    "PRIMARY_SDTM_DOMAIN": "LB",
                    "ISLOG": "No",
                },
            ),
            LibraryRow(
                artifact="ecrf",
                source_sheet="Forms",
                library_level="Oncology",
                payload={
                    "FORMOID": "RCTL",
                    "FORMNAME": "Target Lesion RECIST",
                    "KEYWORDS": "RECIST; target lesion; tumor",
                    "PRIMARY_SDTM_DOMAIN": "TR",
                    "ISLOG": "Yes",
                },
            ),
            LibraryRow(
                artifact="ecrf",
                source_sheet="Forms",
                library_level="Oncology",
                payload={
                    "FORMOID": "RCNT",
                    "FORMNAME": "Non-Target Lesion RECIST",
                    "KEYWORDS": "RECIST; non-target lesion; tumor",
                    "PRIMARY_SDTM_DOMAIN": "TR",
                    "ISLOG": "Yes",
                },
            ),
            LibraryRow(
                artifact="dta",
                source_sheet="2_DTA_Data_Type",
                library_level="Immunology",
                payload={"DTAID": " dta-bmk "},
            ),
            LibraryRow(
                artifact="dta",
                source_sheet="3_Biomedical_Concepts",
                library_level=None,
                is_shared=True,
                payload={
                    "CONCEPTID": "BC-BMK-NTPROBNP",
                    "CONCEPTNAME": "N-terminal pro B-type natriuretic peptide",
                    "DTAID": "DTA-BMK",
                    "VENDORTESTCODE": "NTPROBNP",
                    "SPECIMEN": "Plasma",
                    "REPORTEDUNIT": "pg/mL",
                    "DATASET_SPECIALIZATION": 'LB: LBTESTCD = "NTPROBNP"',
                },
            ),
            LibraryRow(
                artifact="dta",
                source_sheet="3_Biomedical_Concepts",
                library_level=None,
                is_shared=True,
                payload={
                    "CONCEPTID": "BC-ORPHAN-DTA",
                    "CONCEPTNAME": "Orphan Concept",
                    "DTAID": "DTA-MISSING",
                },
            ),
            LibraryRow(
                artifact="dta",
                source_sheet="3_Biomedical_Concepts",
                library_level=None,
                is_shared=True,
                payload={
                    "CONCEPTID": "BC-FREE-SHARED",
                    "CONCEPTNAME": "Generic Shared Analyte",
                    "DTAID": None,
                    "VENDORTESTCODE": "SHARED1",
                    "SPECIMEN": "Serum",
                    "REPORTEDUNIT": "mg/L",
                    "DATASET_SPECIALIZATION": 'LB: LBTESTCD = "SHARED1"',
                },
            ),
        ]
    )

    with caplog.at_level(logging.WARNING):
        dta_cands = {c.library_id: c for c in extract_dta_bc_candidates(lib)}
    assert dta_cands["BC-BMK-NTPROBNP"].library_level == "Immunology"
    assert dta_cands["BC-BMK-NTPROBNP"].is_shared is False
    assert dta_cands["BC-ORPHAN-DTA"].is_shared is False
    assert any("DTA-MISSING" in rec.message for rec in caplog.records)
    assert dta_cands["BC-FREE-SHARED"].is_shared is True

    proto = ParsedProtocol(
        study_id="SYN-MN",
        version_id="1.0",
        therapeutic_area="Oncology",
        visit_schedule=VisitSchedule(anchor_day=1, visits=[]),
        activities=[
            ParsedActivity(activity_id="ACT-1", name="Laboratory Sample Collection", biomedical_concept_ids=["BC-1"]),
            ParsedActivity(activity_id="ACT-2", name="Laboratory Sample Collection", biomedical_concept_ids=["BC-2"]),
            ParsedActivity(
                activity_id="ACT-3",
                name="Lesion RECIST",
                biomedical_concept_ids=["BC-3"],
            ),
        ],
        biomedical_concepts=[
            ParsedBiomedicalConcept(
                bc_id="BC-1",
                name="N-terminal pro-B-type natriuretic peptide",
                proposed_test_code="BNPPRONT",
                target_sdtm_domain="LB",
                specimen="Serum",
                protocol_unit="pg/mL",
                is_placeholder_code=True,
            ),
            ParsedBiomedicalConcept(
                bc_id="BC-2",
                name="Generic Shared Analyte",
                proposed_test_code="SHARED1",
                target_sdtm_domain="LB",
                specimen="Serum",
                protocol_unit="mg/L",
            ),
            ParsedBiomedicalConcept(bc_id="BC-3", name="RECIST lesion", target_sdtm_domain="TR"),
            ParsedBiomedicalConcept(bc_id="BC-ORPHAN", name="Orphan Concept"),
        ],
    )

    af = match_activities_to_forms(proto, lib, config=cfg)
    assert af.forms_to_activities["LBC"] == ["ACT-1", "ACT-2"]
    assert set(af.activities_to_forms["ACT-3"]) == {"RCTL", "RCNT"}

    bc_results = {r.query_id: r for r in match_biomedical_concepts(proto, lib, config=cfg)}
    assert bc_results["BC-1"].library_item_id == "BC-BMK-NTPROBNP"
    assert bc_results["BC-1"].classification == "Reused with modification"
    assert bc_results["BC-1"].cross_ta_warning is True
    assert bc_results["BC-2"].library_item_id == "BC-FREE-SHARED"
    assert bc_results["BC-2"].classification == "Reused"
    assert bc_results["BC-2"].cross_ta_warning is False
    assert bc_results["BC-ORPHAN"].library_item_id == "BC-ORPHAN-DTA"
    assert bc_results["BC-ORPHAN"].classification == "Reused"
    assert bc_results["BC-ORPHAN"].cross_ta_warning is True
    assert bc_results["BC-ORPHAN"].needs_reconciler is True
    assert bc_results["BC-ORPHAN"].library_level == "Unknown"
    assert "level=Unknown" in bc_results["BC-ORPHAN"].rationale
    assert "library level 'Unknown'" in bc_results["BC-ORPHAN"].rationale


def test_bm25_smooth_tf_monotonicity_duplicates_and_empty_edge_cases(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    with pytest.raises(ValueError, match="k1"):
        BM25Index([], k1=-1.0)
    with pytest.raises(ValueError, match="b "):
        BM25Index([], b=1.5)
    with pytest.raises(ValueError, match="b "):
        BM25Index([], b=-0.1)
    assert BM25Index([]).score_all(["a"]) == []
    assert BM25Index([[], []]).score_all(["a"]) == [0.0, 0.0]
    assert BM25Index([["vital", "signs"]]).score_all([]) == [0.0]

    # Single-doc corpus stays smooth in (0, 1).
    single = BM25Index([["alpha", "beta"]]).score_all(["alpha"])
    assert 0.0 < single[0] < 1.0

    # Duplicate query tokens do not inflate scores.
    bm_dup = BM25Index([["alpha", "beta"], ["gamma", "delta"]])
    assert bm_dup.score_all(["alpha"]) == bm_dup.score_all(["alpha", "alpha", "alpha"])

    # Higher term frequency strictly outranks tf=1 (no min(1.0) clamp).
    bm_tf = BM25Index([["alpha", "beta"], ["alpha", "alpha", "beta"], ["gamma", "delta"]])
    tf_scores = bm_tf.score_all(["alpha"])
    assert tf_scores[1] > tf_scores[0]
    assert tf_scores[1] < 1.0

    # Single common word overlap on a short doc with unseen query terms stays well below T_MODIFY.
    bm = BM25Index(
        [
            ["joint", "assessment"],
            ["vital", "signs", "blood", "pressure"],
            ["adverse", "event", "assessment"],
        ]
    )
    scores = bm.score_all(["thrombotic", "microangiopathy", "assessment"])
    assert scores[0] < 0.45

    empty_res = HybridMatcher([], config=cfg).match(
        MatchQuery(query_id="E1", label="", entity_type="form"),
        resolve_ta_boost(None, config=cfg),
    )
    assert empty_res.classification == "New"
    assert empty_res.score == 0.0
    assert empty_res.library_item_id is None
    assert empty_res.library_candidate is True
    assert empty_res.model_dump()["review_status"] == "Needs review"


@pytest.mark.skipif(not (LIB_DIR.is_dir() and PROTO_DIR.is_dir()), reason="data/ps03 not present locally")
def test_real_ps03_matching_smoke(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    lib = load_library(LIB_DIR, config=cfg)

    by_study = {}
    for fp in sorted(PROTO_DIR.glob("*USDM*.json")):
        proto = parse_usdm_file(fp, base_dir=PROTO_DIR, config=cfg)
        by_study[(proto.study_id, proto.version_id)] = (
            match_activities_to_forms(proto, lib, config=cfg),
            {r.query_id: r for r in match_biomedical_concepts(proto, lib, config=cfg)},
        )

    assert len(by_study) == 7

    for af, bcs in by_study.values():
        for res in [*af.activity_results, *bcs.values()]:
            for cand in res.top_candidates:
                assert not (cand.lexical_score == 0.0 and cand.embedding_score is None and cand.ta_boost > 0.0)
                assert not (cand.raw_score == 1.0 and cand.ta_boost > 0.0)

    brca_af, brca_bcs = by_study[("BRCA-304", "1.0")]
    assert brca_af.ta_boost.rlt_gated_in is False
    assert "Radioligand Therapies" not in brca_af.ta_boost.boosted_levels
    brca_acts = {r.query_id: r for r in brca_af.activity_results}
    assert brca_acts["ACT-01"].library_item_id == "IC"
    assert brca_acts["ACT-05"].library_item_id == "MH"
    assert brca_acts["ACT-23"].top_candidates[0].library_id == "DOSIM"
    assert brca_bcs["BC-01"].raw_score == 0.0
    assert brca_bcs["BC-01"].ta_boost == 0.0
    assert brca_bcs["BC-01"].needs_reconciler is False

    pros_af, pros_bcs = by_study[("PROS-302", "1.0")]
    assert pros_af.ta_boost.rlt_gated_in is True
    assert "Radioligand Therapies" in pros_af.ta_boost.boosted_levels
    pros_acts = {r.query_id: r for r in pros_af.activity_results}
    assert pros_acts["ACT-01"].library_item_id == "IC"
    assert pros_acts["ACT-03"].library_item_id == "RANDZ"
    assert pros_bcs["BC-22"].classification != "Reused"
    assert pros_bcs["BC-25"].classification == "New"

    sma_af, sma_bcs = by_study[("SMA-201", "1.0")]
    assert "Immunology" not in sma_af.ta_boost.boosted_levels
    sma_acts = {r.query_id: r for r in sma_af.activity_results}
    assert sma_acts["ACT-11"].top_candidates[0].library_id == "VS"
    assert sma_bcs["BC-28"].classification == "New"

    mal_af, _ = by_study[("MAL-203", "1.0")]
    assert mal_af.ta_boost.unmapped_ta is True
    mal_act_map = {r.query_id: r for r in mal_af.activity_results}
    assert mal_act_map["ACT-27"].library_item_id == "BLED"
    assert mal_act_map["ACT-27"].cross_ta_warning is True

    card_af, card_bcs = by_study[("CARD-501", "1.0")]
    card_acts = {r.query_id: r for r in card_af.activity_results}
    assert card_acts["ACT-01"].library_item_id == "IC"
    assert card_acts["ACT-03"].library_item_id == "RANDZ"
    assert card_acts["ACT-05"].library_item_id == "MH"
    assert card_acts["ACT-27"].top_candidates[0].library_id == "PGAS"
    assert card_bcs["BC-13"].library_item_id == "BC-BMK-NTPROBNP"
    assert card_bcs["BC-13"].classification == "Reused with modification"
    assert card_bcs["BC-13"].cross_ta_warning is True
    assert card_bcs["BC-14"].library_item_id == "BC-BMK-TROPHS"
    assert card_bcs["BC-14"].classification == "Reused with modification"
    assert card_bcs["BC-14"].cross_ta_warning is True
    assert card_bcs["BC-26"].library_item_id == "BC-LB-UCREAT"
    assert card_bcs["BC-29"].classification == "Reused with modification"

    diab_af, diab_bcs = by_study[("DIAB-401", "1.0")]
    diab_acts = {r.query_id: r for r in diab_af.activity_results}
    assert diab_acts["ACT-18"].top_candidates[0].library_id == "LOCL"
    assert diab_acts["ACT-28"].classification == "New"
    assert diab_bcs["BC-11"].classification == "Reused with modification"
    assert any(
        (d.field, d.protocol_value, d.library_value) == ("proposed_test_code", "GLUC", "GLUF")
        for d in diab_bcs["BC-11"].diff_from_library
    )
    assert diab_bcs["BC-30"].library_item_id == "BC-LB-UCREAT"
