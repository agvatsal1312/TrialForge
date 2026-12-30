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
    is_placeholder_code,
    strip_html,
)
from app.core.security import assert_safe_path
from app.db.database import _WRITE_LOCK, connect

DataSourceKind = Literal["edc", "external", "hybrid"]
VisitType = Literal["Scheduled", "Repeating", "Event-driven", "Unscheduled", "Log"]

_ISO_DAYS_RE = re.compile(r"^P(?:(\d+)W)?(?:(\d+)D)?$")
_DAY_LABEL_RE = re.compile(r"\bDay\s+(-?\d+)\b", re.IGNORECASE)
_SUBDAY_WINDOW_RE = re.compile(r"(±|\+/-)\s*\d+\s*(?:h|hr|hrs|hour|hours|min|mins|minutes)\b", re.IGNORECASE)
_OVERRIDE_WINDOW_RE = re.compile(r"\(([A-Za-z][^)]*(?:±|\+/-)\s*\d+\s*(?:d|day|days|w|week|weeks|h|hr|hours))\)", re.I)
_AGE_NOTE_RE = re.compile(r"\b\d+\s*(?:month|months|week|weeks|year|years)\s+of\s+age\b", re.IGNORECASE)
_ARM_PREFIX_RE = re.compile(r"^([A-Za-z0-9\-]+)\s+arm\s*[–—-]", re.IGNORECASE)
_SECTION_NUM_RE = re.compile(r"(\d+(?:\.\d+)*)")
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


def _parse_iso_days(value: str | None) -> int | None:
    if not value:
        return None
    match = _ISO_DAYS_RE.match(value.strip())
    if not match:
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
    if "unscheduled" in low:
        return "Unscheduled"
    if "every " in low or "then every" in low or "visits " in label.lower():
        return "Repeating"
    if target_day is None and any(
        tok in low for tok in ("early termination", "(et)", "end of treatment", "(eot)", "end-of-study", "(eos)",
                               "safety follow-up", "long-term follow-up")
    ):
        return "Event-driven"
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
    elif m_v := re.search(r"\bVisit\s+(\d+[A-Za-z]?)\b", label, re.IGNORECASE):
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


def _extract_anchor_day(timings: list[dict[str, Any]]) -> int | None:
    for timing in timings:
        if extract_code_decode(timing.get("type")) == "Fixed Reference":
            m = _DAY_LABEL_RE.search(str(timing.get("valueLabel") or ""))
            if m:
                return int(m.group(1))
    return None


def _build_visit_schedule(sd: dict[str, Any], warnings: list[str]) -> VisitSchedule:
    schedules = sd.get("scheduleTimelines") or []
    if len(schedules) > 1:
        warnings.append(f"Found {len(schedules)} scheduleTimelines; using scheduleTimelines[0].")
    st = schedules[0] if schedules else {}
    timings = st.get("timings") or []
    instances = st.get("instances") or []
    tmap = {t["id"]: t for t in timings if isinstance(t, dict) and t.get("id")}
    imap_by_enc: dict[str, dict[str, Any]] = {}
    for inst in instances:
        if isinstance(inst, dict) and inst.get("encounterId"):
            imap_by_enc[inst["encounterId"]] = inst

    anchor_day = _extract_anchor_day(timings)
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

        timing = tmap.get(enc.get("scheduledAtId"))
        timing_type = extract_code_decode(timing.get("type")) if timing else None
        value_label = timing.get("valueLabel") if timing else None
        window_label = timing.get("windowLabel") if timing else None
        timing_text = str(window_label or desc or "").strip() or None

        win_before = _parse_iso_days(timing.get("windowLower")) if timing else None
        win_after = _parse_iso_days(timing.get("windowUpper")) if timing else None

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

        inst = imap_by_enc.get(enc_id, {})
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
                activity_ids=list(inst.get("activityIds") or []),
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

    study = doc.get("study") or {}
    versions = study.get("versions") or []
    if not versions:
        raise ValueError("USDM JSON missing study.versions[0]")
    ver = versions[0]
    designs = ver.get("studyDesigns") or []
    if not designs:
        raise ValueError("USDM JSON missing study.versions[0].studyDesigns[0]")
    sd = designs[0]

    identifiers = ver.get("studyIdentifiers") or []
    study_id = str((identifiers[0] or {}).get("text") if identifiers else study.get("name") or "UNKNOWN")
    version_id = str(ver.get("versionIdentifier") or "1.0")
    titles = ver.get("titles") or []
    title = str((titles[0] or {}).get("text")) if titles else None
    phase = extract_code_decode(sd.get("studyPhase"))
    tas = [extract_code_decode(t) for t in sd.get("therapeuticAreas") or []]
    therapeutic_area = next((t for t in tas if t), None)
    blinding_schema = extract_code_decode(sd.get("blindingSchema"))

    visit_schedule = _build_visit_schedule(sd, warnings)

    activities: list[ParsedActivity] = []
    entities: list[tuple[str, str, str | None, dict[str, Any], bool]] = []

    for enc in sd.get("encounters") or []:
        eid = enc.get("id", "")
        is_ph = is_placeholder_code(enc.get("type"), placeholders)
        entities.append(("encounter", eid, "1.3", enc, is_ph))

    for act in sd.get("activities") or []:
        aid = act.get("id", "")
        exts = _ext_map(act)
        ds_raw = exts.get("dataSource")
        ds_kind = classify_data_source(ds_raw)
        is_ph = any(is_placeholder_code(v, placeholders) for v in act.values() if isinstance(v, dict))
        parsed_act = ParsedActivity(
            activity_id=aid,
            name=str(act.get("label") or act.get("name") or aid),
            category=exts.get("category"),
            data_source=ds_raw,
            data_source_kind=ds_kind,
            m11_section=exts.get("m11Section"),
            biomedical_concept_ids=list(act.get("biomedicalConceptIds") or []),
            raw=act,
        )
        activities.append(parsed_act)
        entities.append(("activity", aid, exts.get("m11Section"), act, is_ph))

    bcs: list[ParsedBiomedicalConcept] = []
    for bc in ver.get("biomedicalConcepts") or []:
        bid = bc.get("id", "")
        exts = _ext_map(bc)
        is_ph = is_placeholder_code(bc.get("code"), placeholders)
        parsed_bc = ParsedBiomedicalConcept(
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
        bcs.append(parsed_bc)
        entities.append(("biomedical_concept", bid, None, bc, is_ph))

    for ec in sd.get("eligibilityCriteria") or []:
        ec_id = ec.get("id", "")
        is_ph = is_placeholder_code(ec.get("category"), placeholders)
        entities.append(("eligibility_criterion", ec_id, "5.1", ec, is_ph))

    for cond in ver.get("conditions") or []:
        cid = cond.get("id", "")
        entities.append(("condition", cid, None, cond, False))

    for amd in ver.get("amendments") or []:
        aid = amd.get("id", "")
        entities.append(("amendment", aid, "Amendment Details", amd, False))

    for obj in sd.get("objectives") or []:
        for ep in obj.get("endpoints") or []:
            ep_id = ep.get("id", "")
            entities.append(("endpoint", ep_id, "3.1", ep, is_placeholder_code(ep.get("level"), placeholders)))

    for arm in sd.get("arms") or []:
        entities.append(("arm", arm.get("id", ""), "4.1", arm, is_placeholder_code(arm.get("type"), placeholders)))

    for epoch in sd.get("epochs") or []:
        is_ph = is_placeholder_code(epoch.get("type"), placeholders)
        entities.append(("epoch", epoch.get("id", ""), "4.1", epoch, is_ph))

    narrative_sections: list[ParsedNarrativeSection] = []
    for nci in ver.get("narrativeContentItems") or []:
        raw_name = str(nci.get("name") or nci.get("id") or "")
        m_sec = _SECTION_NUM_RE.search(raw_name)
        section_id = m_sec.group(1) if m_sec else str(nci.get("id") or raw_name)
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
    json_path: Path,
    *,
    base_dir: Path | None = None,
    config: TrialForgeConfig | None = None,
    input_mode: Literal["A", "B", "C"] = "B",
) -> ParsedProtocol:
    """Safely read and parse a USDM v4 JSON file from disk."""
    if base_dir is not None:
        assert_safe_path(json_path, base_dir=base_dir)
    else:
        assert_safe_path(json_path.name)
    doc = json.loads(json_path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError(f"USDM JSON root must be an object: {json_path}")
    return parse_usdm_dict(doc, config=config, input_mode=input_mode)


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
                    title = excluded.title,
                    phase = excluded.phase,
                    therapeutic_area = excluded.therapeutic_area,
                    blinding_schema = excluded.blinding_schema,
                    anchor_day = excluded.anchor_day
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
                    input_mode = excluded.input_mode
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
