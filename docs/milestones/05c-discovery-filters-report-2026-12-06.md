# M05C. Discovery filters and a private Browse order — completion report (2026-12-06)

Branch `feat/m05c-discovery-filters` from `main@2aeb8c8` (M05B merged).
Commits: `c12a703` (backend + frontend implementation and tests), plus this
report and the doc updates. Implements **M05C only** — no M05D behavior, no
application tracking, no new providers, no LLM inference, no persistent
live-result caching, no scheduler startup. Synthetic fixtures only; no
provider requests were made; the scheduler remains stopped; the seven-day
operational evaluation is untouched.

## 1. Implementation summary

**Backend** (`roleradar/api/app.py`):

- `GET /jobs` gains four validated, bounded filters alongside the retained
  `q`, `view`, `source`, `work_mode`, `eligibility`, `availability`,
  `order`, `limit`, `offset`:
  - `role_family` — enum `software | ai_ml | data_engineering | adjacent |
    not_engineering | unknown`, derived by the SAME shared classifier as
    the relevance assessment (`classify_occupation`).
  - `seniority_signal` — enum `early | senior | unknown` (`classify_seniority`;
    a missing marker is unknown, conflicting markers abstain to unknown).
  - `employment_signal` — enum `full_time | other_known | unknown`
    (`classify_employment`: explicit structured `employment_type` provider
    claims take precedence over title wording; conflicts abstain to
    unknown).
  - `discovered_within_days` — enum `7 | 30` only (422 otherwise). The age
    filter reads the non-null `first_discovered_at` of the presented
    projection and keeps vacancies whose elapsed time since first discovery
    lies in the INCLUSIVE interval `[now − days, now]` ending at the request
    clock. Absent (no presented occurrence) and future discovery timestamps
    do not qualify; publication and later sightings stay independent facts.
  - All filters apply after the retention-visibility and availability
    projection and before the canonical total, ordering and pagination at
    the one clock/snapshot, so filtered membership and totals are identical
    under `order=newest` and `order=relevance` (asserted in tests). The
    source filter still only checks that the source occurs in the presented
    set — a multi-occurrence canonical vacancy is never reduced to one
    occurrence.
  - Assessment reuse: when `order=relevance` or any evidence filter needs an
    assessment, it is computed ONCE per matched vacancy and shared between
    the evidence filters (which read the profile-independent dimension
    VALUES) and the relevance ordering; the unfiltered newest-first path
    computes no assessment at all (white-box asserted by monkeypatching
    `assess_vacancy`).
  - Literal `q` contract unchanged: 1–100 chars, case-insensitive literal
    substring over the projected title/employer/location/geography, LIKE
    wildcards escaped (apostrophes, `%`, `_`, `*`, `\` match only
    themselves; Danish and English input both work).

**Frontend** (`frontend/src/`, React + TypeScript + CSS, no new
dependencies):

- All requested filter dimensions live in the compact Filters disclosure:
  Source (names only — no inventory numbers as filter results), Work mode,
  Denmark eligibility, Role family, Seniority signal, Employment signal,
  Discovery age, Inspect retained, Order, plus the Browse-default actions.
  Readable labels for the existing evidence categories with explicit
  Unknown choices; unset filters preserve unknown entries, a selected value
  is a visible narrowing.
- Active filters stay visible outside the collapsed disclosure as
  individually removable chips with a single Clear all; the Filters summary
  carries the active count; Search, the result range, empty/error/loading
  states are unchanged. The default (unfiltered) view renders no chip row,
  preserving the compact initial viewport.
- Scope coherence (M05B follow-up 4): mode choices offered depend on the
  geographic scope (Copenhagen area: no Remote; Remote: only Remote), the
  eligibility select is not offered in the Copenhagen area scope, an
  explicit Denmark eligibility choice narrows to remote mode plus that
  evidence (both chips visible), and a non-remote mode choice clears the
  eligibility constraint visibly. Geographic navigation that makes a
  constraint impossible clears it visibly (dismissable note) and keeps the
  compatible filters; a conflicting direct URL (e.g. `view=local&mode=remote`)
  gets a clear explanation with a "Remove incompatible filters" action (the
  API answers zero because both constraints must hold), and the exact
  constraint stays removable via its chip. Scope/search/filter/order changes
  reset page and selection as before.
- Private Browse order preference (`browseOrder.ts`, mirroring
  `appearance.ts`): a separate deliberate action ("Use current order as my
  Browse default" / "Reset saved Browse default") stores only the validated
  `newest`/`relevance` enum in `localStorage["roleradar:browse-order"]` on
  the loopback origin. Precedence: explicit `order` URL parameter (an
  explicit `order=newest` is kept in the URL as an override) > saved
  preference > universal `newest`. Simply changing the active sort never
  writes the preference. For You always requests relevance and Live search
  keeps its own transient order; neither reads the preference. Invalid
  stored values or throwing/unavailable storage fall back to `newest`
  without crashing. Browser storage holds only the two approved preference
  keys — no catalog or live data (asserted).
- URL state: new params `family`, `seniority`, `employment`, `age`,
  `eligibility` map to `role_family`, `seniority_signal`, `employment_signal`,
  `discovered_within_days`, `eligibility`; the debounced search and
  Back/Forward stay synchronized (a pending uncommitted search is dropped
  when history navigation restores the committed URL — the input now
  re-mirrors the URL on popstate), refresh restores the full filter state,
  and stale out-of-range pages recover via URL replacement with filters
  active.
- M05B follow-ups: (1) For You copy reflects the actual selected geographic
  scope and ordering ("For You shows Copenhagen area in relevance order
  …", "… newest first (catalog order)."); (2) the no-catalog empty state
  requires a successfully loaded summary that really reports zero
  vacancies — an unloaded/failed summary now shows a retryable note instead
  of "No vacancies collected yet"; (3) the footer now states that browsing
  the local catalog never contacts providers while an explicit Live search
  sends the necessary request parameters to the selected provider; (4)
  scope/mode/eligibility consistency as above; (5) global inventory and
  population counts stay in Operations — source filter options show names
  only.

## 2. Verification (exact commands, all run on this branch)

- `uv run ruff format --check` — clean (174 files). `uv run ruff check` —
  all checks passed. `uv run mypy` — no issues in 49 source files (strict).
- `uv run pytest` — **854 passed, 3 failed** against the disposable migrated
  PostgreSQL (`roleradar_test`). The 3 failures are exactly the pre-existing
  broken *untracked* `" 2"` duplicate files (`test_m03c_* 2.py`), identical
  on `main@2aeb8c8`; a clean checkout (and CI) is green. New M05C coverage:
  16 tests in `tests/test_m05c_filters.py` — the Danish/English/apostrophe/
  wildcard-like `q` matrix; each new filter incl. explicit Unknown values
  and claim precedence (claim > title, conflict → unknown); discovery-age
  boundaries (exactly 7d and 30d inclusive; 7d+1s, 30d+1s, absent, future
  excluded; old publication + recent discovery included, new publication +
  old discovery excluded); combined filters; identical membership/totals
  under both orders; stable disjoint pagination on the frozen snapshot in
  both orders; multi-source canonical rows under `source` (occurrences not
  reduced); retention suppression never feeding filters in either mode;
  inspect mode with the age filter; 422 on invalid enums/ages; bare-request
  defaults unchanged; assessment-reuse counts; detail scoping under
  filtered navigation.
- Frontend (from `frontend/`): `npm test` — **67 passed** (46 pre-existing +
  21 new M05C cases: query construction, every filter select → URL + API
  params, chips and individual removal, Clear all, Unknown narrowing with
  default preservation, counts agreeing with shown rows, eligibility→remote
  narrowing and its visible clearing, scope-switch visible clearing,
  conflicting-URL explanation + removal, refresh restore, out-of-range page
  with filters, Back/Forward with pending search + filter, slow-response
  isolation with filters, preference save/persist/reset/invalid/
  unavailable-storage/explicit-override/For-You+Live independence/storage
  allowlist, For You copy scope+order, failed-summary empty state, footer
  wording, source options without counts, plus review resolutions: filtered
  detail open with browser Back/Forward and focus restoration, and
  scope-dependent eligibility choices). `npm run typecheck` — clean on
  tracked files (the only errors are the 4 pre-existing ones in the
  untracked stale `src/App.test 2.tsx`, already broken at `main`).
  `npm run build` — production build succeeds.
- **Rendered production build with synthetic data only**: seeded a
  disposable `roleradar_m05c_demo` PostgreSQL (17 synthetic example-domain
  vacancies spanning families, seniority/employment evidence incl. unknowns,
  discovery ages 1–45 days, remote eligibility variants, outside-area,
  day-precision dates, a long Danish title and a stale inspect-only row),
  migrated it, and served the built frontend via
  `ROLERADAR_DATABASE_URL=... uv run python -m roleradar serve --port 8123`
  (demo DB dropped afterwards; no private catalog, provider or scheduler
  involved), driving the preview browser. Observed:
  - **1280×800** default populated list, collapsed filters: first vacancy
    title top = **252 px**, `scrollWidth == innerWidth == 1280`,
    "1–16 of 16 matching jobs"; footer shows the corrected privacy wording.
  - Filtered desktop: `?family=software&age=7` → "1–5 of 5 matching jobs",
    chips "Role family: Software ✕" / "Discovered in the last 7 days ✕",
    Filters (2); removing the family chip → `?age=7`, "1–8 of 8". The API
    over the same DB: `?role_family=software&discovered_within_days=7` →
    total 5 (same membership). Eligibility "Denmark-eligible" →
    `?age=7&eligibility=eligible&mode=remote` with visible Mode/Eligibility
    chips. Conflicting `?view=local&mode=remote&family=software` →
    explanation note + "No vacancies match the current filters." + chips;
    "Remove incompatible filters" → `?view=local&family=software`,
    "1–3 of 3". Switching from `?mode=remote&eligibility=unknown` to the
    Copenhagen area tab → `?view=local` + visible "Cleared for the
    Copenhagen area scope: work mode “Remote”, the Denmark eligibility
    filter …" note.
  - Preference in the rendered browser: Order → Relevance, then "Use
    current order as my Browse default" → `localStorage` keys exactly
    `roleradar:appearance`, `roleradar:browse-order` (= `relevance`), reset
    button appears; reload at the bare URL applies relevance (first row
    "Graduate Software Developer", no `order` in the URL); `?order=newest`
    overrides it (first row "Platform Engineer", stored value untouched);
    `?dest=foryou` still requests relevance ("For You shows Combined in
    relevance order personalized by your private profile …", "1–10 of 10").
  - Detail from the filtered list at 390 px: `?family=software&age=7&job=6`
    dialog open with inert background; Escape closes, URL and count
    restored, focus back on the originating row. Empty search
    `q=zzz-no-match` with filters active → "No vacancies match the current
    filters." + "Clear search and filters" + the exact constraint chips.
  - **768×1024** tablet default list: `scrollWidth == 768`, first title top
    = 294 px, "1–16 of 16 matching jobs"; filtered `?family=software&age=7`
    → "1–5 of 5 matching jobs" with both chips, no overflow.
  - **390×844** default list: first title top = **384 px** (inside the
    initial 390×844 viewport, same as M05B), `scrollWidth == 390`; filtered
    `?family=unknown&employment=unknown&seniority=unknown` → "1–1 of 1"
    ("Mystery Support Role") with three removable chips, no overflow;
    For You at 390 px: no overflow. **320×700**: `scrollWidth == 320`,
    first title top = 480 < 700, the unknown-evidence row visible by
    default.
  - Synthetic screenshots (all example-domain data) are committed under
    [assets/m05c/](assets/m05c/): desktop 1280 Browse and filtered;
    tablet 768 Browse; phone 390 Browse, filtered-unknowns, detail,
    For You; phone 320 Browse.
- CLI form used throughout: `uv run python -m roleradar ...`.

## 3. Preserved behavior (explicitly checked)

Universal newest-first default and bare-request behavior unchanged; opt-in
`order=relevance` reuses the existing M06A/M06A.1 assessment with no new
recommendation engine; the existing sort tuple and explanations are
untouched; transient live privacy (no-store, memory-only, navigation
clearing, 15-minute deadline), request accounting, embargoes, retention,
aliases/content-free handles, the 409 not-in-discovery-feed detail state,
stable distinct-ID pagination and all pre-existing suites remain green
(covered by the M03/M04/M05A/M05B/M06A suites above). No database migration,
no new integration, no provider request, no scheduler start.

## 4. Self-review resolutions

A two-axis review (standards + spec) was run against `2aeb8c8...HEAD` before
handing back; all substantive findings were resolved with regression tests:

1. **Spec C1 — "Not Denmark-eligible" was offered in Remote/Combined, where
   it can never match** (the Remote scope excludes explicitly ineligible
   roles; Combined narrows an eligibility choice to remote mode). The
   eligibility select is now scope-dependent: All offers all three values,
   Remote/Combined offer only confirmed or unknown (per the M05 design),
   Copenhagen area offers none; a conflicting direct URL
   (`view=remote&eligibility=ineligible`, or Combined + remote +
   ineligible) gets the standard explanation with the exact constraint
   removable. The scope-coherence rule is now ONE helper
   (`incompatibleConstraints`) shared by navigation clearing, the conflict
   explanation and the removal action, so the three paths cannot drift.
2. **Standards — duplicated label maps and enum arrays**: the human-readable
   filter labels now live once (the exported option lists in `FilterBar`)
   and the chips derive from them; the URL parser arrays are `as const` so
   the `types.ts` unions remain the contract; the backend computes one
   `needs_evidence` flag instead of repeating the disjunction.
3. **Spec A2 — scoped detail under filtered navigation** now has an
   automated frontend test (filters kept in the URL through detail open,
   Back and Forward, presentation=list request, inert background, focus
   restoration to the originating row).
4. **Spec A1 — tablet width**: 768×1024 was measured in the rendered build
   after the fixes (no overflow, first title at 294 px, filters + chips
   working); see §2.

## 4a. Codex review of PR #22

PR: https://github.com/tristrange/roleradar/pull/22 (head `e63cb0f`; CI
test/frontend/CodeQL/Analyze all green). Two P2 findings, both resolved with
regression tests and the threads marked resolved:

1. **Removing the Mode chip while an eligibility filter is active left the
   eligibility narrowing without its remote constraint.** Any UI path that
   removes work mode away from `remote` while an eligibility filter is set
   (the Mode chip, or "All modes" in the select) now clears the eligibility
   filter visibly with a note, so the request never carries an eligibility
   value without `work_mode=remote`.
2. **Resetting the saved Browse preference changed the effective order
   without resetting pagination.** The set/reset preference actions now
   reset `page` and `job` exactly like the Order control whenever the
   effective Browse order changes (no explicit `order` in the URL).

## 5. Remaining limitations

- jsdom cannot verify real layout, so responsive/overflow claims rest on the
  rendered preview-browser checks above (1280, 768, 390, 320). The preview
  desktop in this environment stopped re-drawing window sizes larger than
  the current one after the first pass (as 1440 px in M05B), so widths were
  measured one fresh tab per size; 1280×800, 768×1024, 390×844 and 320×700
  were each measured exactly.
- Live provider actions were not exercised (no provider requests by design);
  the Live search destination keeps its existing verified behavior and is
  unaffected by the Browse preference (unit-tested).
- The rendered demo used the local private profile, so For You showed the
  personalized copy; the neutral-profile copy is unit-tested.
- The pre-existing untracked `" 2"` duplicate files remain broken and
  untouched (as at `main`).
- Discovery-age filtering in the normal feed is bounded by the 7-day
  observation freshness window: a vacancy stays discoverable only while a
  qualifying occurrence is fresh, so ages beyond ~7 days are visible via
  re-sighted vacancies (first discovery old, last observation fresh) or in
  `availability=inspect` — both covered by tests.

## 6. Remaining gates

Codex review of the PR; owner authorization for merge (not requested, not
taken). M05D is not started. Independent owner ranking review and the
suitability-specific study remain open and do not gate this slice.
