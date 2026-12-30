# TrialForge — Technical Design Document

> **Tagline:** *From Digital Protocols to Structured Clinical Studies.*  
> **Hackathon Track:** Novartis NEST 3.0 — Problem Statement 03 (`PS-03`): *AI-Powered Study Build from Digital Protocol to CRF and SDTM*  
> **Status:** Proposed 7-phase implementation baseline. This document describes planned architecture and behavior. No application code has been implemented yet. Phases 3, 4, and 5–7 received two independent adversarial review rounds each; all reported Blockers and Highs were closed in the design.
> **Date:** 2026-12-25  
> **Related Docs:** [AGENTS.md](../AGENTS.md) · [PRODUCT_BLUEPRINT.md](./PRODUCT_BLUEPRINT.md) · [WIREFRAMES.md](./WIREFRAMES.md)

---

## 0. Executive Summary & Scope Guardrails

TrialForge reads a paired Digital Protocol (`CDISC USDM v4 .json` + optional `ICH M11 .docx`) and generates a connected, traceable draft package of **8 study artifacts** backed by the supplied Mock Clinical Standards Library (Dataset-JSON v1.1.0 / `.xlsx`, v1.1, 16 Dec 2026):

1. **eCRF Specification** (`Forms`, `Fields`, `Codelists`)
2. **Collation List** (`README`, `Visits`, `Form_by_Visit`)
3. **Edit Check Specification** (`EditChecks` + generated `TestCases`)
4. **Data Management Plan (DMP)** (`DMP_Items` — all 5 item types)
5. **Data Transfer Agreement (DTA)** (8 sheets + plain-language reviewer summary card)
6. **Data Review Report List** (`ReviewReports`)
7. **CDASH Metadata / Alignment** (`Form_Templates`)
8. **SDTM Metadata** (`Datasets`, `Variables` incl. VLM, `Codelists` + generated Trial Design domains `TS`, `TA`, `TE`, `TV`, `TI`)

### Core Design Principles
- **Deterministic backbone, bounded agents:** Deterministic Python owns parsing, normalization, similarity math, Collation List, structural diffs, `lineage_edges`, verification, exports, and all SQLite writes. Bounded read-only tool-calling agents handle ambiguous `.docx`-vs-`.json` reconciliation, gap drafting, amendment/impact narration, and cited Q&A.
- **Honest automation:** Outputs are **reviewable draft specifications**, never a production EDC, never real patient data, and never claimed "CDISC-certified" or "FDA-ready." High similarity score ≠ approval.
- **Zero hidden answer-key leakage:** `NEST 3.0 Digital Protocols - Library Traceability (Organiser Only).xlsx` is **never** extracted into runtime/Docker, indexed, passed to agents/prompts/evals, or read for solution logic (`AGENTS.md` §4.4).
- **Config over code:** Filenames, TA mappings, thresholds, regexes, keyword lists, unit allow-lists, and agent limits live in `config/trialforge.yaml` (`AGENTS.md` §12).
- **Ponytail (`level = full`):** Single modular-monolith container, SQLite WAL (no Neo4j, Redis, Celery, or vector DB), ~100-line JSON-action agent runner (no LangGraph/CrewAI/LiteLLM).

### Architecture Overview

```mermaid
flowchart LR
  subgraph Client["React + Vite + TypeScript UI"]
    UI["Workspace · Build · Lineage · Diff · R12 · Review · Ask AI"]
  end

  subgraph Container["Single Docker Container (FastAPI :8000)"]
    API["REST API /api/v1/* + get_current_actor()"]
    ING["Deterministic Ingest & Normalizers (USDM + python-docx)"]
    DAG["Acyclic 7-Step Build DAG"]
    AG["4 Read-Only Tool-Calling Agents (JSON-Action Envelope)"]
    VER["Post-Run Verifier & Cross-Artifact VER-01..09"]
    EXP["Formula-Safe XLSX / ZIP Exporter"]
    DB[("SQLite WAL (/data/trialforge.db)\n+ lineage_edges + diff_links + audit_events")]
    CACHE[("runtime_cache (/data/cache, ephemeral)")]
  end

  LLM["External LLM API (optional)\nLLM_MODE=live|off (backend-only)"]

  UI <-->|HTTP JSON| API
  API --> ING --> DB
  API --> DAG --> DB
  DAG <--> AG
  AG <-->|Read-only SQL tools| DB
  AG --> VER --> DB
  AG <--> CACHE
  AG -.->|live only| LLM
  API --> EXP --> DB
```

---

## 1. Phase 1 — Runtime, Repository Layout & Dockerised Submission

| ID | Decision | Rationale |
|---|---|---|
| **D1.1** | **Single modular monolith container** (`FastAPI` serving `/api/v1/*` + compiled React/Vite `/dist`). | Zero CORS/service-mesh headaches for judges; single `docker compose up` on port `8000` (honors `${PORT:-8000}` on Render). |
| **D1.2** | **Backend stack:** Python 3.12, `FastAPI`, `Pydantic v2`, `openpyxl`, `python-docx`, stdlib (`sqlite3`, `zipfile`, `xml.etree`, `hashlib`, `re`). Zero-dep XML safety check rejects `<!DOCTYPE`/`<!ENTITY` rather than adding `defusedxml`. | Minimal dependency surface, fast Docker builds, zero native compile failures. |
| **D1.3** | **Frontend stack:** React + Vite + TypeScript. | Strong typing against `/api/v1/*` schemas; fast static build bundled into the Python image. |
| **D1.4** | **SQLite WAL + `lineage_edges` + in-memory hybrid search.** No Neo4j, no Qdrant/Chroma, no Redis/Celery. | Scale is ~1.5k–3k nodes / ~4k–8k edges per study and 7,123 Library rows. SQLite `WITH RECURSIVE` CTE handles traversal in milliseconds; in-memory BM25/TF-IDF + structured features handles matching cleanly. |
| **D1.5** | **Single `config/trialforge.yaml` + `.env` overrides.** | Enforces `AGENTS.md` §12 (no hardcoded thresholds, TA maps, filenames, or model profiles). |
| **D1.6** | **Multi-provider thin HTTP LLM adapter** with `LLM_MODE=live\|off` (backend-controlled, default `off`). | Supports OpenAI/Anthropic/Gemini/local endpoints via config; `live` runs real AI with no pre-recorded git cache; `off` runs fully deterministic when no API key is set. |
| **D1.7** | **Multi-stage `Dockerfile`** (`node:22-alpine` + throwaway `data-prep` → `python:3.12-slim`), non-root `appuser`, single `docker-compose.yml` service on `8000:8000`, **pre-bundled sanitized PS-03 dataset** extracted in `data-prep` via allow-list `scripts/prepare_data.py`. | Reproducible offline & Render builds; raw zip never enters the final runtime image, and `${PORT:-8000}` works locally and on Render. |
| **D1.8** | **No login wall for hackathon prototype.** Single `get_current_actor()` FastAPI dependency reads `X-TrialForge-Persona` (validated against canonical enum). | Minimizes reviewer friction while preserving a single seam for future SSO/RBAC swap. |

### Proposed Repository Layout

```text
TrialForge/
├── backend/
│   ├── app/
│   │   ├── main.py              # FastAPI app, startup recovery, static mount
│   │   ├── api/                 # /api/v1/* routers
│   │   ├── core/                # Pure deterministic logic (≥85% test cov target)
│   │   │   ├── ingest/          # USDM parser, python-docx parser, upload guards
│   │   │   ├── normalize/       # Library views, C17649, CL., units, TA boost
│   │   │   ├── match/           # Hybrid scorer + BC synonym/specimen logic
│   │   │   ├── build/           # Acyclic DAG + 8 artifact generators
│   │   │   ├── diff/            # 3-way V1→V2 semantic diff, R12 HYP-*, cross-study
│   │   │   ├── verify/          # VER-01..09 + Post-Run Verifier
│   │   │   ├── lineage/         # WITH RECURSIVE CTE + overlay view
│   │   │   └── export/          # Formula-safe XLSX / CSV / ZIP exporters
│   │   ├── agents/              # JSON-action runner + 4 read-only agent specs
│   │   ├── db/                  # SQLite init (WAL once), schema, migrations, triggers
│   │   └── config.py            # Typed loader for config/trialforge.yaml + .env
│   └── tests/                   # Unit, round-trip, chaos fixtures, anti-leak
├── frontend/                    # React + Vite + TypeScript app
├── config/trialforge.yaml       # All thresholds, TA maps, regexes, model profiles
├── scripts/prepare_data.py      # Allow-list + SHA-256 PS-03 sanitizer
├── docs/                        # PRODUCT_BLUEPRINT.md, WIREFRAMES.md, DESIGN_DOC.md
├── .gitignore
├── .dockerignore
├── Dockerfile
└── docker-compose.yml
```

---

## 2. Phase 2 — Ingestion, Canonical Data Model & Failsafe Normalization

### D2.1 — Three-Mode Input Adapter
Challenge materials (`Main Brief` p. 1, `Detailed Guide` §1.2, §3.1, §5.1–5.2, §8, §10, and both Collation List READMEs) supply **paired `.docx` (ICH M11) + `.json` (CDISC USDM v4)** with **zero PDF protocol inputs**. However, our `CARD-501` audit proved §3.1's *"identical content"* claim is inaccurate — neither file alone is complete:
- **`.docx`-only:** `§9.2` AE/SAE/AESI/Pregnancy/Product Complaint reporting table, `§1.3` SoA footnotes (e.g., footnote `(e)`), Title Page admin fields, and `Amendment Details` table (plus `changedSections` text missing from JSON: `1.1.2`, `1.2`, `1.3`, `5.3`, `12.4`).
- **`.json`-only:** `BC` extensions (`proposedTestCode`, `protocolUnit`, `targetSdtmDomain`, `specimen`, `panel`), `Activity` extensions (`dataSource`, `category`, `m11Section`), `79`/`82` `Endpoint → Activity/Encounter` links, `COND-xx → appliesToIds`, ISO-8601 `timings`, `nominalStudyWeek`, and `ORG-02`.

| Mode | Input | Priority | Behavior |
|---|---|---|---|
| **Mode A (Default / Official)** | `USDM .json` + `ICH M11 .docx` | **P0** | Deterministic USDM parse + deterministic `python-docx` enrichment + cross-source reconciliation. |
| **Mode B (JSON-only)** | `USDM .json` | **P0** | Deterministic parse using the `112` USDM `narrativeContentItems`; warns *"No `.docx` uploaded — `§9.2` table & SoA footnotes unavailable."* |
| **Mode C (Doc-only)** | `.docx` / `.pdf` | **P1 (Stretch)** | AI-assisted extraction into the same canonical schema (`low confidence`, mandatory human review); unavailable in `LLM_MODE=off`. |

### D2.2 — Deterministic `python-docx` Extraction
Extracts with zero LLM calls:
- `§9.2` AE/SAE/AESI/Pregnancy/Product Complaint reporting table (start/end/submission form mappings).
- `§1.3` SoA footnotes `(a)–(e)` and bracketed cell references.
- Title Page admin metadata (`Original Protocol`, `Amendment Scope`, regulatory disclaimers, signatory).
- `Amendment Details` table (cross-check source for `CARD-501 V2.0`).
- `docx_sections`: section-indexed raw text keyed by ICH M11 section number (e.g., `1.1`, `4.2.4`, `9.2.4`).

**Upload guardrails (in `config/trialforge.yaml`):** max compressed size `15 MB` JSON / `20 MB` DOCX, zip decompression ratio `≤ 20×`, max zip entry count, MIME/extension allow-list, reject `..` path traversal and filenames matching `Organiser Only` / `Library Traceability`, stdlib XML check rejecting `<!DOCTYPE` / `<!ENTITY`.

### D2.3 — Verified PS-03 Normalization Rules (All 13 Audit Findings)

Every deterministic normalizer is backed by verified facts from the 7,123 Library Dataset-JSON v1.1.0 rows and 7 protocol pairs:

1. **`C17649` placeholder code:** Appears in **`1,527 / 3,549` (`43%`)** of USDM `Code` objects across `605` decodes. Detect dynamically (`is_placeholder_code`) — **never** match on `code` alone; use `(decode, name, label)`.
2. **`LIBRARY_LEVEL` vs `LIBRARYLEVEL`:** `Library_Edit_Check_Specification.json` uses **`LIBRARY_LEVEL`** (underscore); the other 6 use `LIBRARYLEVEL`. Normalize internally to `library_level`.
3. **Null `LIBRARYLEVEL` shared tables:** `SDTM.Variables` (`705/705` null), `SDTM.Codelists` (`758/758` null), and 6/7 populated `DTA` sheets are null. Treat **all 3 `SDTM` sheets** (`Datasets` 35 incl. `TR`/`RS`/`TU`/`CV`, `Variables`, `Codelists`) and shared `DTA` detail sheets as unrestricted reference tables — never drop them with `library_level == TA`.
4. **Codelist `CL.` prefix:** `eCRF Codelists` (`155` IDs) vs `SDTM Codelists` (`165` IDs) have **`0` exact overlap**, **`155/155` overlap after stripping `CL.`**, and **`10` SDTM-only lists** (`AGEU`, `EGTESTCD`, `FATESTCD`, `MITESTCD`, `NRIND`, `RSCAT`, `RSTESTCD`, `TRTESTCD`, `TUTESTCD`, `VSTESTCD`).
5. **`CODELIST_UNIT` split:** `504` non-blank entries = `345` codelist IDs + **`159` unit strings across `42` distinct real units** (incl. `pH`, `ratio`, `pack-years`, `cigarettes/day`, `vg`, `vg/kg`, `MBq`, `Gy`, `uSv/h`). Seed all `42` in config allow-list so zero false-alarm as missing codelists.
6. **`eCRF → SDTM` `SUPPxx` & `NOT SUBMITTED`:** `276` non-matches are valid `SUPPxx` supplemental qualifiers (`QNAM ≤ 8`). Blank SDTM targets are valid whenever `ANNOTATION` contains `"NOT SUBMITTED"` (case-insensitive — never hardcode `IC.ICVER`/`IC.ICOPT`/`IE.IEYN`).
7. **`DTA → SDTM` normalization:** `0/101` exact match; normalize `=`↔`EQ` and strip `DOMAIN:`; explicitly parse 3 non-standard rows: column-list (`BC-IRT-VISCONF`: `SV: VISITNUM, SVSTDTC`), comma-AND (`BC-SAF-SUSAR`), and semicolon multi-domain (`BC-SAF-DEATH`). Track `6` `<analyte>` placeholders and missing domains (`FT`).
8. **`DMP → Report List` & placeholders:** `28` blank `REPORTID` = ALL `20` `KRI` + ALL `8` `QTL` (valid per README). Preserve `59` valid shared reports (`ITEMID != REPORTID`; allow cross-level FK like `AR-ONC-001` → `MR-LB-001`). Preserve **all 10 `{...}` runtime placeholders**: `{patient-number}`, `{date}`, `{visit}`, `{field}`, `{form}`, `{term}`, `{value}`, `{unit}`, `{test}`, `{site}`.
9. **`activity.dataSource`:** `218/233` are unambiguous (`179` pure EDC, `39` pure external vendor); only **`15` hybrid strings** require gated AI reconciliation.
10. **USDM wrapper IDs & Unicode:** Strip churning `Code_*`, `AliasCode_*`, `ExtensionAttribute_*` before diffing. Normalize typography (`m²`↔`m2`, `K⁺`↔`K+`, non-breaking hyphens) for search/matching while preserving exact source text in citations/UI.
11. **`IsLog=Yes` (`72/113`):** Dual `Visit + LOGS` marking is valid (`MAL-203`: `11`; `PROS-302`: `18`).
12. **`EditChecks` missing test-case columns:** Generate test cases in a **separate `TestCases` table/sheet** (`origin='generated'`).
13. **`DTA` `SOURCE_SHEET` & `LIBRARYLEVEL`:** Preserve `SOURCE_SHEET` + `SHEET_SEQ` on multi-sheet files (`eCRF`, `SDTM`, `DTA`). Export headers map verbatim back to `.xlsx` column names (e.g., `WindowBefore(days)` no space, `Linked Concept ID`, `DTAID / Source`, `Library Level`, `Formula (illustrative)`, `Populated from`).

### D2.4 — Canonical SQLite Schema (Key Tables)

```sql
-- Studies & versions (supports CARD-501 V1/V2 + R12 HYP-* clones)
studies(study_id PK, title, phase, therapeutic_area, blinding_schema, anchor_day, created_at)
protocol_versions(
  study_id, version_id, parent_version_id NULL,
  input_mode,           -- 'A' | 'B' | 'C'
  is_hypothetical INT,  -- 0 real | 1 HYP-*
  change_request_json NULL,
  created_at, expires_at NULL,
  PRIMARY KEY(study_id, version_id)
)

-- Raw parsed protocol (IMMUTABLE after ingest)
protocol_entities(study_id, version_id, entity_type, entity_id, m11_section, data_json, is_placeholder_code INT)
narrative_sections(study_id, version_id, section_id, source, text_plain, text_html_raw) -- source: 'docx'|'usdm'
protocol_enrichments(enrichment_id PK, study_id, version_id, target_entity_id, source_section,
                     proposed_json, rationale, origin, agent_run_id, review_status, row_version)

-- Generated artifact rows (all 8 artifacts share common envelope + typed payload_json)
artifact_rows(
  row_id PK, study_id, version_id, artifact_type, sheet_name, logical_key,
  payload_json,                -- Exact Library / Collation column values
  ai_draft_json NULL,          -- Preserved immutably if origin='human_edited'
  classification,              -- 'Reused' | 'Reused with modification' | 'New' | NULL
  library_item_id NULL, library_version NULL,
  match_score REAL NULL, match_rationale TEXT, diff_from_library_json NULL,
  library_candidate INT NULL,  -- Restricted to New eCRF forms (AGENTS.md §8.1)
  unresolved_decision INT DEFAULT 0,
  cross_ta_warning INT DEFAULT 0,
  origin,                      -- 'deterministic' | 'library' | 'ai_generated' | 'human_edited'
  agent_run_id NULL, error_code NULL,
  build_status,                -- 'Not started' | 'Generating' | 'Draft' | 'Failed' | 'Superseded'
  review_status NULL,          -- 'Pending' | 'Needs review' | 'Changes requested' | 'Approved' | 'Blocked' | NULL
  is_active INT DEFAULT 1,
  replaces_row_id NULL,
  row_version INT NOT NULL DEFAULT 1,
  build_run_id NULL,
  created_at, updated_at
)

-- Separate tables for generated test cases, single-orientation lineage & cross-version diffs
edit_check_test_cases(case_id PK, check_row_id, origin, description, fixture_json,
                      expected_result, test_execution_status) -- 'unexecuted'|'passed'|'failed'|'manual_only'

lineage_edges(
  edge_id PK, study_id, version_id,
  src_type, src_id, edge_type, dst_type, dst_id,
  is_active INT DEFAULT 1, build_run_id NULL, created_at,
  UNIQUE(study_id, version_id, src_type, src_id, edge_type, dst_type, dst_id)
)
-- Covering indexes: (study_id, version_id, is_active, src_type, src_id)
--                   (study_id, version_id, is_active, dst_type, dst_id)

diff_links(diff_id PK, study_id, src_version_id, dst_version_id, entity_type, src_id, dst_id,
           change_type, -- 'Added'|'Removed'|'Modified'|'Unchanged'|'structural_pointer_update'
           uncertain_match INT, evidence_json, created_at)

-- Background jobs, agent telemetry & immutable audit log
jobs(job_id PK, study_id, version_id, job_type, idempotency_key UNIQUE NULL,
     status, step, progress, error_text NULL, created_at, updated_at)

agent_runs(
  run_id PK, study_id, version_id, compare_version_id NULL, compare_study_id NULL,
  parent_run_id NULL, role, mode, model, prompt_version, prompt_hash,
  config_hash, schema_version, input_hash,
  tool_calls_json, output_json, status, error_code NULL,
  repair_attempts INT DEFAULT 0, truncated INT DEFAULT 0,
  latency_ms INT, tokens_in INT, tokens_out INT, created_at
)

audit_events(
  event_id PK, study_id, version_id, entity_type, entity_id, action,
  actor_id, actor_persona, before_json, after_json, reason, agent_run_id NULL, created_at
) -- Triggers FORBID UPDATE and DELETE
```

- **Orthogonal status (`PRODUCT_BLUEPRINT.md` §8):** `review_status` is `NULL` (shown `—`) only when `build_status='Failed'`; `Pending` when queued/unbuilt; once `Draft`, transitions across `Needs review` → `Approved` | `Changes requested` | `Blocked`. `Reject` maps to `Changes requested` with required comment.
- **`protocol_enrichments` isolation:** Downstream builds consume `protocol_enrichments` **only when `review_status='Approved'`** (unless preview requests `include_unreviewed=true`). Raw parsed protocol tables remain immutable.

---

## 3. Phase 3 — Deterministic Backbone vs. Agentic AI & 4 Custom Agents

### D3.1 — Strict Boundary

| Deterministic Python (No LLM) | Bounded Tool-Calling Agents |
|---|---|
| USDM JSON + `python-docx` parsing, `VisitSchedule` anchor math | Reconciling `.docx` prose/footnotes vs USDM JSON (conflicts, orphans, `15` hybrid `dataSource` strings) |
| `C17649`, `CL.`, `SUPPxx`, `NOT SUBMITTED`, `LIBRARY_LEVEL`, 42 units | Documented rationale for borderline Library match scores |
| Lexical/structured matching, Collation List, SDTM core & Trial Design joins | Drafting **New**/`Modified` fields, prose Edit Checks + **test cases**, DMP notes & 4-line DTA reviewer summaries |
| 3-way `CARD-501 V1→V2` structural diff, `R12` `apply_hypothetical_change()` | Explaining clinical/operational impact & per-team decisions (`impact_narrator`) |
| `VER-01..09`, Post-Run Verifier, `lineage_edges`, SQLite writes, exports | Grounded natural-language Q&A with citations (`ask_ai`) |

### D3.2 — Lightweight JSON-Action Agent Runner
- Single ~100-line Python module `run_agent(role, system_prompt, tools, output_schema)` over the `D1.6` HTTP adapter — **no LangGraph, CrewAI, AutoGen, or `litellm`**.
- **Uniform Pydantic-validated envelope:**
  - Tool step: `{"action": "tool", "calls": [{"name": "...", "args": {...}}]}`
  - Final step: `{"action": "final", "output": { ...matches output_schema... }}`
- Works identically across OpenAI/Anthropic/Gemini/local models. `temperature` is optional per model profile in `config/trialforge.yaml` (omitted for reasoning models that reject it).
- Hard caps from config: `max_steps=5`, `max_tool_calls_per_step=4`, `max_tool_output_chars=8000` (sets `truncated=true`), `timeout_sec`, `max_tokens_per_run`.
- If `step == max_steps` and model still emits `action:"tool"` → terminate cleanly with `error_code='max_steps_exceeded', truncated=true` (do **not** trigger schema-repair retry).
- On Pydantic schema error: `1` automatic repair retry. On repair exhaustion: **never silently drop** — emit stub (`build_status='Draft', review_status='Blocked'`) when a deterministic protocol-fact stub exists, or `build_status='Failed', review_status=NULL` otherwise.

### D3.3 — Four Custom Read-Only Agents

| Agent | Trigger | Core Job | Read-Only Tools (Over Phase 2 Normalized Views) | Output Schema |
|---|---|---|---|---|
| **1. `protocol_reconciler`** | **Gated** after deterministic ingest (`218/233` clear `dataSource` rows skip LLM!) | Fires only on `.docx`-vs-`.json` conflicts/orphans (e.g., `§9.2` table, footnote `(e)`), the `15` hybrid `dataSource` strings, and borderline Library match scores. | `get_narrative_section`, `search_narrative_text`, `get_usdm_entity`, `lookup_library_items`, `get_amendment_diff` | `ReconciliationReport` → schema-validated rows written to `protocol_enrichments` (`Needs review`) |
| **2. `artifact_drafter`** | **1 work unit per run** (1 form/activity gap, ≤10 checks, or 1 `DTA-*` template) | Drafts `New`/`Modified` eCRF fields (`LibraryLevel='Study'`), prose Edit Checks + **test cases**, DMP CtQ/safety notes, Report List gap rows, proposed SDTM VLM rows (inside existing `Variables` schema, `WHERE_CONDITION`), and 4-line DTA human-review cards. | `get_usdm_entity`, `get_narrative_section`, `lookup_library_items`, `lookup_codelist` (`CL.`-stripped), `lookup_sdtm_var` (`SUPPxx` + `NOT SUBMITTED`), `get_existing_artifact_rows` | `DraftPatch[]` (`origin='ai_generated'`, `unresolved_decision: bool`) |
| **3. `impact_narrator`** | `CARD-501 V1→V2` diff or `R12` `HYP-*` change | Reads verified 3-way diff + `lineage_edges` blast radius + narrative sections → explains clinical/team impact and decision points. *(Not used for Cross-Study Comparison.)* | `get_amendment_diff`, `get_impact_subgraph`, `get_narrative_section`, `get_artifact_row` | `ImpactBrief` (summary, nuances, per-team actions, decisions needed) |
| **4. `ask_ai`** | Interactive user chat | Read-only cited Q&A across protocol, narrative (`docx` + `112` USDM `narrativeContentItems`), Library, 8 artifacts, and `lineage_edges`. Persona passed for **emphasis/ordering only**. | All read-only tools above + `query_lineage`, `search_artifacts` | `CitedAnswer` (`answer`, `citations[]`, `confidence`, `not_found_note`) |

- **Unified narrative tools:** `get_narrative_section(section_id, source='auto'|'docx'|'usdm')` and `search_narrative_text(query, source='auto'|'docx'|'usdm')` ensure **Mode B** still searches all `112` HTML-stripped USDM `narrativeContentItems` (escaped for UI).
- **Non-overwrite upsert policy:** Agents never mutate SQLite directly. Deterministic persistence **never** overwrites rows with `review_status IN ('Approved','Changes requested')` or `origin='human_edited'`. Re-runs write a candidate row (`is_active=0`, `review_status='Needs review'`, `replaces_row_id=<existing_id>`).

### D3.4 — Deterministic Post-Run Verifier (No Prompt-Only Trust)
Runs in Python **before** persistence or API return:
1. **Citation check:** Every cited `(source_id, m11_section, artifact_id)` must exist in SQLite for exact `(study_id, version_id)` (or Global Library). Misses are stripped/flagged `unverified_citation=true`. If *all* `ask_ai` citations are stripped → force `confidence='low'` + append explicit `not_found_note`.
2. **CDISC honesty check:** Every `sdtm_domain.sdtm_var` and `codelist_id` in `DraftPatch` must pass normalized Library / `SUPPxx` (`QNAM ≤ 8`) / `NOT SUBMITTED` checks — otherwise Python **forces** `unresolved_decision=true`.
3. **Lineage check:** Validate target row IDs before writing `lineage_edges`.
4. **Status naming:** Machine-passed outputs are termed **`"Schema-validated"`** — `"Approved"` is reserved strictly for humans.

### D3.5 — Security, Prompt-Injection & `LLM_MODE` Caching
- **Per-run random nonce delimiters:** Wrap **all** untrusted text (including DB artifact rows and `narrativeContentItems`) in `<untrusted_data_{nonce}>...</untrusted_data_{nonce}>`; strip matching `</untrusted_data` (case-insensitive) and HTML tags before insertion.
- **Stable `input_hash`:** SHA-256 of canonical sorted JSON of **business keys only** (`study_id`, `version_id`, `compare_version_id`, `compare_study_id`, sorted `entity_ids`, `change_request_json`, normalized text, `config_hash`) — zero row IDs, UUIDs, or timestamps.
- **`LLM_MODE=live|off` (backend-controlled only, default `off`):**
  - `live`: calls the configured LLM API live and optionally stores ephemeral session cache under `runtime_cache` (`/data/cache/`, never committed to git). No pre-recorded responses are shipped or replayed to judges.
  - `off`: deterministic-only + SQL/keyword search fallback for `ask_ai`; UI displays `"AI enrichment disabled"` (read-only mode badge).
- **Transparency metadata:** Every AI-derived API response attaches `{origin, agent_run_id, mode, model, prompt_version, disclaimer: "Draft for qualified human review"}`.

---

## 4. Phase 4 — Matching Engine, Acyclic DAG & All 8 Artifact Generators

### D4.1 — Soft TA Ranking Boost & Cross-TA Fallback (No Hard Blocking)
Hard TA blocking caused verified false negatives (`MAL-203` needs `Hematology` `TRNS`/`BLED`; `CARD-501` needs `Immunology` `DTA-BMK` `NTPROBNP`/`TROPHS`; `SDTM.Datasets` has `TR`/`RS` under `Hematology` and `CV` under `Cardiometabolic`) AND false positives (`BRCA-304` would pull `RLT`; `SMA-201` would pull autoimmune joint counts).

- **All 3 `SDTM` sheets** (`Datasets`, `Variables`, `Codelists`) are **unrestricted** across TAs.
- **`DTA-*` template selection** uses **protocol `dataSource` + BC semantics**, never TA alone.
- **`ta_to_library_level` (`config/trialforge.yaml`) is a soft ranking boost:**
  - `Cardiovascular`, `Endocrinology / Metabolism` → boost `Cardiometabolic`
  - `Oncology` → boost `Oncology` (**`Radioligand Therapies` gated strictly by `{"radioligand", "dosimetry", "radiation safety", "psma", "spect/ct", "nuclear medicine"}`** — never bare `"radio"`/`"radiotherapy"`, because `BRCA-304` has `ACT-11 Prior adjuvant radiotherapy`!)
  - `Neurology / Gene Therapy` → boost `Gene Therapy` (**`Immunology` boost removed** from `SMA-201`)
  - `Infectious Diseases` / unknown → `Global` + `unmapped_ta` warning
- **Cross-TA fallback:** Strong activity/BC match against an out-of-scope TA item is surfaced as a candidate with `cross_ta_warning=true` for explicit human confirmation (never silently dropped, never silently auto-reused).

### D4.2 — Hybrid Matching Engine & Classification
- **Exact pre-pass:** Unicode-normalized name/label/keywords/CDASH, dynamic `C17649` ignored.
- **BC matching:** Do **not** depend on exact `proposedTestCode` (only 40–69% populated; diverges e.g. `CPEPTIDE`↔`CPEP`, `BNPPRONT`↔`NTPROBNP`, `TROPONT`↔`TROPHS`). Use lexical/synonym + acronym normalization; emit `Reused with modification` when `specimen` (`Serum` vs `Plasma`) or `unit` differs.
- **Hybrid score (`0.0–1.0`):** Lexical BM25/TF-IDF + structured bonus (`targetSdtmDomain`, `specimen`, `unit`, `dataSource`, `IsLog`) + optional live embedding cosine. **Active weights renormalize dynamically** when embeddings are unavailable (`off`).
- **Per-entity thresholds** (`form`, `field`, `dta_bc`, `dmp_item`, `edit_check`) in `config/trialforge.yaml`, calibrated against a non-organiser manual sample (~15–20 public pairs):
  - `>= T_REUSE` and zero structural deltas → **`Reused`**
  - `>= T_MODIFY` (or exact match with delta) → **`Reused with modification`** (+ `diff_from_library_json`)
  - `< T_MODIFY` → **`New`** (`LibraryLevel='Study'`; `library_candidate` set for eCRF forms only)
- Borderline band routes to `protocol_reconciler` for documented rationale. Versioned Library rows are all `1.0` today — store `(id, version)` only (multi-version conflict resolution cut).

### D4.3 — Canonical `VisitSchedule` & Acyclic 7-Step DAG

```mermaid
flowchart TD
  S1["1. Ingest + Normalize\n(USDM + optional .docx + Approved enrichments\n+ canonical VisitSchedule + dataSource routing + Library views)"]
  S2["2. Match + Gated protocol_reconciler\n(M:N activity↔form, soft TA boost, cross-TA candidates, BC synonyms)"]
  S3["3. eCRF (Forms/Fields/Codelists) + Collation List"]
  S4A["4a. CDASH Alignment"]
  S4B["4b. DTA (1–6c + Visit Map + Summary)\nchecks Step 1 Library SDTM"]
  S4C["4c. DMP (incl. Medical Alert Limits)"]
  S5A["5a. Edit Checks + Test Cases"]
  S5B["5b. Report List (DMP closure + vendor extras)"]
  S6["6. SDTM Metadata\n(Subject + Trial Design TS/TA/TE/TV/TI + VLM + 5 stubs)"]
  S7["7. Cross-Artifact Verification (VER-01..09) & Lineage Audit"]

  S1 --> S2 --> S3
  S3 --> S4A
  S3 --> S4B
  S3 --> S4C
  S1 --> S4B
  S4C --> S5A
  S3 --> S5A
  S4C --> S5B
  S4B --> S5B
  S4A --> S6
  S4B --> S6
  S5A --> S6
  S5B --> S6
  S6 --> S7
```

**`VisitSchedule` rules (fixes off-by-1 & edge cases across all 7 protocols):**
- Read `TargetDay` from **`nominalStudyDay`** (cross-verified against `valueLabel`), storing each study's anchor (**`MAL-203`: `Day 0 = P0D`; other 5 studies: `Day 1 = P0D`**).
- Handle `type='Before'` & non-`ENC-01` relative anchors (`SMA-201 ENC-02`). Never invent `TargetDay` for untimed/repeating visits (`PROS-302 ENC-11 LTFU`).
- Preserve **sub-day hour windows** (`MAL-203 ±1h/±2h` from `windowLabel` when ISO `window=[P0D,P0D]`), **age-based notes** (`SMA-201 ENC-11..14`), **activity-specific window overrides** (`PROS-302 ENC-05..07 ±3d vs imaging ±7d`), and **arm/condition qualifiers** (`DOCQ3W`, `MIDLAB`).
- Config-driven deterministic `FolderOID` derivation (abbreviation map + dedup slug).
- **Many-to-many `activity_id ↔ form_oid`** (`PROS-302 ACT-18 → 4 forms`; `ACT-13..16 → LBC`).

### D4.4 — Generator Rules for All 8 Artifacts

| # | Artifact | Key Exact Rules & Verified Data Safeguards |
|---|---|---|
| **1** | **eCRF Specification** | Verbatim Library `Forms`/`Fields`/`Codelists` headers + separate provenance block. Baseline mandatory Global forms in config: **`IC`, `DM`, `MH`, `IE`, `AE`, `CM`, `DS`** (no `SV` — doesn't exist in Library!). Gaps → `artifact_drafter` (`LibraryLevel='Study'`, CDASH, SDTM/`SUPPxx QNAM ≤ 8`/`NOT SUBMITTED`). Units use 42-unit allow-list; codelists copied via `CL.`-stripped key. |
| **2** | **Collation List** | 100% deterministic from `VisitSchedule` + active `eCRF` (`is_active=1`). Sheets: `README`, `Visits` (`WindowBefore(days)`, `WindowAfter(days)` **no space**), `Form_by_Visit` (one col per `FolderOID`, `LOGS`, `Source Activity IDs`). Dual `Visit+LOGS` supported; zero invented `TargetDay`s. |
| **3** | **Edit Checks + Test Cases** | 11 verbatim Library cols (`LIBRARY_LEVEL` normalized internally) + separate **`TestCases`** sheet (`origin='generated'`, `test_execution_status ∈ {'unexecuted','passed','failed','manual_only'}`). Validate secondary refs on `200/894` `Cross-form consistency` rules (warn/`Blocked` if inactive). Emit **input→output** assertions for `Derive Field` (52) & `Set Dynamic` (43). Deterministic generators for visit windows, eligibility thresholds, `conditions`, and `DMP` medical alerts. Test-case execution is explicitly labeled *unit-testing synthetic pass/fail fixtures* (NOT an EDC engine). |
| **4** | **DMP** | 16 cols covering all 5 types (`Manual Review` 521, `KRI` 20, `QTL` 8, `CtQ` 17, `Medical Alert Limit` 12). Configurable alias map for the `13/40` non-SDTM `PRIMARYDOMAIN` values (`'ALL'`/`'Multiple'` = study-wide). Tokenize `'All'` and comma-separated `CROSSDOMAINS`. Blank `REPORTID` allowed on all `KRI`/`QTL`. Cross-level FK allowed (`AR-ONC-001`→`MR-LB-001`). Preserve all **10 `{...}` runtime placeholders**. |
| **5** | **DTA (8 sheets + Summary)** | 10 templates (`DTA-LAB`..`DTA-ADJ`); **no `Parties` sheet**. Allow-listed placeholder regex `<[A-Za-z][A-Za-z0-9 _/-]*>` excluding commas & `LLOQ`/`ULOQ` (protects `'<LLOQ, >ULOQ, blank'`). `<Vendor name>` → `<TO_BE_CONFIRMED>` (ignore dummy `organizations`). **`5_Visit_Timepoint_Map`** deterministically filled from `VisitSchedule` (`ProviderVisitCode = TBD`). **`6c_Unit_Conversions`** uses **union filter**: `LINKED_CONCEPT_ID` **OR** `(SDTM_DOMAIN + H3 synonym match on TEST_CODE/TEST)` **OR** `(DTAID_SOURCE=='EDC' & active domain/test)` — recovers the `369/454` dropped rows incl. C-peptide `UC-013`/`UC-014` and all `45` `EDC` rows! Surface **6/10 frequency contradictions** (`6_Transfer_Requirements` primary + conflict note). Blinding check covers **all 14 rows** (warn on 4/6 `Open Label` studies — see Open Decision #2). `artifact_drafter` generates **4-line plain-language reviewer card** (`Vendor`, `Tests/units`, `Visits`, `Attention required`). |
| **6** | **Report List** | 10 cols. Driven by deterministic **`DMP_Items.REPORTID` closure** (covers `491/491` = 100% of Library reports) + small configurable `DATA_SOURCE` alias map for active vendor reconciliation extras. |
| **7** | **CDASH Alignment** | 9 cols. Join `(FormName == TEMPLATE)` (113/113 exact) + **punctuation-stripped `SHORT_QUESTION_TEXT` ↔ `CDASH.FIELD_NAME`** (sequence tie-breaker; never `FIELD_NAME == FIELDOID`, which is `0/896`!). Honor all **`809/896` (`90.3%`)** library `"(sponsor extension)"` rows distinct from newly drafted missing `CDASH_VARIABLE`s. |
| **8** | **SDTM Metadata** | 3 sheets (`Datasets`, `Variables`, `Codelists`), unrestricted across TAs. Populate `ORIGIN_SOURCE_METHOD_COMMENT` as `Origin \| Source \| Method`. **Trial Design domains `TS`, `TA`, `TE`, `TV`, `TI` ALL generated `New` (`LibraryLevel='Study'`)** with pinned SDTMIG v3.4 columns (`0/35` in Library; `TD`/`TX` N/A unless needed). Emit stubs for **5 missing protocol/DTA domains** (`MK`, `FT`, `OE`, `GF`, `NV`) marked `unresolved_decision=true`. VLM rows written inside `Variables` (`WHERE_CONDITION`, `LibraryLevel='Study'`). `Codelists` includes the 10 SDTM-only lists via deterministic domain map (`AGEU`→`DM`, `VSTESTCD`→`VS`, `EGTESTCD`→`EG`, `MITESTCD`→`MI`, `FATESTCD`→`FA`, `TR/TU/RS/RSCAT`→`TR/TU/RS`, `NRIND`→`LB/VS`). |

### D4.5 — Anti-Leak Controls (`Organiser Only` Exclusion)
> Verified via `git ls-files` and `unzip -l` (filename/size metadata only): `materials/ps03/NEST3-PS-03_..._files.zip` (commit `602a527`) contains `Protocols/Protocols/NEST 3.0 Digital Protocols - Library Traceability (Organiser Only).xlsx` (`156,066` bytes).
- `scripts/prepare_data.py` uses an **explicit filename + SHA-256 allow-list** (never `extractall()`) and hard-fails on any denied name/hash.
- `.gitignore` excludes extracted scratch, `.agents/`, `/data/`, `.env`, `*.db*`.
- `.dockerignore` blocks `materials/*` except the single raw PS-03 zip fed **only** to the throwaway `data-prep` Docker stage; `.git/`, `*.db*`, `scratch/`, `.env`, `.agents/` stay excluded.
- Runtime loader raises `SecurityError` on any denied path/substring/hash.
- CI validates `scripts/prepare_data.py` output, scans `/app` and `/data` inside the Docker image (as root, including `*.zip`), verifies non-root `appuser` can read `manifest.json` and all 30 files while failing to write under `/app/data/ps03`, and runs health smoke checks. Full Docker layer tarball `unzip -l` checks are deferred until packaging hardening (Issue #35).

---

## 5. Phase 5 — Cross-Artifact Verification, Diffs, `R12` & Lineage Traversal

### D5.1 — Deterministic Cross-Artifact Verification (`VER-01..09`)

| Rule | Check | Severity |
|---|---|---|
| **`VER-01`** | **Bidirectional** `eCRF` (`is_active=1`) ↔ `Collation List` (`Form_by_Visit` or `LOGS`) + non-blank `Source Activity IDs` (dual `Visit+LOGS` valid). | Error |
| **`VER-02`** | Every active `eCRF` field has valid `SDTM` target, `SUPP<DOMAIN>` (parent `<DOMAIN>` exists in `SDTM.Datasets`, `QNAM ≤ 8`), or `ANNOTATION="NOT SUBMITTED"`; `Codelist/Unit` matches codelist ID or 42-unit allow-list. | Error |
| **`VER-03`** | Primary **and** populated `secondary_refs[]` on `Edit Checks` resolve to active `eCRF` rows; empty `secondary_refs[]` on `Cross-form` rows emits `Warning (unparsed prose ref)`. | Error / Warning |
| **`VER-04`** | Every non-blank `DMP.REPORTID` exists in `Report List`; blank allowed **only** on `KRI`/`QTL` (`ITEMID != REPORTID` permitted). | Error |
| **`VER-05`** | Split: (a) activity-level `DTA-*` routing + `5_Visit_Timepoint_Map`; (b) BC-level mapping only when `biomedicalConceptIds` non-empty (empty-BC operational vendors = `Info`). Scope `6c` unit mismatch flags to active concepts only. | Warning / Info |
| **`VER-06`** | Visit-Window `Edit Check` required **only** when `(windowLower/Upper is not None and != 'P0D')` OR `sub_day_window` exists in `windowLabel` (`±1h`/`±2h`). Anchor visits (`Day 0`/`1`/`-1`) = `Info`; activity overrides (`imaging ± 7 days`) = `Warning`. | Warning / Info |
| **`VER-07`** | `New` **eCRF forms** carry `protocol_source_ids[]`, `match_rationale`, and `library_candidate`; `Reused with modification` items carry `diff_from_library_json`. | Error |
| **`VER-08`** | Key on blinding `ATTRIBUTE IN {"Blinding","Reader blinding","Treatment code handling","Unblinded transfer","Emergency unblinding"}` + YAML regex `blind\|treatment\s+(assignment\|arm\|code)\|unblind\|placebo` across **all 14** `DTA` blinding rows. Flag Open Label mismatches. | Warning |
| **`VER-09`** | Every `lineage_edges` row resolves to live `(study_id, version_id)` endpoints; every active artifact row has `≥1` `derived_from`/`reused_from` edge (no orphan rows). | Error |

### D5.2 — `CARD-501 V1 → V2` Semantic 3-Way Diff (`R10`)
- Strip wrapper IDs (`Code_*`, `AliasCode_*`, `ExtensionAttribute_*`); classify linked-list pointers (`nextId`/`previousId`) and version wrapper IDs (`SDDV-1.0→2.0`, `SV-*`, `roles.appliesToIds`) separately as **`structural_pointer_update`**.
- **Instance-level SoA diff:** compare `(encounterId, activityId)` pairs so `AMD-01-C6` accurately reports *"12-lead ECG (`ACT-13`) removed from `ENC-06` (Month 8)"* while `ACT-13` remains active elsewhere.
- **HTML-stripped sentence/token/numeric-delta diff** (`html.unescape()` on single-paragraph `<p>` strings) captures all **13** modified narrative sections including `1,250→1,400`, `4,200→4,600`, `eGFR <20→<25`, `30→33 mo`, `42→47 mo`, `415/835→465/935`, `HR 0.83→0.84`, `13%→11.5%`, `24→28 mo`, and `2,100→2,300`.
- **3-way check:** `structural JSON diff` ↔ `USDM amendments[0].changes[]` (`AMD-01-C1..C6`: adds `ENC-02A`, `ACT-35` [`instances=[]`!], `BC-32`, `COND-05/06`, `EP-11`; modifies `ECI-EX-07`) ↔ `.docx Amendment Details` + `.docx` fallback sections absent from JSON (`1.1.2`, `1.2`, `1.3`, `5.3`, `12.4`) + Title Page (`Original Protocol: Yes→No`). `footnote (e)` is **unchanged** across V1/V2 (parser regression only).

### D5.3 — `R12` Hypothetical Change (`HYP-*` Overlay)
- **P0 structured `ChangeRequest` form:** `shift_visit_window`, `change_visit_day`, `move_endpoint_timing`, `modify_eligibility_threshold`, `add_remove_activity_at_visit`. *(NL parser cut from P0.)*
- Clones target version with `parent_version_id`, `is_hypothetical=1`, `expires_at` (auto-GC on startup + 1-click discard); excluded from `/studies` and official exports by default; **hard-blocked from direct promotion** to a real version.
- `VER-01..09` and `lineage_edges` CTE run over an explicit **overlay view**: `(base active rows NOT replaced/removed) UNION (candidate rows for build_run_id)` — and explicitly **excludes** replaced/removed base edges so verification and blast radius reflect the hypothetical state accurately.

### D5.4 — Cross-Study Comparison
- **100% deterministic delta table** (no LLM narrator call) across any two `(study_id, version_id)` pairs using normalized `library_level`: active `FormOID`s, domains, `DTA-*`, `EditChecks`, `DMP`, `ReportList`, `New` forms, `LIBRARYLEVEL` reuse %, visit count, `blindingSchema`, `TA`, and **`anchor_day`** (`Day 0` vs `Day 1`). Displays banner: *"Clinical differences are expected and are not defects."*

### D5.5 — `lineage_edges` Recursive CTE
- **Single canonical orientation:** `src` depends on / uses / is derived from `dst`:
  - `ArtifactRow → derived_from → ProtocolElement`
  - `Field → reused_from → LibraryItem`
  - `EditCheck → validates → Field`
  - `DMP → uses_report → ReportList`
  - `Enrichment → enriched_from → NarrativeSection`
- **Cycle guard using `\x1f` (ASCII unit separator) typed path:** `char(31) || node_type || ':' || node_id || char(31)` with `instr(path, next_key) = 0` + config `max_depth=8` (prevents `ACT-1`/`ACT-10`, `ENC-02`/`ENC-02A`, `EP-1`/`EP-11`, `BC-3`/`BC-32`, and `form`/`domain` collisions).
- Cross-version `V1→V2` links live in `diff_links`; `replaces_row_id` on `artifact_rows` is authoritative for atomic `Approve`. `include_superseded: bool = False` toggle.

---

## 6. Phase 6 — Human Review Workflow, Audit Trail, Personas, API & Exports

### D6.1 — Orthogonal Status Machine & Concurrency
- Matches `PRODUCT_BLUEPRINT.md` §8 verbatim:
  - `build_status`: `Not started` | `Generating` | `Draft` | `Failed` | `Superseded`
  - `review_status`: `Pending` | `Needs review` | `Changes requested` | `Approved` | `Blocked` | `NULL` (`—` when `Failed`)
- **Empty-artifact rollup guard:** `if row_count == 0: return "Pending" if build_status == "Not started" else None` (never falls through to `Approved`). Non-empty rollup: any `Blocked`→`Blocked`, else any `Changes requested`→`Changes requested`, else any `Needs review`/`Pending`→`Needs review`, else `Approved`.
- **Optimistic locking:** `WHERE row_id = ? AND row_version = ?` (`409 Conflict` on stale write).
- **Cross-row guard:** Block `Approve` if parent `Form`/`Field` is `Changes requested` or `Blocked`.
- **Atomic `Approve`:** Single SQLite transaction flips previous row `is_active=0, build_status='Superseded'` and candidate `is_active=1, review_status='Approved'`.
- **`Reclassify`** resets `review_status='Needs review'` and requires rationale. **`Edit field`** sets `origin='human_edited'` and preserves immutable `ai_draft_json`.

### D6.2 — Immutable `audit_events`
- SQLite triggers forbid `UPDATE` and `DELETE` (migration test verifies triggers survive schema rebuilds).
- JSON diffs capped at `≤64 KB` (pointer for large uploads). Logs human decisions, AI run completions, exports, `hypothetical_create`/`discard`, `upload_rejected`, and `job_cancelled`.
- Explicitly labeled: *"Demo persona attribution (single-user prototype, not authenticated 21 CFR Part 11 identity)."*

### D6.3 — Personas & SQLite Concurrency
- Canonical `X-TrialForge-Persona` enum matching `PRODUCT_BLUEPRINT.md` §3 (`400` on unknown): `Clinical Data Manager`, `Clinical / Medical Expert`, `Central Monitor`, `Statistician`, `Trial Lead`, plus specialist `Vendor Manager` for DTA review. Filtering/ordering/default tab only — never hides facts or lineage.
- **SQLite pragmas:** Run `PRAGMA journal_mode=WAL;` **once at DB init** (not per connection!). Per connection: `synchronous=NORMAL`, `busy_timeout=5000`, `foreign_keys=ON`. Serialize writes via single writer lock / `BEGIN IMMEDIATE` + bounded retry.
- **Crash recovery & idempotency:** Startup resets orphaned `Running`/`Generating` jobs → `Failed (server restarted)`. `POST /build` supports `Idempotency-Key` (`409 Conflict` on duplicate active build).

### D6.4 — REST API Surface (`/api/v1/*`)

| Method & Path | Purpose |
|---|---|
| `GET /api/v1/health` | DB health, config hash, `LLM_MODE`, dataset integrity |
| `GET /api/v1/studies` · `POST /api/v1/studies/upload` | List real studies (`is_hypothetical=0`); upload Mode A/B (caps: 15 MB JSON / 20 MB DOCX, 20× zip ratio) |
| `GET /api/v1/studies/{id}/versions/{ver}` | Study summary, warnings, `protocol_enrichments` |
| `POST /api/v1/studies/{id}/versions/{ver}/build` | Start async DAG build (`Idempotency-Key`) → `job_id` |
| `GET /api/v1/jobs/{job_id}` · `POST /api/v1/jobs/{job_id}/cancel` | Poll or cancel job |
| `GET /api/v1/studies/{id}/versions/{ver}/artifacts/{type}` | Paginated rows (`limit ≤ 200`), counts, `include_unreviewed` toggle |
| `GET /api/v1/studies/{id}/versions/{ver}/verification` | `VER-01..09` results |
| `POST /api/v1/studies/{id}/versions/{ver}/rows/{row_id}/review` | `approve`/`request_changes`/`reclassify`/`edit` (`row_version` required) |
| `GET /api/v1/studies/{id}/versions/{ver}/lineage` | Reverse/forward CTE traversal (`node_type`, `node_id`, `direction`, `include_superseded`) |
| `POST /api/v1/studies/{id}/compare` | `CARD-501 V1→V2` 3-way diff or cross-study delta |
| `POST /api/v1/studies/{id}/versions/{ver}/hypothetical` | Run/discard `R12` `ChangeRequest` (`HYP-*`) |
| `POST /api/v1/studies/{id}/versions/{ver}/ask` | `ask_ai` (+ SQL fallback, live rate cap) |
| `GET /api/v1/library/{sheet}` · `GET /api/v1/settings` | Browse normalized Library; read redacted config (`PRODUCT_BLUEPRINT.md` §4, §6.12) |
| `GET /api/v1/studies/{id}/versions/{ver}/audit` | Paginated `audit_events` |
| `POST /api/v1/studies/{id}/versions/{ver}/exports/{format}` | Log export in `audit_events` & stream `.xlsx` / `.zip` |

Strict CORS allow-list (same-origin prod, localhost dev).

### D6.5 — Formula-Safe Exports
- Official exports hard-filter **`WHERE is_active=1 AND is_hypothetical=0`** (draft previews watermarked separately).
- Verbatim Library + Collation List `.xlsx` headers (unit-tested against all 7 `.xlsx` workbooks + both Collation Lists).
- **Formula-injection defense:** Never escape `int`/`float`/`bool`/`None` (preserves numeric `TargetDay = -28`!). For `.xlsx`, write unsafe strings (`=`, `+`, `-`, `@`, `\t`, `\r`) with `openpyxl` `cell.data_type='s'` + `cell.quotePrefix=True` (preserves `'+hh:mm'` verbatim!). Use leading `'` **only** in `.csv` (RFC 4180 UTF-8-BOM).
- Excel limits: truncate cells `>32,767` chars with warning; sanitize sheet names (`≤31` chars, strip `:\/?*[]`, handles `CBPC`=40, `AESI`=33, `IMSC`=32). `EditChecks` puts test cases on a separate `TestCases` sheet; `DTA` includes a `Reviewer_Summary` tab alongside the 8 verbatim Library sheets. Full bundle `.zip`: 8 `.xlsx` + `provenance_lineage.json` + `audit_events.csv` + `verification_report.json` (`Content-Disposition: attachment`, `X-Content-Type-Options: nosniff`).

---

## 7. Phase 7 — Testing, Non-Organiser Evals, CI, Docker & Hackathon Delivery

### D7.1 — Test Pyramid (`pytest` + Vitest smoke)
- **Focused coverage target:** `≥85%` on **`backend/core/`** (parsers, normalizers, diff, DAG, verifier, CTE, exports) — not blanket coverage over thin HTTP glue.
- **Unit tests:** `C17649`, `CL.` strip, `SUPPxx` (`QNAM ≤ 8`), rule-based `NOT SUBMITTED`, `LIBRARY_LEVEL`, 42 units, 10 SDTM-only codelists, Day-0 vs Day-1 anchors (all 7 protocols), sub-day hours, M:N `activity↔form`, `6c` union + synonym fallback, placeholder regex (`<LLOQ, >ULOQ`), `DMP` 10 `{...}` placeholders, `VER-01..09`, `\x1f` CTE cycle guard, empty-artifact rollup guard, `quotePrefix=True` + numeric `-28` round-trip, `audit_events` trigger survival across migration, Post-Run Verifier citation stripping.
- **Schema & round-trip:** Exported `.xlsx` headers match all 7 `.xlsx` files + both Collation Lists verbatim; `MAL-203`/`PROS-302` Collation List parity.
- **Synthetic Edit-Check fixture tests:** Visit 2A `Day 8 ± 2`, `EX-07` `eGFR < 25`, `HYKM` `K+ > 5.5` against synthetic pass/fail rows.
- **Unseen-protocol "chaos" fixtures (×2):** Unknown TA, duplicate `C17649`-style codes, missing `timings`, `Open Label`, `2` `scheduleTimelines` warning, `amendments=[]`.
- **DTA plain-language integration test:** Distinguishes **missing library test code (e.g. C-peptide)** from **USDM placeholder code (`C17649`)**.

### D7.2 — Non-Organiser Evaluation Harness
- Calibrate `T_REUSE`/`T_MODIFY` on a checked-in public manual sample (`tests/fixtures/manual_match_sample.yaml`, ~15–20 public pairs) — **zero organiser-only dependency**.
- **`CARD-501 V1→V2` regression assertions:** `AMD-01-C1..C6`, `ENC-02A`, `ECI-EX-07` (`<20 → <25`), `EP-11` = `Added`, `ACT-13` removed from `ENC-06` only, `HYKM` = `New` (`SDTM FA`), all 13 narrative sections (incl. `9.2.4`, `HR 0.83→0.84`, `13%→11.5%`, `24→28 mo`, `42→47 mo`, `2,100→2,300`), and `footnote (e)` verified as *unchanged* parser regression.
- **Citation faithfulness:** `100%` of surfaced `ask_ai` citations must survive the Post-Run Verifier.

### D7.3 — CI & Docker Smoke Test Checklist
- **CI (`.github/workflows/ci.yml`):** `ruff` + `tsc --noEmit` + `vite build` + `pytest` + data-prep/image anti-leak scan (as root, incl. `*.zip`) + non-root `appuser` read/read-only check on `/app/data/ps03` + default `LLM_MODE=off` and `PORT=10000` Docker smokes. Full layer tarball `unzip -l` checks are deferred to packaging hardening (Issue #35).
- **Manual pre-submission smoke (`docker compose up --build`, no `.env`):**
  1. `GET /api/v1/health` → `200`, non-root UID, writable `/data/trialforge.db` (WAL), `dataset_present: true`.
  2. `find /app /data \( -iname '*organiser*' -o -iname '*organizer*' -o -iname '*traceability*' -o -iname '*.zip' \)` (run as root) → **0 lines**.
  3. End-to-end `CARD-501`: inspect 8 artifacts + `DTA` 4-line card + lineage click-through → `V1→V2` diff → `R12` `ChangeRequest` → `Approve` + `audit_events` → download `.xlsx` bundle.

### D7.4 — Timeline & Hackathon Packaging
- **Stage 01 · Ideate (deadline 24/31 Jan 2027):** Time-box to the **5-slide abstract deck** + minimal Slice 2 proof (`CARD-501` eCRF + Collation + `V1→V2` diff + DTA summary + `VER-01..09`).
- **Stage 02 · Build (15 Feb–14 Mar 2027):** Full 8-artifact polish, `R12`, chaos fixtures, CI/Docker hardening, ~3–5 min live demo script. *(3 scored private attempts + functional check.)*

---

## 8. Locked Team Decisions & Intentional Cuts (Ponytail)

### Locked Team Decisions (Confirmed 2026-12-25)
1. **Raw PS-03 `.zip` in git:** Keep `materials/ps03/*.zip` tracked in git; block it from the final runtime image and runtime — allow it **only** into the throwaway `data-prep` Docker stage and `scripts/prepare_data.py` allow-list extractor (CI asserts zero forbidden files and zero `*.zip` in `/app` and `/data`).
2. **`DTA` Open-Label blinding (`VER-08`):** Keep the Library template text verbatim and attach an explicit conflict warning for reviewer sign-off (do not auto-rewrite).
3. **Human review approval scope:** Row-level `Approve` only, with computed artifact-level status rollup.
4. **DTA Excel plain-language tab:** Include a `Reviewer_Summary` tab in the exported DTA `.xlsx` alongside the 8 verbatim Library sheets.
5. **Untracked `.agents/` directory:** Deleted (repo kept clean before implementation PRs).

### Locked Team Decisions (Updated 2026-12-30)
6. **No `golden_cache/` / no `cached` mode:** TrialForge must run real AI work when `LLM_MODE=live` and deterministic Python when `LLM_MODE=off` — never replay pre-recorded AI outputs committed in git. Runtime caching (if used during a live session) stays ephemeral inside `/data/cache/` or memory.
7. **`LLM_MODE` is strictly backend-controlled:** Configured via `LLM_MODE` env var / `.env` / `config/trialforge.yaml` (default `"off"` — quoted for YAML 1.1). The UI displays the active mode as a read-only badge and never escalates to `live`.
8. **Render Free Tier + startup behavior:** Deploy on Render Free Tier with ephemeral `/data/` (resetting on sleep/restart/redeploy is acceptable). Sanitized `data/ps03/` (**30 allow-listed files:** 7 Library pairs, 7 protocol pairs, 2 Collation List examples + `manifest.json`) is baked read-only into the image via the throwaway `data-prep` Docker stage (`dataset_present: true`). On boot, TrialForge should only load Library files / register sample protocols — heavy study builds and LLM agents run **only** on explicit user action.

### Explicitly Cut / Deferred (Prevent Bloat)
- **No** `golden_cache/` / committed LLM response replay cache.
- **No** Neo4j, Qdrant/Chroma, Redis, Celery, LangGraph, CrewAI, AutoGen, `litellm`, or `defusedxml`.
- **No** multi-version Library conflict resolution (all versioned rows are `1.0` today).
- **No** `DTA Parties` sheet (Library README explicitly says none exists).
- **No** separate LLM call on Cross-Study Comparison (`D5.4` is deterministic).
- **No** free-text NL parser for `R12` in P0 (structured `ChangeRequest` form only).
- **No** full-blown EDC rule execution engine (synthetic fixture unit tests only).
- **No** `mypy --strict` gate during Stage 01 (`ruff` + `tsc --noEmit` + `pytest` first).
