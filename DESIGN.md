# TrialForge — Design System

> **Status:** Proposed v0.1 — visual direction and UI guidance  
> **Purpose:** Single source of truth for generating and refining TrialForge screens in Google Stitch and other design tools.  
> **Product context:** Novartis NEST 3.0 · PS-03 — AI-Powered Study Build from Digital Protocol to CRF and SDTM  
> **Companion documents:** `AGENTS.md`, `docs/PRODUCT_BLUEPRINT.md`, `docs/WIREFRAMES.md`

---

## 1. Visual identity

### 1.1 Design intent

TrialForge is a clinical study specification intelligence workspace. It helps specialist teams translate digital protocols into connected, reviewable study specifications, reuse approved standards, inspect provenance, verify consistency and understand amendment impact.

The interface should feel like **clinical intelligence presented with the care of a research editorial tool**: precise, composed, quietly confident and human. It is professional software for people working with complex study data—not a hospital administration portal, consumer wellness app or generic AI dashboard.

The visual identity must communicate:

- **Trust without sterility:** warm, considered surfaces rather than an all-white hospital aesthetic.
- **Precision without intimidation:** dense structured information with clear hierarchy and calm spacing.
- **Intelligence without spectacle:** AI assistance is visible through evidence, explanations and useful actions—not glowing gradients, chat-first layouts or decorative AI motifs.
- **Accountability:** source, version, status, uncertainty and reviewer decisions are always legible.
- **Continuity:** the eight artifacts belong to one connected study, not eight unrelated generator pages.

### 1.2 Atmosphere

- **Density:** 6/10 — balanced professional workspace. Tables can be information-dense, but surrounding context and action areas should breathe.
- **Layout variance:** 5/10 — mostly predictable grids with deliberate asymmetry in overview and detail screens.
- **Motion:** 2/10 — restrained, functional transitions only.
- **Personality:** clinical, thoughtful, editorial, grounded, mature.
- **Overall impression:** a modern clinical research operations studio, not a medical device interface.

Avoid visual clichés: no green-and-white hospital theme, no bright blue SaaS gradient, no purple AI glow, no glassmorphism, no oversized rounded cards, no decorative medical crosses, DNA helixes or stock doctor photography.

---

## 2. Color system

Use the approved warm-neutral and aubergine palette consistently. Color is semantic: every token has a defined job. Do not invent additional accent colors for individual screens.

### 2.1 Core palette

| Token | Hex | Role |
|---|---|---|
| Ink Aubergine | `#24232D` | Primary navigation, high-emphasis headings, dark structural surfaces |
| Warm Porcelain | `#F3EEE7` | Main application canvas and page background |
| Soft Porcelain | `#FAF8F4` | Raised content surfaces, tables and panels |
| Muted Terracotta | `#A65F58` | Primary action, selected navigation marker, focused/high-priority interactive state |
| Eucalyptus | `#78877C` | Positive/complete/verified states and quiet secondary accent |
| Sandstone | `#D8C5AE` | Borders, separators, subtle selected backgrounds and supporting highlights |

### 2.2 Neutral text and surface roles

| Token | Suggested value | Role |
|---|---|---|
| Primary text | `#292832` | Main headings, table values and important labels |
| Secondary text | `#625F60` | Descriptions, supporting copy and metadata |
| Muted text | `#716C69` | Timestamps and low-priority metadata; never use for essential information without checking contrast |
| Canvas | `#F3EEE7` | App background |
| Surface | `#FAF8F4` | Cards, table bodies, dialogs and side panels |
| Subtle surface | `#EDE6DD` | Quiet grouping, hover and selected row backgrounds |
| Border | `#D8C5AE` | Structural dividers and input outlines |
| Dark surface | `#24232D` | Sidebar and selected dark regions |
| Text on dark | `#F7F2EB` | Text/icons on Ink Aubergine |

These are semantic starting values. If a combination fails WCAG 2.2 AA, adjust the foreground or background while preserving the palette's character. Do not assume a muted color is accessible simply because it looks readable.

### 2.3 Semantic status colors

Status must never be communicated by color alone. Pair color with a visible label and, where useful, a small icon.

| Meaning | Treatment | Usage |
|---|---|---|
| Approved / verified / complete | Eucalyptus with a very light eucalyptus-tinted surface | Confirmed positive state only |
| Needs review / attention | Muted amber, e.g. `#A87535`, on a pale warm surface | Action required, not necessarily an error |
| Blocked / failed / critical | Muted red, e.g. `#A6534F`, on a pale red surface | A real blocker or failed operation |
| Draft / pending / generating | Neutral sandstone/ink treatment | In-progress or undecided states |
| Superseded / archived | Low-emphasis neutral treatment | Historical state, not active work |

Do not use terracotta as a generic warning color: it is the primary action accent. Do not use eucalyptus to imply that AI-generated content is clinically approved.

### 2.4 Color application rules

- The left global navigation may use Ink Aubergine as its dominant surface. Keep the main workspace warm and light.
- Main canvas uses Warm Porcelain; content surfaces use Soft Porcelain.
- Terracotta is reserved for the most important action and a small number of selected/focus states. Avoid large terracotta panels.
- Eucalyptus is a supporting semantic color, not a replacement for the old generic green-and-white medical theme.
- Sandstone defines structure without heavy gray borders.
- Avoid pure black, pure white as the dominant canvas, saturated green, electric blue, violet, neon, gradient fills and colored shadows.
- Never place small muted text on a similarly toned surface. Verify text contrast for each actual pairing.

---

## 3. Typography

### 3.1 Typeface roles

Use a clean, contemporary sans-serif system:

- **Primary UI:** Geist Sans. If unavailable in the design tool, use Satoshi or a close neutral grotesk.
- **Numeric / technical:** Geist Mono for IDs, code-like values, timestamps, version labels and dense numeric columns.
- **No serif in application UI.** This is a data-heavy software workspace, not a report cover.

Do not use Inter as the default design shortcut. Avoid mixing more than two type families.

### 3.2 Type scale

| Role | Size | Weight | Guidance |
|---|---:|---:|---|
| Page title | 26–30 px | 600 | One per page; concise |
| Section title | 17–20 px | 600 | Clear grouping |
| Panel title | 14–16 px | 600 | Compact and scannable |
| Body | 14 px | 400 | Default reading size |
| Table content | 13–14 px | 450–500 | Dense but legible |
| Labels / metadata | 12 px | 500 | Do not shrink essential labels below this |
| Eyebrow | 11 px | 600 | Short uppercase section marker only |
| Technical ID | 12–13 px | 500 | Geist Mono; preserve exact characters |

Use weight and spacing to establish hierarchy rather than making every heading large. Body copy should use comfortable line height (1.45–1.6). Avoid long lines; aim for roughly 60–80 characters in explanatory text.

### 3.3 Data typography

- Align numeric columns consistently; use tabular numerals.
- Use monospace selectively for identifiers such as `CARD-501`, `VS.TEMP`, `BRTHDTC`, version strings and machine-readable codes.
- Do not render codes as if they were human-readable descriptions. Show the code together with its decoded name/label when available.
- Preserve exact source identifiers and casing.

---

## 4. Layout and spatial system

### 4.1 Application shell

Design desktop-first for a typical 1440 px viewport, while remaining usable at 1280 px and tablet widths.

- **Global sidebar:** approximately 232–248 px wide; full-height; Ink Aubergine surface.
- **Top bar:** approximately 64–72 px high; search, global actions and profile/persona control.
- **Main content:** flexible, with a comfortable maximum width around 1440 px.
- **Page gutters:** 28–36 px on desktop; reduce progressively on tablet.
- **Grid:** 12-column or clear two/three-region layout. Prefer explicit grid relationships over arbitrary positioning.
- **Right rail:** use only when it adds contextual value; allow content to grow and scroll rather than clipping it inside a fixed-height card.

The shell should include global navigation for Dashboard, Studies, Global Library, Comparisons, Review and Settings. Within a study, show the study-specific navigation: Overview, Protocol, Study Build, Lineage, Change Impact, Review and Ask AI. Avoid duplicating navigation labels or using both “Data Lineage” and “Lineage” for the same module.

### 4.2 Spacing

Use a consistent 4 px base spacing scale:

- 4 px: icon-to-label micro spacing.
- 8 px: compact control and metadata spacing.
- 12 px: related content.
- 16 px: standard component gap.
- 24 px: panel internal spacing.
- 32 px: section separation.
- 40–48 px: major page group separation.

Do not compress complex tables and forms by reducing text to 9–10 px. Create hierarchy through grouping, column alignment, sticky headers and progressive disclosure.

### 4.3 Surfaces and elevation

- Prefer subtle 1 px borders and tonal surface changes over heavy shadows.
- Use elevation only to establish hierarchy (menus, dialogs, floating detail panels).
- Cards should have restrained corner radii (8–12 px); avoid pill-shaped everything and oversized 24–40 px card rounding.
- Dense data regions should often be flat table surfaces separated by dividers rather than nested cards.
- Use whitespace to distinguish sections, not decorative containers around every metric.

### 4.4 Responsive behavior

- At widths below 1024 px, collapse or make the sidebar compact and reduce secondary columns.
- Below 768 px, stack multi-column content into a single readable column; convert tables to intentionally designed row details or horizontal scrolling only when necessary.
- Keep primary actions reachable and preserve context while scrolling.
- Never allow text, controls, table actions or status labels to clip or overlap.
- Touch targets should be at least 44 × 44 px where practical.

---

## 5. Component language

### 5.1 Navigation

- Sidebar labels are concise, left aligned and consistently spaced.
- Active item uses a quiet surface/marker treatment with terracotta as a small accent, not a full bright block.
- Icons are simple line icons with consistent stroke weight.
- Persona switcher is a real dropdown control. Avatar initials must be optically centered inside the avatar circle.
- Five core personas: Clinical Data Manager, Clinical / Medical Expert, Central Monitor, Statistician and Trial Lead.
- Vendor Manager is a specialist DTA reviewer role/filter, not a sixth core persona by default.

### 5.2 Buttons

- **Primary:** Muted Terracotta fill with a legible light label. One primary action per major region.
- **Secondary:** quiet surface or transparent fill with Ink text and Sandstone border.
- **Tertiary:** text action for low-priority navigation.
- **Destructive:** muted red treatment; require clear wording and confirmation for irreversible actions.
- Button height: generally 36–40 px; compact table actions may be 32 px.
- Use action verbs: “Generate draft”, “Compare versions”, “Open review”, “Approve item”.
- Avoid vague labels such as “Continue” when a more specific action is possible.
- Keep Export, Regenerate and other secondary actions in a contextual menu when they compete with the main task.

### 5.3 Inputs and filters

- Label above input; helper/error text below.
- Use clear focus states, visible labels and meaningful empty/disabled states.
- Search fields should include a clear placeholder and preserve entered text.
- Filters should be named and removable; selected filters must be visible.
- Version selectors should show the full context, e.g. “Protocol v2.0 · Amendment 1”.
- Do not rely on placeholder text as the only label.

### 5.4 Tables

Tables are a core interface pattern in TrialForge. Treat them as primary work surfaces, not decorative dashboard widgets.

- Use stable column widths and alignment; right-align numeric values where appropriate.
- Keep column headers visible while scrolling long tables.
- Provide row hover, selected and keyboard-focus states.
- Keep row heights around 44–52 px for standard tables; allow taller rows for wrapped descriptions.
- Include clear empty, loading, error and no-results states.
- Provide explicit row actions such as “Open” or a well-labelled action menu.
- Use otherwise wasted horizontal space for meaningful information (e.g. reuse classification, issue count or last updated), not blank padding.
- Do not hide essential actions in hover-only controls.
- For high-density tables, preserve at least 12 px labels and 13 px values.

### 5.5 Cards and metric summaries

Use cards for a small number of meaningful summaries, not as a default wrapper for every section.

- Metric cards must have a label, a value and, where needed, a denominator or time/context.
- Avoid unsupported or decorative percentages. Prefer “30 of 35 activities mapped · 5 unresolved” over “86% mapped”.
- Make actionable metrics clickable and state what opens.
- Keep metric cards visually quiet; do not use four competing saturated colors.

### 5.6 Status indicators

Every status indicator must expose:
1. a text label;
2. a consistent visual treatment;
3. optional icon/dot as a redundant cue.

Build and review status are separate dimensions:

- `build_status`: Not started, Generating, Draft, Failed, Superseded.
- `review_status`: Pending, Needs review, Changes requested, Approved, Blocked.

Never collapse these into one ambiguous badge. A generated draft can still be awaiting review. A failed build is not “Needs review”. A successful generation is not approval.

### 5.7 Artifact detail and provenance

Artifact detail pages should make the content inspectable and reviewable.

Each component should expose, as applicable:
- stable component ID and human-readable label;
- artifact/form/field/check/report context;
- source protocol element and section;
- source protocol version;
- Global Library item and identifier, if reused;
- classification: Reused, Reused with modification or New;
- match score only when computed and calibrated;
- rationale and evidence;
- validation findings and unresolved questions;
- reviewer status and decision history.

Do not invent match scores, counts, source references or approval states for visual mock data. Label sample data as illustrative when it is not computed from source materials.

### 5.8 Review controls

- Present the content and evidence before the decision actions.
- Accept, reject, edit, reclassify, request clarification and comment must be distinct actions.
- Record reviewer, timestamp, decision and rationale in the activity/history view.
- Avoid making “Approve” the dominant action when evidence or validation is unresolved.
- Review queues must only contain items that are actually reviewable. Do not queue a not-yet-generated artifact for review.

### 5.9 Graphs and lineage

- Use a restrained node-and-edge visual language with clear labels and directional meaning.
- Distinguish protocol elements, library items, artifacts and derived components by shape or small category marker—not color alone.
- Edge labels should describe the relationship: “derived from”, “scheduled at”, “maps to”, “validates”, “depends on” or “reused from”.
- Provide a table alternative for exact, searchable bidirectional traceability.
- Selecting a node/row should reveal source IDs, version, evidence and downstream links.
- Do not use a graph as the only way to inspect lineage.

### 5.10 AI assistance

AI is a supporting capability, not the visual identity of the product.

- Use a contextual side panel or inline assistance where the user is already working.
- Answers should cite protocol sections, structured IDs and artifact components.
- Visually distinguish source facts, inferred suggestions, unresolved ambiguity and reviewer-approved content.
- Show uncertainty plainly. “Not found in the supplied protocol” is preferable to a fabricated answer.
- No glowing AI orbs, animated gradients, purple chat panels or chat-first replacement of structured workflows.
- AI must not silently approve, overwrite or mutate approved content.

---

## 6. Screen-specific direction

These rules supplement the information architecture and wireframes in `docs/PRODUCT_BLUEPRINT.md` and `docs/WIREFRAMES.md`. Do not invent new modules or alter product scope while styling.

### 6.1 Dashboard and Studies

- Lead with study identity, active protocol version and actionable readiness.
- Use a readable study table for the portfolio; reserve cards for a few cross-study metrics.
- Attention items must link directly to the relevant study, artifact or review task.
- Distinguish build progress from review progress.
- Never show fictional portfolio counts as real system state.

### 6.2 Study Overview

- Header: study ID, title, therapeutic area, protocol version and amendment context.
- Use a balanced two-region layout: study/protocol snapshot and next actions/review queue.
- Keep readiness metrics traceable to the underlying list.
- Recent activity should show meaningful events, actor and time.
- A right-side review queue must grow to fit content or scroll; never clip the final action.

### 6.3 Protocol Explorer

- Use a three-region layout where space permits: protocol outline, selected section/content, element details.
- Clearly distinguish human-readable ICH M11 content from structured USDM representation.
- Display coded elements with their code and decode/name; include relevant `extensionAttributes` when available.
- Show source section, stable identifier, version and downstream lineage.
- Parsing warnings and ambiguous interpretation should be visible but not styled as confirmed clinical errors.

### 6.4 Study Build

- Present all eight artifacts in a structured table with separate build and review status.
- Include issue count, dependencies/readiness and last generated version/time where available.
- Primary action: generate or regenerate selected content, with prerequisites visible.
- Keep the artifact table scannable and use an explicit “Open” action.
- Preserve prior generated and reviewed versions.

### 6.5 Artifact Detail

- Main region: artifact-specific table/editor.
- Context region: selected component details, evidence, library match and lineage.
- Include filters for New, Modified, Reused, unresolved, warnings and review state.
- eCRF forms must expose Global Library candidacy as a separate Yes/No field where applicable.
- Edit Check test cases must be clearly distinguished from source library rule rows.
- DTA review should start with a plain-language vendor view; template ID, unresolved placeholders and missing test-code prompts should be visible. Technical detail remains available on demand.

### 6.6 Change Impact

- Show source and target protocol versions clearly (e.g. CARD-501 V1.0 → V2.0, Amendment 1).
- Use Added, Removed, Modified and Unchanged as semantic diff categories.
- Present the changed protocol element, evidence and affected artifacts together.
- Regeneration preview must show proposed changes before replacing drafts.
- Counts must be computed from the actual diff. Until then, use explicit placeholders or label examples as illustrative.
- Preserve historical versions and reviewer decisions.

### 6.7 Lineage

- One module named **Lineage**, with Graph and Table views.
- Graph is for visual exploration; Table is for exact search and auditability.
- Use consistent node categories and labelled edges.
- Highlight missing/ambiguous links as unresolved, not as silently omitted relationships.

### 6.8 Review

- Consolidated queue grouped/filtered by study, artifact, reviewer role, priority and status.
- Each item shows why it needs review, evidence, provenance, validation findings and impact.
- Do not create contradictions between the dashboard KPI, queue count and artifact table.
- Use exact state vocabulary from the product blueprint.

### 6.9 Ask AI

- Contextual, evidence-first study assistant.
- Use citations and links to the source section, protocol element or artifact component.
- Include a visible “why this answer” / evidence affordance.
- Show missing or ambiguous information explicitly.
- Keep structured data and review workflows accessible; the chat must not become the entire application.

---

## 7. Data integrity and content rules

Visual mockups must preserve the distinction between source data and illustrative examples.

- Use the actual study identifiers and therapeutic-area descriptions supplied in the project materials.
- Example CARD-501 context is Cardiovascular; do not relabel it Oncology.
- Preserve identifiers such as `VS.TEMP`, `VS.SYSBP`, `DM.BRTHDAT` and SDTM target `BRTHDTC` where those examples are used.
- Do not substitute dataset/domain codes for variable identifiers.
- Do not fabricate protocol facts, visit timing, endpoint values, library matches, test code or DTA terms.
- Do not present sample counts, percentages, match scores or review totals as computed output unless backed by implementation/data.
- Do not imply that a library candidate has been promoted to the Global Library.
- Do not imply that generated specifications are regulatory-approved, validated or ready for production EDC use.
- Never expose organiser-only traceability material in product UI, runtime workflows or evaluation flows unless competition rules explicitly permit it.
- Do not show real participant/patient data.

When a mockup needs sample content, use clearly marked illustrative values and keep them internally consistent across related screens.

---

## 8. Accessibility and interaction quality

Target WCAG 2.2 AA for core text and controls.

- Normal text contrast: at least 4.5:1.
- Large text contrast: at least 3:1.
- Non-text controls and meaningful graphical objects: at least 3:1 against adjacent colors.
- Never rely on color alone for status, selection, warnings or graph categories.
- Keyboard focus must be visible and not clipped.
- Controls need clear labels and predictable focus order.
- Provide accessible names for icon-only buttons.
- Keep essential content at 12 px or larger; body text defaults to 14 px.
- Respect reduced-motion preferences.
- Use motion only to communicate state or continuity; no perpetual shimmer/pulse on static data.
- Loading states should resemble the actual content skeleton; error messages should be actionable and close to the affected component.
- Empty states should explain what is missing and the next useful action.

---

## 9. Motion and micro-interactions

Motion should be quiet and purposeful.

- Standard transitions: 140–220 ms with ease-out or a subtle spring.
- Use opacity and transform for transitions; avoid animating layout dimensions.
- Button press: subtle tactile feedback (e.g. 1 px translation or slight tonal shift).
- Dropdowns and side panels: short fade/translate transitions.
- Table row selection: immediate, clear, low-motion state change.
- Graph focus: gentle emphasis on the selected node and connected edges.
- Generation: show explicit progress and stage labels; do not rely on an endless spinner.
- Do not animate every card, number or icon.
- Do not use infinite shimmer/pulse on completed content.
- Respect reduced-motion settings and keep all information available without animation.

---

## 10. Responsive and state coverage

Every screen generated for TrialForge should include the relevant states, not only the ideal populated view.

Where applicable, design:
- default/populated;
- loading or generating;
- empty/no results;
- failed generation or validation;
- needs review;
- blocked by dependency;
- approved;
- stale/superseded;
- narrow viewport.

State changes must preserve context and explain what happened. A failed action should not silently erase the last valid draft. A superseded artifact remains inspectable as history.

---

## 11. Stitch generation instructions

When using Google Stitch, treat this document as the visual source of truth.

1. Read this file before generating a screen.
2. Reuse the same palette, typography, spacing, component shapes and status semantics across every screen.
3. Generate screens as parts of one coherent desktop application—not independent landing-page concepts.
4. Start with the global shell and Study Overview/Study Workspace, then extend the same system to Protocol, Study Build, Artifact Detail, Change Impact, Lineage, Review and Ask AI.
5. Use realistic clinical-study workflow content from the project materials. Mark uncomputed values as illustrative or pending.
6. Preserve the product boundaries and terminology in `AGENTS.md` and `docs/PRODUCT_BLUEPRINT.md`.
7. Do not invent new features to fill whitespace. Prefer a quieter layout over decorative filler.
8. After generating, inspect alignment, clipping, contrast, table readability, responsive behavior and consistency with this document.
9. If a design decision conflicts with this document, prefer this document unless a reviewed product decision changes it.

### Suggested first Stitch prompt

> Design the TrialForge Study Overview / Study Workspace as a premium clinical study specification intelligence application. Follow the repository's DESIGN.md exactly. Use Ink Aubergine (#24232D) for the global sidebar, Warm Porcelain (#F3EEE7) for the main canvas, Soft Porcelain (#FAF8F4) for content surfaces, Muted Terracotta (#A65F58) sparingly for primary actions, Eucalyptus (#78877C) for verified positive states, and Sandstone (#D8C5AE) for borders and quiet structure. Use Geist Sans with Geist Mono for identifiers and numeric metadata. The interface should feel like clinical intelligence with research-editorial restraint—not a generic hospital dashboard or AI SaaS template. Include the global navigation, study context, five-persona switcher, CARD-501 Cardiovascular · Protocol v2.0 (Amendment 1), study readiness, protocol snapshot, next actions, artifact status and recent activity. Use separate build_status and review_status indicators. Keep all labels readable, status cues non-colour-only, and every panel free of clipping. Do not invent factual metrics; mark any sample counts as illustrative.

---

## 12. Governance and change control

This is a living design specification, not a claim that every screen has already been implemented.

- Product behavior and required modules are governed by `docs/PRODUCT_BLUEPRINT.md`.
- Structural layout and screen-level information hierarchy are governed by `docs/WIREFRAMES.md`.
- Agent operating rules and competition boundaries are governed by `AGENTS.md`.
- This file governs visual language, interaction styling, accessibility and screen-generation consistency.
- When a visual rule changes, update this document through a reviewed pull request.
- Do not use visual polish to conceal unresolved product, data or workflow decisions.
