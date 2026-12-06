# M05B. Browse, For You and Operations — completion report (2026-12-05)

Branch `feat/m05b-discovery-experience` from `main@188c70e` (M05A merged).
Commits: `617afba` (backend: `view=combined` + the two M05A workplace-matcher
follow-ups), `6eebc11` (frontend app shell and experience), plus this report.
Implements **M05B only** — no M05C/M05D behavior, no application tracking, no
new providers, no LLM inference, no scheduler startup. Synthetic fixtures
only; no provider requests were made; the scheduler remains stopped; the
seven-day operational evaluation is untouched.

## 1. Implementation summary

**Backend** (`roleradar/api/app.py`, `roleradar/catalog/workplace.py`):

- `GET /jobs` gains `view=combined`: the union of the existing local
  predicate (onsite/hybrid/unknown-mode with a supported in-area workplace)
  and the remote predicate (remote AND not explicitly Denmark-ineligible,
  unknown eligibility included), evaluated inside the same single authorized
  read projection, with unique canonical IDs before count, order and
  pagination — identical to the other views. Bare requests and
  `all`/`local`/`remote` are unchanged (422 on unknown values as before).
  Explicit remote incompatibility and out-of-area/unresolved/contradictory
  workplaces stay out of `combined` and remain accessible in `all`.
- **Follow-up 1 (contradictory country):** within one comma-separated
  component, a *later* segment naming an explicit non-Denmark **country or
  region** now taints even a whole place-name match in an earlier segment, so
  `Copenhagen, Sweden` / `København, Sverige` / `Copenhagen, Alaska` are
  `outside_area` instead of `in_area`. Configured foreign municipalities stay
  legitimate (`Berlin, Germany` under `area=["Berlin"]` still qualifies — the
  municipality's own name is a known foreign locality), comma-separated
  **city** alternatives stay alternatives (`Copenhagen, London, Berlin`
  keeps qualifying, as the M04F live tests document), and genuine ATS
  alternate workplaces (`Stockholm, København Ø, SE`) are preserved.
- **Follow-up 2 (newline alternatives):** alternative components are now split
  on the *raw* text's newlines before whitespace normalization, so
  `Copenhagen\nStockholm` is assessed as two alternatives (in_area) instead of
  one run-together phrase (was outside_area). Regression-tested in
  `tests/test_m05b_workplace.py`.

**Frontend** (`frontend/src/`, React + TypeScript + CSS, no new dependencies):

- **App shell and destinations** on the existing root + query-state model (no
  router): Browse = the bare URL (All scope, universal newest-first default
  preserved); For You = `?dest=foryou`, initially Combined + `order=relevance`
  (an explicit `view`/`order` in the URL overrides the defaults); Live search =
  `?dest=live`; Operations = `?dest=ops`. Semantic nav with real links and
  `aria-current`. Old links and query values keep working. Any result-query
  change resets page and selection; the query is kept while a detail is open;
  browser Back/Forward restore the committed URL (debounce is cancelled on
  popstate); a stale out-of-range page is recovered by URL *replacement* at
  the last valid page (empty result resets to page one).
- **For You copy:** discloses "standard relevance ordering" when the returned
  assessment reports the neutral profile (`profile_source=default`),
  personalized copy for a private profile, and generic relevance copy for an
  empty/failed query (no row assessment). A link opens the same scope in
  Browse newest-first.
- **Rows and detail:** one semantic `<ul>` of compact rows (title action
  first, employer · location second, then mode / eligibility / workplace
  uncertainty, one explicit date with provider date precision, source credit,
  compact relevance line) replaces the seven-column table. The detail is a
  focus-managed modal (focus on open, Tab containment, Escape + Close, inert
  background, focus restoration to the originating row — or to the results
  heading for direct links) with the supported original-listing / apply
  actions on top (only their corresponding URLs; no false apply for
  listing-only evidence), a "Why this appears / Why ranked here" evidence
  section, and dates / raw claims / provenance behind disclosures.
- **Operations / Live search:** runs, source health, retention, inventory and
  API/health links load only while Operations is mounted (routine Browse/For
  You fetch just `/jobs` + `/catalog/summary`); the existing transient live
  controls mount only in Live search with their navigation-clearing, expiry
  and action gates unchanged (zero provider POSTs on navigation). Retained
  inspection is reachable from Browse's Filters and from Operations.
- **Design/accessibility:** system typography, one accent, warm-neutral light
  and slate dark CSS tokens for System/Light/Dark (only the validated enum is
  stored, in `localStorage["roleradar:appearance"]`, applied as
  `data-appearance` on `<html>`; System resolves via `prefers-color-scheme`),
  collapsible Filters with active count and Clear all, semantic landmarks,
  named controls, `role=status` result count with page range (no stale counts
  while loading), distinct no-catalog vs no-matches states with next actions,
  visible focus, ≥40px primary touch targets, reduced-motion support, wrapping
  long text with no page-wide horizontal scroll at 320 CSS px.

## 2. Verification (exact commands, all run on this branch)

- `uv run ruff format --check` / `ruff check` on all tracked `roleradar/` +
  `tests/` files — clean (110 files). `uv run mypy` — no issues in 49 source
  files (strict).
- `uv run pytest` — **838 passed, 3 failed** against the disposable migrated
  PostgreSQL (`roleradar_test`). The 3 failures are exactly the pre-existing
  broken *untracked* `" 2"` duplicate files (`test_m03c_* 2.py`), identical on
  `main@188c70e`; a clean checkout (and CI) is green. New M05B coverage: 29
  tests —
  `tests/test_m05b_workplace.py` (both matcher follow-ups incl. preserved
  foreign-municipality/ATS/city-alternative cases) and
  `tests/test_m05b_combined.py` (combined membership in both orders, unique
  canonical IDs incl. a two-occurrence vacancy, unknown-eligibility inclusion,
  exclusion set reachable in `all`, bare/all/local/remote unchanged, q /
  source / work_mode filters, inspect mode with a labelled stale row, stable
  disjoint pagination pages, 422 on bad view).
- Frontend (from `frontend/`): `npm test` — **46 passed** (the suite was
  rewritten for the new shell; all prior behaviors are covered — views, search
  debounce + back-nav, pagination + heading focus, inspect toggle, counts,
  error retry, empty states, day precision, outside-area/unresolved labels,
  old URLs, M06A ordering, 409 inspect path, live lookup/search incl. zero
  POSTs on navigation, expiry, clear semantics — plus new M05B cases:
  destinations, For You defaults/neutral/empty copy, no diagnostics fetch on
  Browse/For You, modal focus/Escape/Tab-containment/focus restoration/
  direct links/inert, listing-only evidence, stale-page recovery, slow
  response without stale results, appearance persistence). `npm run build` —
  production build succeeds. `npm run typecheck` — clean on a clean checkout;
  locally the only errors are the 4 pre-existing ones in the untracked stale
  `src/App.test 2.tsx` (already broken at `main`).
- **Rendered production build** with synthetic data only: seeded a disposable
  `roleradar_m05b_demo` PostgreSQL (27 synthetic example-domain vacancies:
  in-area onsite/hybrid/unknown, outside-area, contradictory-country,
  near-only, newline and slash alternatives, remote eligible/unknown/UK-only,
  day-precision dates, a stale inspect-only row, a very long Danish title and
  employer), migrated it, and served the built frontend via
  `ROLERADAR_DATABASE_URL=... uv run python -m roleradar serve --port 8123`
  (demo DB dropped afterwards; no private catalog, provider or scheduler
  involved), driving the preview browser:
  - Viewports (populated default list, collapsed filters): **320×700** —
    `scrollWidth == innerWidth == 320`, no horizontal overflow, first title
    visible (top 480 < 700); **390×844** — no overflow, first vacancy title
    at top ≈ 384 px, i.e. **inside the initial 390×844 viewport**; **768×1024**
    and **1280×800** — no overflow (first title top ≈ 252 at 1280). Long-text
    row at 320 (`?q=payments`): still `scrollWidth == 320`, wraps.
  - Both appearances: light `body` background `rgb(246,245,241)`, dark
    `rgb(18,22,27)`; System follows `prefers-color-scheme` (verified both
    ways via the browser override); the in-app Appearance select stores only
    the enum (`localStorage["roleradar:appearance"]` = `dark` persisted across
    a reload, select shows `dark`).
  - Destinations: For You at `?dest=foryou` requested `view=combined&order=relevance`
    ("1–19 of 19 matching jobs", personalized-profile note, "Browse the same
    scope newest-first" link); empty For You shows the generic relevance copy
    + the no-matches state; Operations shows the labelled unfiltered inventory
    ("27 retained vacancies", "26 in the normal discovery feed (unfiltered)",
    availability as-of clock), runs, source health, municipalities, API
    docs/health links and the retained-inspection action; Live search renders
    the allowlisted board/search controls.
  - Fetch isolation (performance resource entries after a fresh load, then
    Browse → For You → scope/search changes): only `/jobs` and
    `/catalog/summary` — **no** `/ingestion-runs`, `/sources` or `/live/*`.
    Visiting Live search and back produced only the read-only GETs
    `/live/boards` and `/live/search-sources` — **zero provider POSTs** on
    mounting or navigation.
  - Detail modal in the rendered browser: opens focused (`role=dialog`),
    background `.app` inert, original listing + apply links with their
    corresponding URLs only, "Why this appears", disclosures for raw evidence;
    Tab stays inside the dialog; Escape closes and restores focus to the
    originating row (`job-row-27`); history Back closes the dialog and Forward
    reopens it; a direct `/?job=1` link opens it and Close falls back to the
    results heading.
  - CLI form used throughout: `uv run python -m roleradar ...`.
- Synthetic screenshots (all example-domain data) are committed under
  [assets/m05b/](assets/m05b/): desktop 1280 light/dark Browse, For You,
  Operations, Live search, detail; 1280×800 dark; tablet 768×1024; phone
  320×700, 390×844 light/dark, combined, detail, long-text.

## 3. Preserved behavior (explicitly checked)

Universal newest-first default and bare-request behavior unchanged
(`order=newest` sends no `order` param); opt-in relevance reuses the existing
deterministic M06A/M06A.1 assessment — no new recommendation engine;
transient live privacy (no-store, memory-only, navigation clearing, absolute
15-minute deadline incl. wake/BFCache), expiry, scoped evidence, request
accounting, embargo persistence, retention and existing source permissions are
untouched (covered by the pre-existing M03/M04/M06 suites, all green); stable
distinct-ID pagination, aliases and content-free handles, the 409
not-in-discovery-feed detail state and the legacy detail contract are
unchanged.

## 4. Design decisions

- Destinations live on the single root with a `dest` query param instead of a
  router: old URLs keep working, history semantics stay exactly the existing
  query-state model, and live results still clear on any params change.
- For You differs from Browse only through URL *defaults* (combined +
  relevance), so an explicit scope/order in a For You URL naturally overrides
  the initial scope, and the profile disclosure is derived from the returned
  assessment (`profile_source`) — generic copy when there is no assessment.
- Diagnostics mount only on Operations (component-level fetch gating), which
  is what makes "Browse/For You never fetch operational diagnostics" testable
  and true; the summary endpoint still supplies browse source names and the
  municipality list as the brief allows.
- The detail dialog is a single right-side full-height panel at all widths
  (full-height on phones by construction), built on the native dialog pattern
  with manual focus management; raw occurrence data stays behind disclosure.
- The matcher follow-up distinguishes country/region segments (qualifiers:
  taint) from city segments (alternatives: never taint), keyed off the
  project's own conservative non-Denmark token list, which keeps the
  documented legitimate cases (configured `Berlin`, ATS alternates,
  `Copenhagen, London, Berlin`) intact.

## 5. Remaining limitations

- jsdom cannot verify real layout, so responsive/appearance/overflow claims
  rest on the rendered preview-browser checks above (320/390/768/1280), not on
  unit tests; 1440 px could not be drawn by the desktop window in this
  environment, so "at least 1280" is evidenced at 1280 exactly.
- Live provider actions were not exercised (no provider requests by design);
  the Live search destination was verified with the server-resolved allowlist
  reads and the existing mocked-MCP suites.
- The neutral-profile ("standard relevance ordering") copy is unit-tested with
  a synthetic neutral assessment; the rendered demo used the local private
  profile, so it showed the personalized copy.
- The pre-existing untracked `" 2"` duplicate files remain broken and
  untouched (as at `main`).

## 6. Codex review of PR #21

Six P2 findings across four review rounds, all resolved with regression
tests (each reproduced before fixing):

1. Matcher: later-segment country taint must stop at a place boundary —
   `Copenhagen, Denmark, Stockholm, Sweden` / `Copenhagen, Stockholm, Sweden`
   stay in_area; `Copenhagen, Sweden` / `Copenhagen, Nørrebro, Sweden` still
   taint (`_later_segment_taint` + tests).
2. Modal focus trap must exclude closed-disclosure *contents* but keep their
   visible `<summary>` tabbable, and handle Tab/Shift+Tab from the dialog
   container itself.
3. Destination switching resets `page` in both the click handler and the
   generated nav URLs.
4. Stale-page recovery must pair each query with its own response — `useFetch`
   now drops the previous response during render when deps change (test fails
   on the old hook).
5. Closed-disclosure summaries stay in the tab cycle.
6. The For You "Browse the same scope newest-first" shortcut also resets
   page/selection.

CI on the final head (`a10ad3e`): `test`, `frontend`, CodeQL and all Analyze
checks pass. The stale `" 2"` duplicates that a directory-wide `git add`
briefly re-staged were removed from tracking again (untracked as at `main`),
which also fixed the frontend typecheck in CI.

Remaining gates: owner authorization for merge (not requested). M05C/M05D are
not started.
