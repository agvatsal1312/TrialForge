# TrialForge Product Blueprint

> Status: **Proposed v0.1 — for product review**
> This document defines the intended product experience, not a frozen implementation contract. Update it through PRs as the team learns from the challenge materials and prototypes.
> Visual direction: **clinical and professional**. Information density: **balanced**.

## 1. Product vision

TrialForge is an AI-assisted clinical study setup workspace that transforms a digital protocol into a connected, reviewable set of study specifications. It helps clinical study teams reuse standards, identify gaps, generate study-specific content, understand provenance, verify consistency and manage the impact of protocol changes.

It is not an EDC and does not collect participant data. Generated artifacts are drafts for qualified human review.

## 2. Product principles

1. **One study workspace:** the eight outputs are connected views of one study, not eight unrelated generators.
2. **Protocol-first:** every derived component should retain evidence of its protocol origin.
3. **Reuse before create:** search the applicable Global Library, explain matches, and create new content only when needed.
4. **Explainable assistance:** show match classification, score, rationale, source and uncertainty.
5. **Human accountability:** users can inspect, edit, accept, reject and reclassify generated content; record decisions.
6. **Consistency by design:** validate references and dependencies across artifacts.
7. **Role-relevant, shared truth:** personas get prioritised views over the same study data, not separate copies.
8. **Progressive disclosure:** plain-language summaries first; technical detail available on demand.
9. **Honest automation:** distinguish parsed facts, inferred suggestions, unresolved questions and reviewer-approved content.

## 3. Primary users and jobs

| Persona | Primary jobs in TrialForge |
|---|---|
| Clinical Data Manager | Build/review eCRF, collation, edit checks and DMP; resolve gaps and data-quality issues |
| Clinical / Medical Expert | Review clinical meaning, endpoints, assessments, medical alerts and protocol alignment |
| Central Monitor | Understand review reports, data signals, visit completion and critical data risks |
| Statistician | Inspect endpoints, SDTM structures, variables, analysis-relevant metadata and consistency |
| Trial Lead | See study readiness, outstanding decisions, amendment impact and cross-functional status |

Persona views are proposed filters, defaults and summaries. They must not hide important information or create separate sources of truth. **Vendor Manager** is also a workflow/reviewer role explicitly used for DTA review in the detailed guide; treat it as a specialist role/filter for transfer review, not as an additional core persona unless later user research justifies expanding the five-persona model.

## 4. Information architecture

### Global navigation
- **Dashboard** — portfolio-level overview, recent studies, pending reviews and issues.
- **Studies** — study catalogue and study creation/import entry point.
- **Global Library** — browse supplied reusable standards and metadata.
- **Comparisons** — cross-study comparison and shared/different components.
- **Review** — portfolio-wide review queue; entering from a study pre-filters it to that study.
- **Settings** — users, roles, configuration and application preferences (scope to be confirmed). Include configurable file names/paths, filters, thresholds, library matching settings and therapeutic-area-to-`LibraryLevel` mappings; do not hard-code these challenge-specific values.

### Study workspace navigation
- **Overview** — study identity, protocol versions, readiness, build status, issues and recent activity.
- **Protocol** — protocol summary, design, arms, epochs, endpoints, eligibility, visits and Schedule of Activities.
- **Study Build** — eight generated artifacts and their status.
- **Lineage** — one connected protocol/library/artifact relationship explorer with **Graph** and **Table** views. The table provides exact, searchable bidirectional traceability; the graph provides visual exploration.
- **Change Impact** — version comparison, impact assessment and regeneration.
- **Review** — consolidated review queue and decision history.
- **Ask AI** — evidence-grounded natural-language study assistant.

A screen may link to another module rather than duplicate its data. The same underlying component should have a stable identity wherever it appears.

## 5. Core study workflow

1. Select or import a study and protocol version.
2. Ingest the machine-readable USDM JSON and associate the human-readable ICH M11 document.
3. Inspect the parsed study overview and resolve ingestion warnings.
4. Review protocol design and SoA extraction.
5. Run study build to draft the eight artifacts.
6. Inspect library matches and gaps; review Reused, Reused with modification and New classifications.
7. Navigate protocol lineage and cross-artifact dependencies.
8. Run verification and resolve errors/warnings.
9. Route content to the relevant human reviewers.
10. Export approved/reviewed specifications and supporting traceability information.
11. When a protocol amendment arrives, compare versions, assess impact, regenerate affected drafts and review changes.

The user should be able to enter at different points (e.g. directly inspect an amendment or a generated artifact) without being forced through a rigid wizard.

## 6. Proposed screen specifications

### 6.1 Dashboard
**Purpose:** answer “What needs attention across my studies?”
- Study cards/table: study ID, therapeutic area, active protocol version, build status, review status and last activity.
- Attention panel: pending reviews, unresolved gaps, verification errors and amendment tasks.
- Quick actions: open study, import protocol, compare studies.
- Filters: status, therapeutic area, owner/persona and recent activity.

### 6.2 Studies
**Purpose:** find and manage studies.
- Searchable table with study ID/name, protocol version, status and owner.
- Create/import study action.
- Study row opens the corresponding workspace.
- Avoid treating each protocol version as a separate study; versions belong to one study.

### 6.3 Study Overview
**Purpose:** establish context and readiness.
- Study header with identifier, title, therapeutic area and protocol version selector.
- Readiness summary: artifacts generated/reviewed, unresolved gaps, validation status.
- Protocol snapshot: arms, epochs, endpoints, visit count and key dates where available.
- Work queue: next actions and reviewers.
- Recent changes/activity.

### 6.4 Protocol
**Purpose:** inspect what the protocol says.
- Left outline: ICH M11 sections / structured protocol sections.
- Main content: selected section with source text and parsed structured elements.
- Study design subviews: arms/epochs, objectives/endpoints, eligibility, interventions, visits and SoA.
- Source toggle/indicator: human-readable document vs USDM structured representation.
- Parsing warnings and unresolved interpretations are visible.
- Selecting an element reveals its identifier, source location and downstream links.

### 6.5 Study Build
**Purpose:** manage the eight outputs as one coordinated build.
- Eight artifact rows/cards show separate `build_status` (Not started, Generating, Draft, Failed, Superseded) and `review_status` (Pending, Needs review, Changes requested, Approved, Blocked) indicators, as defined in §8.
- Show dependency/readiness indicators, last generated version and issue count.
- Actions: generate all, generate selected, regenerate affected, open artifact.
- Generation must be repeatable and preserve prior reviewed versions.
- Do not imply approval merely because generation succeeded.

### 6.6 Artifact detail
**Purpose:** inspect and review a single output.
- Artifact-specific structured table/editor using the supplied workbook schema where applicable.
- Each component shows source protocol element, library origin, classification, match score, rationale and validation status.
- New eCRF forms expose a **Global Library candidate (Yes/No)** flag; candidacy is not automatic promotion.
- Edit Check details include test cases, visibly distinguished from source library rule rows because the supplied library does not provide those test cases.
- Filters for New/Modified/Reused, unresolved, warnings and reviewer status.
- Side panel or expandable details for lineage, dependencies and evidence.
- Reviewer actions: accept, reject, edit, reclassify, comment.
- Export action for the artifact.
- Maintain a clear distinction between source library rows and study-specific derived rows.

### 6.7 Lineage
**Purpose:** explore connected study concepts and answer “Where did this come from?” and “What depends on this?” through one workspace with **Graph | Table** views.
- **Graph view:** centre on a selected protocol element, artifact or library component. Node types may include protocol section/element, visit, activity, endpoint, library item, artifact, form, field, check, report and SDTM metadata.
- Edge labels describe actual relationships (derived from, scheduled at, maps to, validates, depends on, reused from).
- **Table view:** search by protocol section/element, artifact, form/field, activity ID or library ID; show both protocol → downstream components and artifact component → protocol/library provenance.
- Both views expose source identifiers, section labels, version, transformation/classification and review state.
- Filters and search apply across views; selecting a node or row opens its detail/evidence.
- Flag missing or ambiguous lineage explicitly. The graph is navigational and explanatory, not the sole source of truth.

### 6.9 Change Impact
**Purpose:** manage amendments and hypothetical changes.
- Select source and target protocol versions.
- Diff elements classified Added, Removed, Modified or Unchanged, with evidence and confidence/ambiguity.
- Impact panel lists affected artifacts/components, teams/personas and reason.
- Regeneration preview shows proposed changes before replacing current drafts.
- Preserve old version and reviewer decisions; require review of regenerated content.
- Support the required CARD-501 V1.0 vs V2.0 comparison and a hypothetical change scenario.

### 6.10 Review
**Purpose:** make human review manageable.
- Unified queue grouped by study, artifact, reviewer role, priority and status.
- Review item displays concise summary, source evidence, library provenance, impact and validation findings.
- Actions: accept, reject, edit, reclassify, request clarification and comment.
- Record reviewer, timestamp, decision and rationale.
- Include a concise DTA human-review view with technical detail available on demand.

### 6.11 Ask AI
**Purpose:** answer study-specific questions with evidence.
- Natural-language questions about protocol, visits, artifacts, lineage, library reuse, validation and changes.
- Answers cite protocol sections, structured IDs and artifact components.
- Show when information is unavailable or ambiguous; do not fabricate.
- Suggested prompts may be contextual (e.g. “Which forms are expected at Week 4?”).
- AI must not silently make approval decisions or modify approved content.

### 6.12 Global Library and Comparisons
**Global Library:** browse workbook content by artifact/domain, search, inspect LibraryLevel and relationships, view source metadata. Study-specific derived content must not silently mutate the global library. Therapeutic-area names in protocols do not necessarily equal `LibraryLevel` labels; support configurable many-to-many mappings and Global fallback rather than exact string matching.
**Comparisons:** compare selected studies for shared/different forms, fields, checks, mappings and library reuse. Explain that differences may be appropriate because protocols differ.

## 7. Artifact set

The Study Build module covers:
1. eCRF Specification
2. Collation List
3. Edit Check Specification
4. Data Management Plan
5. Data Transfer Agreement
6. Data Review Report List
7. CDASH Metadata
8. SDTM Metadata

The outputs must be connected through stable component IDs and traceability. Artifact-specific schemas and export formats are defined in the challenge materials and later feature specifications.

## 8. Status and terminology

Represent build and review as **orthogonal state fields**, not one mixed status enum.

- `build_status`: **Not started**, **Generating**, **Draft**, **Failed**, **Superseded**.
- `review_status`: **Pending**, **Needs review**, **Changes requested**, **Approved**, **Blocked**.

A generated draft can be awaiting review; a failed build can have no review state yet. Define valid transitions and whether review is tracked per row, section or artifact in the feature specification.

Do not conflate:
- generation status with review status;
- library similarity with reviewer approval;
- validation warning with a confirmed clinical error;
- a protocol fact with an AI inference.

A component may be generated successfully but still be unreviewed or blocked by a dependency.

## 9. Visual and interaction direction

- Clinical and professional, calm and trustworthy.
- Muted teal/green accent, warm off-white/neutral surfaces, restrained status colours.
- Balanced information density: enough structured information for specialists without overwhelming the page.
- Strong hierarchy, readable tables, clear labels and consistent spacing.
- Use status chips sparingly and consistently.
- Prefer tables for structured metadata; use cards for summaries and queues.
- Keep primary actions obvious; place advanced technical detail behind expandable panels.
- Desktop-first responsive web application; tablet usability is desirable.
- Accessibility: keyboard navigation, semantic labels, sufficient contrast and non-colour status cues.

## 10. Product boundaries

- TrialForge creates reviewable specifications; it is not a production EDC.
- No real participant data collection or patient-data workflow.
- No automatic clinical approval.
- No claim of regulatory validation or certified CDISC compliance without evidence.
- Optional interactive eCRF preview may be considered only after core artifact generation and review workflows.
- Knowledge graph, Ask AI and persona views must support actual user jobs rather than become disconnected demos.

## 11. Initial release slices

### Slice 1 — Study workspace foundation
Study list, study overview, protocol version selection, protocol summary and ingestion state.

### Slice 2 — First end-to-end evidence slice
Study Build status, eCRF draft, Collation List, library provenance, protocol lineage, a thin CARD-501 V1.0→V2.0 semantic-diff demonstration, concise DTA reviewer summary and lightweight Verification Diagnostics. This brings challenge-distinctive evidence forward for the Stage 01 abstract and Stage 02 demonstration.

**Slice 2 acceptance checks**
- Import CARD-501 V1.0 and V2.0 from the supplied USDM JSON and associated ICH M11 documents. Show the selected study version and report parse warnings.
- Generate a reviewable eCRF draft and Collation List for each version. Preserve library provenance and source protocol identifiers on derived components.
- Open a generated component and navigate to its protocol evidence and any matched library item. Show missing or ambiguous lineage explicitly.
- Compare V1.0 with V2.0 and show the changed protocol elements, affected generated components, and evidence for each reported change.
- Show a DTA reviewer summary with unresolved details called out. Export the first-slice artifacts with source and draft status information.
- Run deterministic checks for the first-slice references and mappings. Display failures and warnings without silently changing generated content.
- Provide a documented local startup path and one repeatable command or checklist that exercises the complete slice.

### Slice 3 — Connected study build
Remaining artifacts, cross-artifact dependencies, edit-check test cases and review queue.

### Slice 4 — Change and comparison depth
Complete CARD-501 amendment impact, hypothetical impact scenario and cross-study comparison.

### Slice 5 — Advanced intelligence and polish
Lineage graph enhancements, Ask AI, persona defaults, expanded DTA review and refined exports.

These slices are planning proposals, not a commitment to a particular technology stack or delivery schedule.

## 12. Open decisions

- Exact roles, permissions and whether multi-user collaboration is required for the demo.
- Whether generation is initiated per artifact, by dependency-aware batches, or both.
- Whether artifact editing is inline, spreadsheet-like, or a structured detail editor.
- Detailed review-state transitions beyond the locked row-level approval decision in `DESIGN_DOC.md` §8.
- Export formats and packaging.
- Which graph relationships are essential for the first release and whether Lineage should remain one tab with Graph/Table views.
- Whether Ask AI is global to a study or context-sensitive within each screen.
- How to present uncertainty and match scores without implying false precision.
- USDM version-diff canonicalization: how to ignore unstable synthetic wrapper IDs while detecting semantic changes in structured and narrative content.
- Normalization/validation policy for `SUPPxx` targets, DTA `=` versus SDTM `EQ` operators, unlinked DTA concepts, and Codelist/Unit disambiguation.
- Competition-rule-compliant handling of organiser-only traceability material; it must never enter product UI/runtime or evaluation workflows unless explicitly permitted.

Resolve these through prototypes and reviewed decisions. Do not silently treat an open question as settled.
