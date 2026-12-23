# TrialForge Low-Fidelity Wireframes

> Status: **Proposed v0.1 — discussion draft**
> These are structural wireframes, not final visual designs. They establish information hierarchy, navigation and key interactions. Clinical/professional visual direction and balanced information density are assumed.

## 1. Global application shell

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ TrialForge       Search studies, artifacts, protocol elements...    Help  ○  │
│ View as: [Clinical Data Manager ▾]                                           │
├──────────────────┬───────────────────────────────────────────────────────────┤
│ OVERVIEW         │ Page title                                  Primary action│
│  Dashboard       │ Breadcrumb / study context                               │
│                  │                                                           │
│ WORKSPACE        │ Main content                                              │
│  Studies         │                                                           │
│  Global Library  │                                                           │
│  Comparisons     │
│  Review          │                                                           │
│                  │                                                           │
│                  │                                                           │
│                  │                                                           │
│                  │                                                           │
│                  │                                                           │
│                  │                                                           │
│  Settings        │                                                           │
└──────────────────┴───────────────────────────────────────────────────────────┘
```

Persistent shell:
- Left navigation for global modules.
- Top bar for global search, help and user/profile controls.
- Study context and study-specific navigation appear after entering a study.
- Main content area adapts to tables, diagrams and review panels.

## 2. Dashboard

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ Dashboard                                                   [+ Import study] │
│ Your study portfolio and items that need attention                           │
├──────────────────────────────────────────────────────────────────────────────┤
│ [Studies: 6] [Builds in progress: 2] [Pending reviews: 14] [Issues: 5]        │
├───────────────────────────────────────┬──────────────────────────────────────┤
│ YOUR STUDIES                          │ NEEDS ATTENTION                      │
│ Search...  Filter ▾                   │ • 4 eCRF items need review            │
│                                       │ • CARD-501 amendment impact pending  │
│ Study       Version  Build   Review   │ • 2 unresolved library gaps          │
│ CARD-501    V2.0     Draft   8 items  │                                      │
│ BRCA-304    V1.0     Ready   2 items  │ QUICK ACTIONS                        │
│ DIAB-401    V1.0     New     —        │ [Open study] [Compare studies]       │
│ PROS-302    V1.0     Review  3 items  │                                      │
├───────────────────────────────────────┴──────────────────────────────────────┤
│ RECENT ACTIVITY                                                              │
│ Study / action / actor / timestamp                                           │
└──────────────────────────────────────────────────────────────────────────────┘
```

Interactions:
- Select a study row to open its Overview.
- Select an attention item to open the relevant artifact/review/change context.
- Import study starts protocol ingestion; it does not create a separate workspace for every version.

## 3. Study Overview

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ Studies / CARD-501                                      [Compare versions ▾] │
│ CARD-501  •  Cardiovascular  •  Protocol V2.0 Amendment 1       [Study menu] │
├──────────────────────────────────────────────────────────────────────────────┤
│ Overview   Protocol   Study Build   Lineage [Graph | Table]                  │
│ Change Impact   Review   Ask AI                                             │
├──────────────────────────────────────────────────────────────────────────────┤
│ STUDY READINESS                                                              │
│ [5/8 artifacts drafted] [12 items to review] [3 validation warnings]         │
├───────────────────────────────────────┬──────────────────────────────────────┤
│ PROTOCOL SNAPSHOT                     │ NEXT ACTIONS                         │
│ Phase / arms / epochs                 │ 1. Review eCRF changes               │
│ Primary objective / endpoints         │ 2. Resolve new library content       │
│ Visits / SoA summary                  │ 3. Run consistency checks            │
│ Eligibility summary                   │                                      │
├───────────────────────────────────────┴──────────────────────────────────────┤
│ ARTIFACT STATUS                                                              │
│ eCRF Draft       Collation Draft       Edit checks Needs review              │
│ DMP Draft        DTA Draft             Reports Not started                   │
│ CDASH Draft      SDTM Draft                                                  │
├──────────────────────────────────────────────────────────────────────────────┤
│ RECENT CHANGES / REVIEW ACTIVITY                                             │
└──────────────────────────────────────────────────────────────────────────────┘
```

Interactions:
- Version selector changes the active protocol context.
- Readiness metrics link to filtered artifact/review lists.
- Protocol snapshot values link to the relevant Protocol subview.

## 4. Protocol explorer

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ CARD-501 / Protocol                                      [V2.0 ▾] [Compare]  │
├───────────────────┬──────────────────────────────────────┬───────────────────┤
│ PROTOCOL OUTLINE  │ SECTION CONTENT                      │ ELEMENT DETAILS  │
│                   │                                      │                  │
│ 1. Introduction   │ 1.3 Schedule of Activities            │ Element ID       │
│ 1.2 Objectives    │                                      │ Source section   │
│ 1.3 SoA           │ Visit      Screening  Day 1  Week 4   │ USDM identifier  │
│ 2. Study design   │ Activity A     X        X      X      │                  │
│ 3. Population     │ Activity B              X      X      │ Downstream links │
│ 4. Assessments    │ Activity C     X               X      │ [View lineage]   │
│                   │                                      │                  │
│ [Structured data] │ [Document view] [USDM view]           │                  │
├───────────────────┴──────────────────────────────────────┴───────────────────┤
│ Parsing notes / unresolved interpretation warnings                           │
└──────────────────────────────────────────────────────────────────────────────┘
```

Interactions:
- Select section, visit, activity, endpoint or criterion to inspect details.
- Toggle human-readable protocol and structured USDM representation.
- For coded USDM elements, show code together with its decode/name and relevant `extensionAttributes`; do not display a code alone as descriptive content.
- View lineage for the selected element.
- Do not invent missing visit timing; display unavailable/unspecified explicitly.

## 5. Study Build

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ CARD-501 / Study Build                      [Verify consistency] [Generate ▾]│
│ Build and review the connected study specifications                          │
├──────────────────────────────────────────────────────────────────────────────┤
│ Build status: 5 drafted • 2 need review • 1 not started                       │
│ Dependencies and source coverage: [View build diagnostics]                   │
├──────────────────────────────────────────────────────────────────────────────┤
│ ARTIFACT                  STATUS            ISSUES   LAST UPDATED             │
│ eCRF Specification        Draft             3        10:42                    │
│ Collation List            Draft             0        10:43                    │
│ Edit Check Specification  Needs review      4        10:44                    │
│ Data Management Plan      Draft             2        10:45                    │
│ Data Transfer Agreement   Draft             1        10:46                    │
│ Data Review Report List   Not started       —        —                        │
│ CDASH Metadata            Draft             2        10:47                    │
│ SDTM Metadata             Draft             3        10:48                    │
│                                                                              │
│ Select artifact to inspect →                                                 │
└──────────────────────────────────────────────────────────────────────────────┘
```

Interactions:
- Generate all or selected artifacts.
- Show prerequisites and dependency warnings before generation.
- Open artifact detail.
- Regeneration creates a new draft version and preserves reviewed history.
- Verification reports errors/warnings; it does not silently rewrite content.

## 6. Artifact detail and review

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ CARD-501 / Study Build / eCRF Specification             [Export] [Regenerate]│
│ 42 fields • 6 forms • Draft                                                   │
├──────────────────────────────────────────────────────────────────────────────┤
│ [All 42] [New 8] [Modified 12] [Reused 22] [Needs attention 3]               │
├──────────────────────────────────────────────────────┬───────────────────────┤
│ FORM / FIELD TABLE                                   │ COMPONENT DETAILS    │
│ Form      Field       Type      SDTM       Status    │ Field: VS.TEMP        │
│ VS        TEMP        Num       VSORRES    Reused    │                      │
│ VS        SYSBP       Num       VSORRES    Reused    │ Classification: Reused│
│ DM        BRTHDAT     Date      BRTHDTC    Reused    │ Match score: —       │
│ ...                                                  │ Rationale            │
│                                                      │ Protocol source      │
│                                                      │ Global Library candidate: Yes / No │
│                                                      │ Dependencies         │
│                                                      │ Validation results   │
│ Edit Check test cases (generated; separate from source library rule rows)   │
│                                                      │                      │
│                                                      │ [Accept] [Reject]    │
│                                                      │ [Edit] [Reclassify]  │
├──────────────────────────────────────────────────────┴───────────────────────┤
│ Review comments / decision history                                           │
└──────────────────────────────────────────────────────────────────────────────┘
```

Interactions:
- Select a component to open provenance and source evidence.
- Filters show reuse classes and unresolved issues.
- Reviewer decisions are recorded at the supported component/section level.
- Export includes the reviewable specification; do not imply it deploys to an EDC.

## 7. Lineage — Graph and Table

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ CARD-501 / Lineage                    [Graph | Table] [Search nodes...]      │
├──────────────────────────────────────────────────────┬───────────────────────┤
│                                                      │ SELECTED NODE        │
│       [Protocol activity] ──scheduled at── [Visit]   │ Visit: Week 4        │
│               │                         │            │ USDM ID              │
│            informs                    expected by    │ Source protocol      │
│               │                         │            │                      │
│          [eCRF field] ──maps to── [CDASH variable]    │ Related artifacts    │
│               │                         │            │ [Open eCRF]          │
│            checked by                 maps to        │ [Open SDTM]          │
│               │                         │            │ [View lineage]       │
│          [Edit check]              [SDTM variable]   │                      │
│                                                      │                      │
├──────────────────────────────────────────────────────┴───────────────────────┤
│ Legend: protocol • library • artifact • review • dependency                  │
└──────────────────────────────────────────────────────────────────────────────┘
```

Interactions:
- Search and filter node/edge types.
- Select node to inspect evidence and linked components.
- Open the same component in its artifact detail view.
- Traceability must remain available as a table/list for accessibility and exact identifiers; graph is not the only navigation method.

## 8. Change Impact

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ CARD-501 / Change Impact                                                     │
├──────────────────────────────────────────────────────────────────────────────┤
│ Compare protocol versions                                                    │
│ [V1.0 ▾]  →  [V2.0 Amendment 1 ▾]                      [Run comparison]      │
├──────────────────────────────────────────────────────────────────────────────┤
│ [Added —] [Removed —] [Modified —] [Unchanged —] (computed semantic diff)   │
├───────────────────────────────────────┬──────────────────────────────────────┤
│ PROTOCOL CHANGES                      │ DOWNSTREAM IMPACT                    │
│ Removed: ACT-13                       │ eCRF: [computed] components          │
│ Added: Visit 2A / ENC-02A and ACT-35  │ Collation: [computed] mappings      │
│ Modified: EP-11; EX-07 threshold;     │ Edit checks: [computed] rules       │
│ target-event increase                │ DMP: [computed] review items         │
│ Evidence / amendment details          │ SDTM: 1 metadata component           │
├───────────────────────────────────────┴──────────────────────────────────────┤
│ [Preview regenerated drafts] [Regenerate selected]                           │
└──────────────────────────────────────────────────────────────────────────────┘
```

Interactions:
- Inspect evidence for each diff classification.
- Select affected outputs and preview proposed changes.
- Regenerate only selected affected drafts.
- Keep old versions and require human review of regenerated content.
- Provide a separate guided hypothetical-change scenario.

## 9. Review queue

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ Review queue                                        [My items] [All items]   │
├──────────────────────────────────────────────────────────────────────────────┤
│ Filters: Study ▾  Artifact ▾  Persona ▾  Priority ▾  Status ▾                 │
├──────────────────────────────────────────────────────────────────────────────┤
│ ITEM                         STUDY       TYPE       REVIEWER       STATUS    │
│ New eCRF field: TEMP         CARD-501    New        Data Manager   Pending   │
│ DTA lab units                CARD-501    Modified   Vendor Manager Pending   │
│ Endpoint mapping             BRCA-304    New        Statistician   Pending   │
│ Medical alert threshold      DIAB-401    Modified   Medical Expert Pending   │
├──────────────────────────────────────────────────────────────────────────────┤
│ Selected item: summary • evidence • rationale • impact                       │
│ [Accept] [Reject] [Edit] [Reclassify] [Comment]                               │
└──────────────────────────────────────────────────────────────────────────────┘
```

Interactions:
- Queue is filterable by reviewer role and study.
- Every decision records actor, time and rationale.
- A concise DTA review summary links to full transfer specification.

## 10. Ask AI

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ CARD-501 / Ask AI                                                            │
├──────────────────────────────────────────────────────────────────────────────┤
│ Ask about this study...                                                      │
│                                                                              │
│ Suggested: Which forms are expected at Week 4?                               │
│            What changed between V1.0 and V2.0?                                │
│            Which new fields have no library match?                           │
│                                                                              │
│ Answer: The Week 4 visit includes ...                                        │
│ Sources: Protocol §1.3 • USDM Encounter ID ... • Collation row ...            │
│ [Open protocol source] [Open artifact]                                       │
│                                                                              │
│ [Type a question..............................................] [Ask]        │
└──────────────────────────────────────────────────────────────────────────────┘
```

Interactions:
- Answers cite protocol sections, USDM IDs and artifact components.
- Missing evidence or ambiguity is stated plainly.
- AI cannot approve content or silently change artifacts.

## 11. DTA human-review view

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ Data Transfer Agreement / Reviewer summary                     [Full detail] │
├──────────────────────────────────────────────────────────────────────────────┤
│ Template ID: [template identifier]                                          │
│ Vendor / transfer type / frequency / format                                 │
│ Unresolved placeholders: [list / count]                                     │
│ Missing test code: [prompt reviewer to confirm or supply code]               │
│ Tests and concepts included                                                  │
│ Visits and timepoints                                                       │
│ Unit conversions / reconciliation                                            │
│                                                                              │
│ ATTENTION REQUIRED                                                           │
│ • Confirm unit conversion for concept X                                      │
│ • Vendor visit mapping unresolved                                            │
│                                                                              │
│ [Accept] [Request changes] [Open technical specification]                    │
└──────────────────────────────────────────────────────────────────────────────┘
```

## 12. Cross-study comparison

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ Study comparison                                                             │
│ [DIAB-401 ▾] vs [CARD-501 ▾]                              [Compare]          │
├──────────────────────────────────────────────────────────────────────────────┤
│ [Shared components] [Differences] [Library reuse] [New content]              │
├──────────────────────────────────────────────────────────────────────────────┤
│ Component        DIAB-401                  CARD-501                           │
│ Form             DM (reused)               DM (reused)                       │
│ Visit schedule   Study-specific           Study-specific                    │
│ Endpoint         HbA1c                     Cardiovascular event              │
│ Edit check       ...                       ...                               │
└──────────────────────────────────────────────────────────────────────────────┘
```

Comparison must explain differences rather than treating all differences as defects.

## 13. Global Library

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ Global Library                                  [Search library...]          │
├──────────────────────────────────────────────────────────────────────────────┤
│ [eCRF] [CDASH] [Edit Checks] [DMP] [DTA] [Reports] [SDTM]                   │
│ Protocol therapeutic area → configurable one-or-more LibraryLevel mappings;  │
│ Global fallback applies. Do not assume exact string matching.                │
├──────────────────────────────────────────────────────────────────────────────┤
│ Item ID      Name / Description         LibraryLevel   Used by studies       │
│ ...          ...                        Global         ...                   │
│ ...          ...                        Therapeutic    ...                   │
│                                                                              │
│ Selected item: schema • source workbook • linked items • usage               │
└──────────────────────────────────────────────────────────────────────────────┘
```

## 14. Open wireframe questions

- Should the Study Build list be the default landing page after opening a study, or should Overview remain the landing page?
- Should the right-side component detail panel be a drawer, a persistent split panel or a dedicated route?
- Should review decisions be made at row/component level, section level, or both?
- Should Ask AI be a dedicated workspace, a global side panel, or both?
- Which graph node types and relationships are essential for the initial demo?
- How should the app represent generated vs reviewed vs approved versions?

Resolve these through review and lightweight clickable prototypes before implementation.
