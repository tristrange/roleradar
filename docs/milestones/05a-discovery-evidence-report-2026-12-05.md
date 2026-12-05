# M05A. Discovery evidence and detail consistency — completion report (2026-12-05)

Branch `feat/m05a-discovery-evidence` from `main@771b259` (M06A.1 merged),
with Sol's approved [M05 design](05-discovery-dashboard.md) and
[M05A brief](05a-discovery-evidence.md) committed first (`bcc7f4a`) so the
planning baseline is preserved in branch history. Implements **M05A only**
(no M05B/C/D behavior). Synthetic fixtures only; no provider requests were
made; the scheduler remains stopped; the seven-day operational evaluation is
untouched.

## 1. Implementation summary

- **Slice 1 — shared conservative place matcher** (`roleradar/catalog/workplace.py`,
  `place_verdict`): supported workplace text is split into alternative place
  components (`/ ; +` newlines, "or"/"eller"/"alternative"/"also possible");
  within a component, comma-separated segments carry address hierarchy (a
  segment naming an explicit non-Denmark geography taints partial matches
  before it). Matching normalizes case, Unicode (NFKD fold: æ→ae, ø→o, å→a),
  whitespace and dash delimiters, then requires a whole-phrase match of a
  configured municipality or an explicitly supported spelling on token edges
  (`(?<![\w-])…(?![\w-])`), so street names (`Lyngbyvej 20, Aarhus`,
  `Lyngby-vej 20`), substrings in other localities (`New Copenhagen, Alaska`),
  near/exclusion phrasing (`near Copenhagen`), broad qualifiers (`Copenhagen
  area`, `Greater Copenhagen`) and contradictory localities cannot qualify.
  Danish district suffixes (`København K`) and genuine multi-location
  alternatives (`Copenhagen / Stockholm`, `Stockholm (alternative: Lyngby)`)
  are preserved; a full place-name match still qualifies under a configured
  entry (`Berlin, Germany` with `area=["Berlin"]`). Verdicts stay distinct:
  `in_area` / `outside_area` (supported place evidence establishes an outside
  locality) / `unresolved` (broad regions, bare remote wording, near-only or
  otherwise ambiguous text, candidate restrictions, undefined evidence). The
  source-aware primary/alternate workplace mapping (provider-kind field
  semantics) is unchanged; `live/geo.py` (`area_match`,
  `explicit_geo_mismatch`) and `catalog/geo.py` (`matches_area`/`area_match_hit`)
  now delegate to the same matcher and the same non-Denmark token list, so the
  Careers Denmark Copenhagen scope requires an evidenced in-area workplace
  while the broader Denmark search keeps unresolved workplaces and supported
  Danish alternatives. The remote eligibility classifier is untouched. Live
  query scopes, allowlists, accounting, embargoes and no-store/transient rules
  are unchanged — the matcher replacement adds zero provider requests.
- **Slice 2 — corrected evidence labels** (`roleradar/catalog/ranking.py`,
  rules `m06a.7-2026-12-05`): `work_mode` is recorded among the explanation
  unknowns whenever the mode is unknown (including a supported in-area
  workplace, and an out-of-area workplace, which now yields the new
  `local_outside_mode_unknown` signal); the displayed uncertainty is
  recomputed from that one consistent unknowns list (no sort dimension added);
  clearly outside-area onsite/hybrid and unresolved workplace/eligibility rows
  are capped at `uncertain` (out of `plausible`/`strong`); confirmed
  Denmark-ineligible remote stays `low`; `strong` additionally requires a
  KNOWN work mode even when the profile prefers its geographic signal;
  explicit `employment_type` provider claims are explained separately from
  title-derived signals via a structured `EmploymentBasis` (no string
  sniffing). Occupational tiers, the 7-element sort key and the identity
  tie-break are unchanged; deterministic ties preserved.
- **Slice 3 — list/detail agreement** (`roleradar/api/`): every `Job` row (list
  and detail) carries the typed `workplace` verdict
  (`in_area`/`outside_area`/`unresolved` + contributing municipality, field,
  source, evidence). `GET /jobs/{id}` gains opt-in `presentation=list`
  (headline, dates, source actions, geography, workplace and ranking all use
  the same qualifying projection as the list row at one clock; a row that no
  longer qualifies answers **409** with `error=not_in_discovery_feed` and an
  explicit `inspect_path`) and `presentation=inspect` (all retention-visible
  evidence, labelled); omitted presentation keeps the legacy detail contract.
  Aliases and content-free handles stay resolvable in every presentation
  (content-free = 200 explicit unavailable, never 409). The frontend drops its
  raw-text area guess and renders the server verdict; opening a row requests
  `presentation=list` and carries `order` + `availability`; the 409 state
  offers an explicit retained-inspection action.
- **Slice 4 — population wording**: the list count is the active query's
  `/jobs.total` only ("N in view", page ranges); the area/remote/inspection
  notes and the summary bar label catalog-wide totals explicitly as
  unfiltered with their availability scope ("Catalog-wide, unfiltered
  normal-discovery totals (not this filtered list)…", "Catalog-wide inventory
  — unfiltered… availability as of <clock>"). OpenAPI `view` description,
  `config.example.toml`/`config.py` `[area]` comments, DEVELOPMENT.md and
  ARCHITECTURE.md describe the actual matcher and presentation behavior.

## 2. Synthetic before/after evidence (regression tests reproduce each issue first)

- `tests/test_m05a_workplace.py` (matcher entry points): before the fix,
  `Lyngbyvej 20, Aarhus`, `New Copenhagen, Alaska`, `near Copenhagen`,
  `Copenhagen area`, `Greater Copenhagen` all returned `in_area` (substring),
  and `Hovedstaden` returned `outside_area`; after, they are
  `outside_area`/`unresolved` as specified, while `Copenhagen, Denmark`,
  `København K`, `Kongens Lyngby, Denmark`, `Lyngby-Taarbæk`/`Lyngby Taarbæk`,
  `Høje-Taastrup`, `Copenhagen / Stockholm`, case/Unicode variants and the ATS
  alternate workplace stay `in_area`.
- `tests/test_m05a_catalog.py` (seeded synthetic DB): the false-match rows stay
  out of `view=local` in BOTH orders and are `outside_area` in the summary and
  the ranking geography dimension (`local_outside` / `local_outside_mode_unknown`),
  never plausible/strong; list rows carry the typed verdict; `presentation=list`
  reproduces the list row field-for-field at one clock in both orders, including
  a vacancy with a stale higher-authority board occurrence plus a fresh
  qualifying occurrence (discoverable headline from the qualifying one; the
  stale one stays visible, labelled `stale`, in inspection); a detail request
  after qualification disappears returns 409 + inspect path; alias and
  content-free/retention-suppressed handles resolve in every presentation;
  legacy detail unchanged.
- `tests/test_m05a_ranking.py`: the reproduced label issues (out-of-area hybrid
  junior full-time → was `plausible`; in-area unknown mode omitted `work_mode`
  from unknowns; profile preferring `local_area_mode_unknown` gave `strong`
  with unknown mode) are fixed; rules version `m06a.7-2026-12-05`, 7-tuple sort
  key, identity ties and newest-first analog preserved.
- `tests/test_m05a_live.py` (mocked MCP, zero real requests): the Careers
  Denmark copenhagen scope filters out `Lyngbyvej 20, Aarhus` and
  `New Copenhagen, Alaska` (evidenced in-area required), keeps
  `Copenhagen / Stockholm` and `København K` as `area`; the denmark scope keeps
  the rejected local match labelled `unresolved` and foreign-only rows
  excluded; live ranking uses the same verdicts (`local_outside_mode_unknown`
  etc.), `work_mode` appears in unknowns, and unknown remote eligibility is
  preserved.
- Frontend `App.test.tsx` (synthetic mock API): filtered local/remote/inspect
  lists incl. zero matches use only the active `/jobs.total` ("12/1/0/26 in
  view"), the summary chips carry the visible unfiltered label, the detail
  request is `/jobs/{id}?order=…&presentation=list`, the 409 state shows the
  retained-inspection action, and rows/detail show the server verdict copy
  ("outside area" badge; "in area (Copenhagen) — via location_text, source
  freehire").

## 3. Verification (exact commands, all run on this branch)

- `uv run ruff format --check` — clean (170 files). `uv run ruff check` — all
  checks passed. `uv run mypy` — no issues in 49 source files (strict).
- `uv run pytest` — **789 passed** against the disposable migrated PostgreSQL
  (`roleradar_test`) on the clean-checkout file set (721 pre-existing + 68 new
  M05A cases, incl. 7 added with the Codex review resolutions). Note: the
  pre-existing stale `" 2"` duplicate files in the working tree are untracked,
  were already broken at `771b259` (e.g. `App.test 2.tsx` predates the M06A
  `order` param; `test_m03c_* 2.py` predates the M04A
  `ats_rules`→`ats_profiles` rename), and are left untouched; with them
  present the local run shows exactly those 3 pre-existing failures, identical
  to `main`.
- Frontend (from `frontend/`): `npm run typecheck` clean; `npm test` **47
  passed** (44 pre-existing + 3 new M05A cases); `npm run build` production
  build succeeds.
- Rendered inspection with synthetic data only: seeded a disposable
  `roleradar_m05a_demo` database (30 synthetic example-domain vacancies incl.
  the false-match rows and a stale row), served the production build via
  `uv run python -m roleradar serve --port 8123` against it (demo DB dropped
  afterwards; no private catalog, provider or scheduler involved), and drove
  the preview browser: at **1280×800** the Local view shows "14 in view", the
  scope note with labelled unfiltered totals, no false-match rows; a filtered
  search for `lyngbyvej` shows "1 in view" with the server-driven "outside
  area" badge and the detail dialog "outside area — via location_text, source
  freehire". At **390×844** and **320×700** there is no page-wide horizontal
  scroll (`scrollWidth == innerWidth`), controls wrap, and the detail dialog
  shows "in area (Copenhagen) — via location_text, source freehire". (The
  list starting below the fold at 390 px is the pre-existing layout item the
  M05 design assigns to M05B — out of M05A scope.)
- CLI form used throughout: `uv run python -m roleradar ...`. No live provider
  action, no scheduler start, no new provider requests.

## 4. Preserved behavior (explicitly checked)

Genuine multi-location vacancies (`Copenhagen / Stockholm`, ATS
`allLocations`/`secondaryLocations` alternates) stay in-area; unknown
evidence stays browsable and uncertain; confirmed remote eligibility and the
configured municipality list (incl. a reconfigured `area=["Berlin"]`) behave as
before; retention visibility, transient live privacy/expiry, request
accounting and embargoes, stable distinct-ID pagination and the universal
newest-first default are unchanged (covered by the pre-existing M03/M04/M06
suites, all green). Corrections apply consistently to retained and transient
ranking (same `assess_vacancy` / `place_verdict`).

## 5. Review

Two-axis self-review (standards + spec) was run against `771b259...HEAD` before
handing back; substantive findings were resolved in `45dda3a` (typed verdict
literals, cached matcher patterns, structured employment basis, visible
unfiltered-inventory labelling, content-free/retention-suppressed presentation
coverage).

Codex's PR review (three P2 findings) was resolved in a follow-up commit, each
reproduced by a new regression test first:

- `GET /jobs/{id}?presentation=inspect&order=relevance` with `availability`
  omitted now assesses the FULL retention-visible projection (scope
  `inspect`), matching the headline/workplace resolution, instead of the
  qualifying-only projection (`roleradar/api/app.py`).
- The folded Danish `ø` district suffix (`København Ø`) is recognized in
  whole-place-name checks, so an ATS alternate workplace
  `Stockholm, København Ø, SE` qualifies via the Danish alternative
  (`roleradar/catalog/workplace.py`).
- A remaining address hierarchy that supplies only a country
  (`near Copenhagen, Denmark`, `Greater Copenhagen, Denmark`, bare
  `Denmark`) stays `unresolved` instead of `outside_area` — a country suffix
  names no locality (unknown beats unsupported, AGENTS.md data invariants).

Remaining gates: owner authorization for merge. M05B/C/D are not started.
