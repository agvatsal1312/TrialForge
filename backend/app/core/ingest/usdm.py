"""Deterministic CDISC USDM v4 JSON parser and canonical VisitSchedule model."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.config import TrialForgeConfig, get_config
from app.core.normalize.text import (
    extract_code_decode,
    has_placeholder_code_recursive,
    is_placeholder_code,
    strip_html,
)
from app.core.security import SecurityError, assert_safe_path
from app.db.database import _WRITE_LOCK, connect

DataSourceKind = Literal["edc", "external", "hybrid"]
VisitType = Literal["Scheduled", "Repeating", "Event-driven", "Unscheduled", "Log"]

_BYTES_PER_MB = 1024 * 1024
_ISO_DAYS_RE = re.compile(r"^P(?:(\d+)W)?(?:(\d+)D)?$")
_DAY_LABEL_RE = re.compile(r"\bDay\s+(-?\d+)\b", re.IGNORECASE)
_SUBDAY_WINDOW_RE = re.compile(r"(±|\+/-)\s*\d+\s*(?:h|hr|hrs|hour|hours|min|mins|minutes)\b", re.IGNORECASE)
_OVERRIDE_WINDOW_RE = re.compile(
    r"\((?!(?:and|then)\s)([A-Za-z][^)]*(?:±|\+/-)\s*\d+\s*"
    r"(?:d|day|days|w|week|weeks|h|hr|hrs|hour|hours|min|mins|minutes))\)",
    re.IGNORECASE,
)
_AGE_NOTE_RE = re.compile(r"\b\d+\s*(?:month|months|week|weeks|year|years)\s+of\s+age\b", re.IGNORECASE)
_ARM_PREFIX_RE = re.compile(r"^([A-Za-z0-9\-]+)\s+arm\s*[–—-]", re.IGNORECASE)
_MULTI_DAY_LIST_RE = re.compile(r"\band\s+Day\s+\d+", re.IGNORECASE)
_SECTION_NUM_RE = re.compile(r"^(?:Section|Sec\.?|Appendix)?\s*(\d+(?:\.\d+)*)\b", re.IGNORECASE)
_EXTERNAL_HINT_RE = re.compile(
    r"\b(external|central\s+(?:lab|laboratory|imaging|reader|over-read|dosimetry)|"
    r"core\s+(?:echo|echocardiography|lab|laboratory)|irt|bicr|cgm\s+vendor|"
    r"regional\s+reference|genotyping\s+lab|immunology\s+lab|vector\s+shedding|"
    r"clinical\s+events\s+committee|reviewed\s+centrally)\b",
    re.IGNORECASE,
)
_EDC_HINT_RE = re.compile(r"\b(edc|site)\b", re.IGNORECASE)
_NON_ALNUM_RE = re.compile(r"[^A-Za-z0-9]+")


class Visit(BaseModel):
    folder_oid: str
    encounter_id: str
    label: str
    visit_type: VisitType
    target_day: int | None = None
    nominal_week: int | None = None
    window_before_days: int | None = None
    window_after_days: int | None = None
    timing_type: str | None = None
    timing_text: str | None = None
    value_label: str | None = None
    sub_day_window: str | None = None
    age_note: str | None = None
    activity_window_override: str | None = None
    arm_qualifier: str | None = None
    epoch_id: str | None = None
    activity_ids: list[str] = Field(default_factory=list)
    day_mismatch_warning: str | None = None


class VisitSchedule(BaseModel):
    anchor_day: int | None = None
    visits: list[Visit] = Field(default_factory=list)


class ParsedActivity(BaseModel):
    activity_id: str
    name: str
    category: str | None = None
    data_source: str | None = None
    data_source_kind: DataSourceKind = "edc"
    m11_section: str | None = None
    biomedical_concept_ids: list[str] = Field(default_factory=list)
    raw: dict[str, Any] = Field(default_factory=dict)


class ParsedBiomedicalConcept(BaseModel):
    bc_id: str
    name: str
    proposed_test_code: str | None = None
    protocol_unit: str | None = None
    target_sdtm_domain: str | None = None
    specimen: str | None = None
    panel: str | None = None
    is_placeholder_code: bool = False
    raw: dict[str, Any] = Field(default_factory=dict)


class ParsedNarrativeSection(BaseModel):
    section_id: str
    text_html_raw: str
    text_plain: str


class ParsedProtocol(BaseModel):
    study_id: str
    version_id: str
    title: str | None = None
    phase: str | None = None
    therapeutic_area: str | None = None
    blinding_schema: str | None = None
    input_mode: Literal["A", "B", "C"] = "B"
    visit_schedule: VisitSchedule
    activities: list[ParsedActivity] = Field(default_factory=list)
    biomedical_concepts: list[ParsedBiomedicalConcept] = Field(default_factory=list)
    narrative_sections: list[ParsedNarrativeSection] = Field(default_factory=list)
    entities: list[tuple[str, str, str | None, dict[str, Any], bool]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def _ext_map(obj: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for ext in obj.get("extensionAttributes") or []:
        url = ext.get("url") or ""
        key = url.rsplit("/", 1)[-1]
        if key and "valueString" in ext and ext["valueString"] is not None:
            out[key] = str(ext["valueString"])
    return out


def _parse_iso_days(value: str | None, warnings: list[str] | None = None, context: str = "") -> int | None:
    if not value:
        return None
    stripped = value.strip()
    match = _ISO_DAYS_RE.match(stripped)
    if not match or not (match.group(1) or match.group(2)):
        if warnings is not None:
            prefix = f"{context}: " if context else ""
            warnings.append(f"{prefix}Unrecognized ISO day duration {stripped!r}; left unspecified.")
        return None
    weeks = int(match.group(1) or 0)
    days = int(match.group(2) or 0)
    return weeks * 7 + days


def _safe_int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value.strip())
    except ValueError:
        return None


def classify_data_source(raw: str | None) -> DataSourceKind:
    """Classify an activity dataSource string as pure EDC, pure external, or hybrid."""
    if not raw or not raw.strip():
        return "edc"
    has_ext = bool(_EXTERNAL_HINT_RE.search(raw))
    has_edc = bool(_EDC_HINT_RE.search(raw))
    if has_ext and has_edc:
        return "hybrid"
    if has_ext:
        return "external"
    return "edc"


def _classify_visit_type(label: str, timing_text: str | None, target_day: int | None) -> VisitType:
    low = f"{label} {timing_text or ''}".lower()
    if "unscheduled" in low or "early termination" in low or "(et)" in low:
        return "Unscheduled"
    if (
        "then every" in low
        or re.search(r"\bevery\s+\d+\s*(?:day|days|week|weeks|month|months|year|years)\b", low)
        or "visits " in label.lower()
        or _MULTI_DAY_LIST_RE.search(timing_text or "")
    ):
        return "Repeating"
    if target_day is None:
        return "Event-driven"
    return "Scheduled"


def derive_folder_oid(
    label: str,
    target_day: int | None,
    visit_type: VisitType,
    used_oids: set[str],
    encounter_id: str,
) -> str:
    """Deterministically derive a short unique FolderOID from visit metadata."""
    low = label.lower()
    if "screening" in low and target_day == 0:
        base = "D0"
    elif "screening" in low:
        base = "SCR"
    elif "early termination" in low or "(et)" in low:
        base = "ET"
    elif "end of treatment" in low or "(eot)" in low:
        base = "EOT"
    elif "end-of-study" in low or "(eos)" in low:
        base = "EOS"
    elif visit_type == "Unscheduled":
        base = "UNSCH"
    elif "long-term follow-up" in low:
        base = "LTFU"
    elif "safety follow-up" in low:
        base = "SFU"
    elif "post-dose" in low and target_day == 0:
        base = "D0PD"
    elif m_v := re.search(r"\bVisits?\s+(\d+[A-Za-z]?)\b", label, re.IGNORECASE):
        base = f"V{m_v.group(1).upper()}"
    elif arm := _ARM_PREFIX_RE.match(label):
        token = _NON_ALNUM_RE.sub("", arm.group(1)).upper()[:4]
        base = f"{token}Q" if visit_type == "Repeating" else token
    elif target_day is not None:
        base = f"D{target_day}" if target_day >= 0 else f"DM{abs(target_day)}"
    else:
        base = _NON_ALNUM_RE.sub("", encounter_id).upper()[:8] or "VISIT"

    candidate = base
    suffix = 2
    while candidate in used_oids:
        candidate = f"{base}_{suffix}"
        suffix += 1
    used_oids.add(candidate)
    return candidate


def _extract_anchor_day(timings: list[dict[str, Any]], warnings: list[str]) -> int | None:
    for timing in timings:
        if extract_code_decode(timing.get("type")) == "Fixed Reference":
            m = _DAY_LABEL_RE.search(str(timing.get("valueLabel") or ""))
            if m:
                day = int(m.group(1))
                if day in (0, 1):
                    return day
                warnings.append(f"Unexpected Fixed Reference anchor_day={day}; expected 0 or 1.")
                return None
    return None


def _build_visit_schedule(sd: dict[str, Any], warnings: list[str]) -> VisitSchedule:
    schedules = sd.get("scheduleTimelines") or []
    if len(schedules) > 1:
        warnings.append(f"Found {len(schedules)} scheduleTimelines; using scheduleTimelines[0].")
    st = schedules[0] if schedules else {}
    timings = st.get("timings") or []
    instances = st.get("instances") or []
    tmap = {t["id"]: t for t in timings if isinstance(t, dict) and t.get("id")}
    tmap_by_inst = {
        t["relativeFromScheduledInstanceId"]: t
        for t in timings
        if isinstance(t, dict) and t.get("relativeFromScheduledInstanceId")
    }

    inst_by_enc: dict[str, dict[str, Any]] = {}
    activities_by_enc: dict[str, list[str]] = {}
    for inst in instances:
        if not isinstance(inst, dict) or not inst.get("encounterId"):
            continue
        enc_key = inst["encounterId"]
        inst_by_enc.setdefault(enc_key, inst)
        merged = activities_by_enc.setdefault(enc_key, [])
        for aid in inst.get("activityIds") or []:
            if aid not in merged:
                merged.append(aid)

    anchor_day = _extract_anchor_day(timings, warnings)
    if anchor_day is None:
        warnings.append("Could not determine anchor_day from Fixed Reference timing.")

    used_oids: set[str] = set()
    visits: list[Visit] = []
    for enc in sd.get("encounters") or []:
        enc_id = enc.get("id", "")
        label = str(enc.get("label") or enc.get("name") or enc_id)
        desc = str(enc.get("description") or "").strip() or None
        exts = _ext_map(enc)
        target_day = _safe_int(exts.get("nominalStudyDay"))
        nominal_week = _safe_int(exts.get("nominalStudyWeek"))

        inst = inst_by_enc.get(enc_id, {})
        timing = tmap.get(enc.get("scheduledAtId")) or tmap_by_inst.get(inst.get("id"))
        timing_type = extract_code_decode(timing.get("type")) if timing else None
        value_label = timing.get("valueLabel") if timing else None
        window_label = timing.get("windowLabel") if timing else None
        timing_text = str(window_label or desc or "").strip() or None

        win_before = _parse_iso_days(timing.get("windowLower"), warnings, enc_id) if timing else None
        win_after = _parse_iso_days(timing.get("windowUpper"), warnings, enc_id) if timing else None

        day_warning: str | None = None
        if target_day is not None and value_label:
            m_lbl = _DAY_LABEL_RE.search(str(value_label))
            if m_lbl and int(m_lbl.group(1)) != target_day:
                day_warning = (
                    f"{enc_id}: nominalStudyDay={target_day} differs from valueLabel={value_label!r}"
                )
                warnings.append(day_warning)

        if target_day is None and timing is None and not desc:
            warnings.append(f"{enc_id}: no timing or nominalStudyDay specified; left unspecified.")

        sub_day_match = _SUBDAY_WINDOW_RE.search(timing_text or "")
        override_match = _OVERRIDE_WINDOW_RE.search(timing_text or "")
        age_match = _AGE_NOTE_RE.search(f"{label} {timing_text or ''}")
        arm_match = _ARM_PREFIX_RE.match(label)

        visit_type = _classify_visit_type(label, timing_text, target_day)
        folder_oid = derive_folder_oid(label, target_day, visit_type, used_oids, enc_id)

        visits.append(
            Visit(
                folder_oid=folder_oid,
                encounter_id=enc_id,
                label=label,
                visit_type=visit_type,
                target_day=target_day,
                nominal_week=nominal_week,
                window_before_days=win_before,
                window_after_days=win_after,
                timing_type=timing_type,
                timing_text=timing_text,
                value_label=value_label,
                sub_day_window=sub_day_match.group(0) if sub_day_match else None,
                age_note=age_match.group(0) if age_match else None,
                activity_window_override=override_match.group(1) if override_match else None,
                arm_qualifier=arm_match.group(1) if arm_match else None,
                epoch_id=inst.get("epochId"),
                activity_ids=activities_by_enc.get(enc_id, []),
                day_mismatch_warning=day_warning,
            )
        )

    return VisitSchedule(anchor_day=anchor_day, visits=visits)


def parse_usdm_dict(
    doc: dict[str, Any],
    *,
    config: TrialForgeConfig | None = None,
    input_mode: Literal["A", "B", "C"] = "B",
) -> ParsedProtocol:
    """Parse a USDM v4 protocol JSON dictionary into canonical models."""
    cfg = config or get_config()
    placeholders = set(cfg.normalization.placeholder_codes)
    warnings: list[str] = []

    study = doc.get("study")
    if not isinstance(study, dict):
        raise ValueError("USDM JSON missing study object")
    versions = study.get("versions")
    if not isinstance(versions, list) or not versions or not isinstance(versions[0], dict):
        raise ValueError("USDM JSON missing study.versions[0]")
    ver = versions[0]
    designs = ver.get("studyDesigns")
    if not isinstance(designs, list) or not designs or not isinstance(designs[0], dict):
        raise ValueError("USDM JSON missing study.versions[0].studyDesigns[0]")
    sd = designs[0]

    identifiers = ver.get("studyIdentifiers") or []
    first_ident = identifiers[0] if identifiers and isinstance(identifiers[0], dict) else {}
    study_id = str(first_ident.get("text") or study.get("name") or "UNKNOWN")
    version_id = str(ver.get("versionIdentifier") or "1.0")
    titles = ver.get("titles") or []
    raw_title = titles[0].get("text") if titles and isinstance(titles[0], dict) else None
    title = str(raw_title) if raw_title is not None else None
    phase = extract_code_decode(sd.get("studyPhase"))
    tas = [extract_code_decode(t) for t in sd.get("therapeuticAreas") or []]
    therapeutic_area = next((t for t in tas if t), None)
    blinding_schema = extract_code_decode(sd.get("blindingSchema"))

    visit_schedule = _build_visit_schedule(sd, warnings)

    activities: list[ParsedActivity] = []
    entities: list[tuple[str, str, str | None, dict[str, Any], bool]] = []
    seen_entities: set[tuple[str, str]] = set()

    def add_entity(
        entity_type: str, entity_id: str, m11_section: str | None, data: dict[str, Any], is_ph: bool
    ) -> None:
        key = (entity_type, entity_id)
        if key in seen_entities:
            warnings.append(f"Duplicate entity ({entity_type}, {entity_id}); keeping first.")
            return
        seen_entities.add(key)
        entities.append((entity_type, entity_id, m11_section, data, is_ph))

    for enc in sd.get("encounters") or []:
        eid = enc.get("id", "")
        add_entity("encounter", eid, "1.3", enc, is_placeholder_code(enc.get("type"), placeholders))

    schedules = sd.get("scheduleTimelines") or []
    if schedules and isinstance(schedules[0], dict):
        for timing in schedules[0].get("timings") or []:
            if isinstance(timing, dict) and timing.get("id"):
                add_entity("timing", timing["id"], "1.3", timing, has_placeholder_code_recursive(timing, placeholders))
        for inst in schedules[0].get("instances") or []:
            if isinstance(inst, dict) and inst.get("id"):
                add_entity(
                    "scheduled_instance",
                    inst["id"],
                    "1.3",
                    inst,
                    has_placeholder_code_recursive(inst, placeholders),
                )

    for act in sd.get("activities") or []:
        aid = act.get("id", "")
        exts = _ext_map(act)
        ds_raw = exts.get("dataSource")
        ds_kind = classify_data_source(ds_raw)
        is_ph = has_placeholder_code_recursive(act, placeholders)
        activities.append(
            ParsedActivity(
                activity_id=aid,
                name=str(act.get("label") or act.get("name") or aid),
                category=exts.get("category"),
                data_source=ds_raw,
                data_source_kind=ds_kind,
                m11_section=exts.get("m11Section"),
                biomedical_concept_ids=list(act.get("biomedicalConceptIds") or []),
                raw=act,
            )
        )
        add_entity("activity", aid, exts.get("m11Section"), act, is_ph)

    bcs: list[ParsedBiomedicalConcept] = []
    for bc in ver.get("biomedicalConcepts") or []:
        bid = bc.get("id", "")
        exts = _ext_map(bc)
        is_ph = is_placeholder_code(bc.get("code"), placeholders)
        bcs.append(
            ParsedBiomedicalConcept(
                bc_id=bid,
                name=str(bc.get("label") or bc.get("name") or bid),
                proposed_test_code=exts.get("proposedTestCode"),
                protocol_unit=exts.get("protocolUnit"),
                target_sdtm_domain=exts.get("targetSdtmDomain"),
                specimen=exts.get("specimen"),
                panel=exts.get("panel"),
                is_placeholder_code=is_ph,
                raw=bc,
            )
        )
        add_entity("biomedical_concept", bid, None, bc, is_ph)

    for ec in sd.get("eligibilityCriteria") or []:
        is_ph = is_placeholder_code(ec.get("category"), placeholders)
        add_entity("eligibility_criterion", ec.get("id", ""), "5.1", ec, is_ph)

    for item in ver.get("eligibilityCriterionItems") or []:
        if isinstance(item, dict) and item.get("id"):
            add_entity("eligibility_criterion_item", item["id"], "5.1", item, False)

    for cond in ver.get("conditions") or []:
        add_entity("condition", cond.get("id", ""), None, cond, False)

    for amd in ver.get("amendments") or []:
        is_ph = has_placeholder_code_recursive(amd, placeholders)
        add_entity("amendment", amd.get("id", ""), "Amendment Details", amd, is_ph)

    for obj in sd.get("objectives") or []:
        if obj.get("id"):
            add_entity("objective", obj["id"], "3.1", obj, is_placeholder_code(obj.get("level"), placeholders))
        for ep in obj.get("endpoints") or []:
            ep_ph = is_placeholder_code(ep.get("level"), placeholders)
            add_entity("endpoint", ep.get("id", ""), "3.1", ep, ep_ph)

    for collection_key, entity_type, section in (
        ("arms", "arm", "4.1"),
        ("epochs", "epoch", "4.1"),
        ("elements", "element", "4.1"),
        ("studyCells", "study_cell", "4.1"),
        ("estimands", "estimand", "3.1"),
        ("analysisPopulations", "analysis_population", "10.2"),
        ("indications", "indication", "2.1"),
    ):
        for item in sd.get(collection_key) or []:
            if isinstance(item, dict) and item.get("id"):
                add_entity(entity_type, item["id"], section, item, has_placeholder_code_recursive(item, placeholders))

    for collection_key, entity_type in (
        ("studyInterventions", "study_intervention"),
        ("administrableProducts", "administrable_product"),
        ("organizations", "organization"),
        ("roles", "role"),
        ("abbreviations", "abbreviation"),
    ):
        for item in ver.get(collection_key) or []:
            if isinstance(item, dict) and item.get("id"):
                add_entity(entity_type, item["id"], None, item, has_placeholder_code_recursive(item, placeholders))

    narrative_sections: list[ParsedNarrativeSection] = []
    seen_sections: set[str] = set()
    for nci in ver.get("narrativeContentItems") or []:
        raw_name = str(nci.get("name") or nci.get("id") or "")
        m_sec = _SECTION_NUM_RE.match(raw_name.strip())
        section_id = m_sec.group(1) if m_sec else str(nci.get("id") or raw_name)
        if section_id in seen_sections:
            fallback_id = str(nci.get("id") or raw_name)
            warnings.append(f"Section ID collision for {section_id!r}; storing duplicate under {fallback_id!r}.")
            section_id = fallback_id
        seen_sections.add(section_id)
        raw_html = str(nci.get("text") or "")
        narrative_sections.append(
            ParsedNarrativeSection(
                section_id=section_id,
                text_html_raw=raw_html,
                text_plain=strip_html(raw_html),
            )
        )

    if input_mode == "B":
        warnings.append("No .docx uploaded — §9.2 reporting table and SoA footnotes unavailable.")

    add_entity(
        "visit_schedule",
        "canonical",
        "1.3",
        {"visit_schedule": visit_schedule.model_dump(mode="json"), "warnings": warnings},
        False,
    )

    return ParsedProtocol(
        study_id=study_id,
        version_id=version_id,
        title=title,
        phase=phase,
        therapeutic_area=therapeutic_area,
        blinding_schema=blinding_schema,
        input_mode=input_mode,
        visit_schedule=visit_schedule,
        activities=activities,
        biomedical_concepts=bcs,
        narrative_sections=narrative_sections,
        entities=entities,
        warnings=warnings,
    )


def parse_usdm_file(
    json_path: Path | str,
    *,
    base_dir: Path | None = None,
    config: TrialForgeConfig | None = None,
    input_mode: Literal["A", "B", "C"] = "B",
) -> ParsedProtocol:
    """Safely read and parse a USDM v4 JSON file from disk."""
    cfg = config or get_config()
    path = Path(json_path)
    assert_safe_path(path, base_dir=base_dir)

    effective_base = base_dir.resolve() if base_dir is not None else Path.cwd().resolve()
    target = (effective_base / path).resolve() if not path.is_absolute() else path.resolve()
    assert_safe_path(target, base_dir=effective_base)

    allowed_exts = {e.lower() for e in cfg.uploads.allowed_extensions}
    for candidate in (path, target):
        if candidate.suffix.lower() not in allowed_exts or candidate.suffix.lower() != ".json":
            raise SecurityError(f"Unsupported USDM file extension {candidate.suffix!r}")
    if not target.is_file():
        raise FileNotFoundError(f"USDM JSON file not found: {path.name}")
    max_bytes = cfg.uploads.max_json_mb * _BYTES_PER_MB
    with target.open("rb") as fh:
        raw = fh.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise SecurityError(f"USDM JSON exceeds {cfg.uploads.max_json_mb} MB limit")

    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError(f"Invalid USDM JSON file {path.name}: {exc}") from exc

    if not isinstance(doc, dict):
        raise ValueError(f"USDM JSON root must be an object: {path.name}")
    return parse_usdm_dict(doc, config=cfg, input_mode=input_mode)


def persist_parsed_protocol(db_path: Path, parsed: ParsedProtocol) -> None:
    """Persist a parsed protocol into studies, protocol_versions, protocol_entities, and narrative_sections."""
    with _WRITE_LOCK:
        conn = connect(db_path)
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                INSERT INTO studies (study_id, title, phase, therapeutic_area, blinding_schema, anchor_day)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(study_id) DO UPDATE SET
                    title = COALESCE(studies.title, excluded.title),
                    phase = COALESCE(studies.phase, excluded.phase),
                    therapeutic_area = COALESCE(studies.therapeutic_area, excluded.therapeutic_area),
                    blinding_schema = COALESCE(studies.blinding_schema, excluded.blinding_schema),
                    anchor_day = COALESCE(studies.anchor_day, excluded.anchor_day)
                """,
                (
                    parsed.study_id,
                    parsed.title,
                    parsed.phase,
                    parsed.therapeutic_area,
                    parsed.blinding_schema,
                    parsed.visit_schedule.anchor_day,
                ),
            )
            conn.execute(
                """
                INSERT INTO protocol_versions (study_id, version_id, input_mode)
                VALUES (?, ?, ?)
                ON CONFLICT(study_id, version_id) DO UPDATE SET
                    input_mode = CASE
                        WHEN protocol_versions.input_mode = 'A' THEN 'A'
                        ELSE excluded.input_mode
                    END
                """,
                (parsed.study_id, parsed.version_id, parsed.input_mode),
            )
            for entity_type, entity_id, m11_section, data, is_ph in parsed.entities:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO protocol_entities
                        (study_id, version_id, entity_type, entity_id, m11_section, data_json, is_placeholder_code)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        parsed.study_id,
                        parsed.version_id,
                        entity_type,
                        entity_id,
                        m11_section,
                        json.dumps(data, ensure_ascii=False),
                        int(is_ph),
                    ),
                )
            for sec in parsed.narrative_sections:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO narrative_sections
                        (study_id, version_id, section_id, source, text_plain, text_html_raw)
                    VALUES (?, ?, ?, 'usdm', ?, ?)
                    """,
                    (parsed.study_id, parsed.version_id, sec.section_id, sec.text_plain, sec.text_html_raw),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
