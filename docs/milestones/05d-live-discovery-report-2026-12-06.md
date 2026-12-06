# M05D. Live search presentation — completion report (2026-12-06)

Branch `feat/m05d-live-discovery` from `main@3a03694` (M05C merged). All
changes are frontend-only: the M04E/M04F/M06A.1 live API contracts
(`GET /live/boards`, `GET /live/search-sources`, `POST /live/lookup`,
`POST /live/search`), transport limits, accounting, pacing, writer locks,
embargo recovery, no-store and the 15-minute lifetime model are untouched and
re-exercised unchanged. Implements **M05D only**, plus the three M05C
follow-ups. No provider requests were made — all rendered evidence uses a
loopback synthetic fixture server standing in for the API and providers; the
scheduler remains stopped; the seven-day evaluation is untouched.

**Which provider receives keyword input:** the keyword is sent to **Careers
Denmark** (`careersdenmark`, the sole `/live/search-sources` entry) inside the
explicit Search POST body `{source, query, area, pages}` — never on load,
typing or navigation.

## 1. Implementation summary

- **`LiveView.tsx`** — the Live search destination is now one labelled
  workspace: an intro stating the explicit-action, memory-only, 15-minute
  rules, then two visually distinct sections.
- **`LiveLookupPanel.tsx`** — *Employer board lookup* section: one explicit
  button per server-resolved allowlisted board (Veo, Inpay); a press POSTs
  only `{source: "<key>"}`. Idle, loading, error, cleared and expired notices
  are distinguishable; the 15-minute absolute deadline is armed at action
  initiation and re-checked on render, timer, `pageshow` (BFCache) and
  `visibilitychange` (wake); navigation/history/reload/clear/superseding
  action clear with a late-response seq guard (sequence captured after the
  clear so a superseding action is never self-invalidated).
- **`LiveSearchPanel.tsx`** — *Keyword search — Careers Denmark (MCP)*
  section: keyword + area + 1–2-page form. The Copenhagen area hint explains
  before submit that the action requires a supported in-area workplace and can
  exclude unresolved locations, and that broader Denmark never implies remote
  Denmark eligibility. On scoped empty/partial outcomes the results offer
  **"Prepare a broader Denmark search"**, which only selects the broader area
  in the form (and focuses Search) — an explicit submission is still required
  before anything is dispatched.
- **`LiveResults.tsx`** (new, shared by both sections) — live rows reuse the
  retained catalog's row classes (`job-row`/`job-title`/`job-sub`/`job-meta`),
  evidence badges, relevance line, disclosure and link primitives
  (`action-link`/`action-apply`, missing links as plain text). Each result set
  shows a visible "Live results — source (key)" header with source credit
  link, lookup time, an `expires …` badge (absolute deadline), "Showing N of
  M returned" (plus "(K hidden by the local area filter — no new request)"),
  and "transient, not saved". Returned/Relevance order and the "In my area"
  filter run in memory with a stable ordinal tie-break. A row expands in place
  by its result-set ordinal (`aria-expanded`, no route change, no catalog
  detail request, no provider call) showing the transient evidence (work mode,
  Denmark-eligibility-unknown kept separate from geography/area, raw
  geography, upstream credit, posted day-precision date, link status, and the
  read-time relevance dimensions/unknowns/reasons, scope "live"). Detailed
  request/page/rejection accounting sits behind a closed "Request accounting
  and response details" disclosure, including the Copenhagen filtered-count
  caveat (excludes rows without an evidenced in-area workplace, including
  unresolved locations — the aggregate does not prove they are outside the
  area). States are distinct and actionable: idle, loading, genuine empty,
  all-rejected, server filtered-empty (with the broader-Denmark preparation),
  local filtered-empty, partial/capped ("more may exist", rows kept), busy,
  cooldown (remaining seconds, zero charged), denied/refused vs dispatched
  failure, embargo persistence modes, cleared and expired notices.
- **Three M05C follow-ups** (`DiscoveryView.tsx`), each with a regression test:
  1. A direct URL with an eligibility filter but no remote mode (All/Combined)
     is visibly normalized via URL *replace* to `mode=remote` with a dismissable
     note — `?eligibility=unknown` can no longer present non-remote vacancies
     under a remote-eligibility narrowing; an explicit non-remote mode in the
     same URL is replaced with the same note. The low-level API distinction is
     preserved: the request still carries `work_mode` and `eligibility` as
     separate parameters.
  2. The For You "Browse the same scope newest-first" shortcut now sets an
     explicit `order=newest` URL override (scope, compatible filters and the
     page/selection reset preserved), so a saved relevance Browse preference
     cannot defeat it.
  3. Routine discovery notes (Copenhagen area / Remote / inspection) no longer
     carry global population counts; they keep concise scope explanations, and
     the active query's total stays the single authoritative count. The
     labelled catalog-wide inventory remains in Operations only.
- **CSS** — live sections/results/evidence/form styles on the existing tokens;
  fixed a specificity bug where `.live-links a` made the apply pill's text
  invisible (apply now uses `--accent-contrast`, 6.1:1 light / 8.8:1 dark).

## 2. Verification (exact commands, all run on this branch, 2026-12-06 UTC)

- `uv run ruff format --check` — clean (175 files). `uv run ruff check` — all
  checks passed. `uv run mypy` — no issues in 49 source files (strict).
- `uv run pytest` — **854 passed, 3 failed** against the disposable migrated
  PostgreSQL (`roleradar_test`); the 3 failures are exactly the pre-existing
  broken untracked `" 2"` duplicate files, identical to `main@3a03694`
  (baseline re-measured before any change: same 854/3). The live/transport/
  embargo/filter backend files alone: `pytest tests/test_m04e_live.py
  tests/test_m04f_live_search.py tests/test_m04f_transport.py
  tests/test_m04f_embargo.py tests/test_m05a_live.py tests/test_m06a1_live.py
  tests/test_m05c_filters.py` — **144 passed** (exact attempt/accounting
  counting, denial/cooldown, partial page failure, embargo recovery, no-write
  marker scans, expiry and ranking regressions all unchanged and green).
- Frontend (from `frontend/`): `npm test` — **80 passed** (67 pre-existing,
  updated to the new presentation, + 13 new: follow-up 1 ×2, follow-up 2 ×1,
  follow-up 3 ×1, M05D workspace ×8 — section layout, attribution/expiry/counts
  + accounting-behind-disclosure, inline expansion incl. keyboard with zero
  extra calls and clear-removes-row-and-evidence-together, exact-deadline
  expiry + late-response rejection, broader-Denmark prepares-only, partial/
  capped, local filtered-empty vs returned counts, zero-POST interaction
  matrix, storage/URL/history leakage). `npm run typecheck` — clean on tracked
  files (only the 4 pre-existing errors in the untracked stale
  `App.test 2.tsx`). `npm run build` — production build succeeds.
- **Rendered production build, synthetic data only**: `frontend/dist` served
  by a temporary loopback fixture server (stdlib Python, scratchpad) that
  stubs `/jobs`, `/catalog/summary`, `/live/boards`, `/live/search-sources`,
  `POST /live/lookup` and `POST /live/search` with scripted synthetic outcomes
  (ok / capped / empty / all_rejected / cooldown / busy / error / partial /
  filtered_empty) and `Cache-Control: no-store` on every `/live/*` response,
  logging every request. No real provider, catalog or scheduler was involved.
  Driven with the preview browser:
  - **1280×800 light**: Browse first title top = 252 px, `scrollWidth ==
    innerWidth == 1280`, "1–16 of 16 matching jobs". Live workspace idle
    (screenshot); Veo lookup → exactly one `POST /live/lookup
    {"source":"lever-veo"}` (zero POSTs before the click), meta "looked up
    2026-12-07 12:00 UTC · expires 2026-12-06 15:56 UTC · Showing 3 of 3
    returned · transient, not saved · one page only — not a complete
    traversal"; row expanded inline (aria-expanded, evidence incl. "Denmark
    eligibility unknown" separate from geography); Relevance + "In my area" →
    "Showing 1 of 3 returned (2 hidden by the local area filter — no new
    request)" with the POST count unchanged; accounting disclosure closed until
    opened. Search `software engineer` area=copenhagen → filtered_empty with
    the unresolved-locations copy and the aggregate caveat → "Prepare a
    broader Denmark search" set the form to denmark with NO new POST → explicit
    Search sent exactly one `POST /live/search
    {"source":"careersdenmark","query":"software engineer","area":"denmark","pages":1}`.
    Partial/capped search → "Partial results: … — more may exist" with rows
    kept. Cooldown lookup → "Cooling down: … about 27s more. No request was
    sent or charged. …". Dark appearance screenshots captured.
  - **768×1024** tablet: Inpay lookup works, no overflow (`scrollWidth == 768`).
  - **390×844** phone: Browse first title top = 384 px (inside the initial
    viewport), no overflow; live lookup + keyboard expansion (focus row title,
    Enter → `aria-expanded=true`), search results; `scrollWidth == 390`.
  - **320×700**: `scrollWidth == 320`, live results render without page-wide
    horizontal scroll.
  - Follow-ups rendered: `/?eligibility=unknown` → URL replaced to
    `?eligibility=unknown&mode=remote` with the visible note, only remote rows
    ("1–6 of 6 matching jobs"); saved relevance Browse preference + For You →
    shortcut → URL `?order=newest&view=combined`, first row newest (id 16),
    preference untouched.
  - **Storage/history leakage (rendered)**: after live actions, row expansion,
    navigation away and back — `location.search == "?dest=live"` (query never
    in the URL), `localStorage` holds only `roleradar:appearance` /
    `roleradar:browse-order`, `sessionStorage` empty, no resource URL contains
    the query term, `history.state == null`, no cookies, and the transient
    results were cleared on navigation.
  - **Contrast** (token pairs, both appearances): text/panel 15.0:1 light,
    13.4:1 dark; muted/panel 6.0 / 6.6; accent-on-soft 5.3 / 6.0;
    contrast-on-accent 6.1 / 8.8; unknown badge 5.0 / 6.5; danger 6.4 / 6.7 —
    all ≥ 4.5:1 for normal text.
  - **Request totals over the whole rendered session** (fixture-server log):
    14 provider-action POSTs — 9 × `/live/lookup`, 5 × `/live/search` — one
    per explicit press, each with exactly the bounded body; `/live/boards` and
    `/live/search-sources` were read only on live-view mounts (local
    allowlist GETs); typing, area/page changes, sorting, filtering, expanding,
    clearing and navigation sent **zero** provider POSTs.
- Synthetic screenshots (all example-domain data) are committed under
  [assets/m05d/](assets/m05d/): desktop 1280 live idle, lookup results, row
  expanded, filtered+accounting, scoped-empty search, search results +
  cooldown, partial search, dark, eligibility normalization, For You
  newest-first shortcut; tablet 768 live; phone 390 Browse, live expanded
  (light + dark), live search; phone 320 live.

## 2a. Codex review of PR #23 (2026-12-06)

Two P2 findings on `frontend/src/components/LiveResults.tsx`, both resolved
with regression tests (82 frontend tests now pass):

1. **Rejection-only partial outcomes were invisible.** A Careers Denmark
   `status="partial"` caused only by rejected/filtered rows (no cap, no failed
   later page) showed no notice. Every partial outcome now gets a visible
   "Partial results" notice; "more may exist" is claimed only for
   capped/incomplete responses, and the detailed counters stay behind the
   closed accounting disclosure.
2. **Duplicate evidence-panel DOM IDs across result sets.** The board lookup
   and keyword search can be visible at once and both assigned ordinals from
   zero, so `live-evidence-0` could exist twice and make `aria-controls`
   ambiguous. Evidence panel IDs are now namespaced by a globally unique
   result-set id (`nextLiveResultSetId()` shared across both panels), and the
   test expands ordinal 0 in both result sets and asserts unique IDs with
   each `aria-controls` resolving inside its own result set.

## 3. Preserved behavior (explicitly checked)

All M04E/M04F/M06A.1/M05A–M05C backend contracts and tests are unchanged and
green (see §2): explicit user-triggered retrieval only; existing allowlists;
transport limits, accounting, pacing, writer locks and embargo recovery; the
absolute 15-minute expiry from action initiation with checks at response
resolution, render, wake and BFCache restore; navigation/history/reload/
explicit-clear/superseding invalidation; late-response rejection; no-store
responses and fetches; session-local ordinals and in-memory assessments;
listing vs apply link distinctions. Typing, filtering, sorting, expanding,
selecting, clearing and navigation dispatch zero provider requests (unit +
rendered). No provider permissions, background retrieval, caching, canonical
live IDs, match edges, saved live references or blended retained/live feed
were added; no durable provider-content writes (backend no-write regressions
green). Catalog browsing, counts and identity remain independent of live
actions.

## 4. Remaining limitations

- jsdom cannot verify real layout; responsive/overflow/contrast claims rest on
  the rendered preview checks above (1280×800, 768×1024, 390×844, 320×700,
  light + dark). The preview desktop in this environment stops re-drawing
  larger sizes after a smaller one, so each width was measured in a fresh tab.
- The absolute 15-minute expiry and the wake/BFCache re-checks are verified
  with a controlled clock in unit tests (exact deadline, late response at/after
  deadline, clear and resubmit, route changes, reload, wake, BFCache restore);
  the rendered run exercised the same guards via the API, not a real 15-minute
  wait.
- The rendered live outcomes come from the synthetic fixture server, not the
  real backend transport; the real transport fixtures are covered by the 144
  backend tests above. No real-provider smoke test was run (separate owner
  authorization required).
- The fixture-server POST log counts local UI→API POSTs; the backend's own
  `accounted_attempts`/`dispatched` semantics (zero dispatch on cooldown/busy
  refusals) are asserted by the backend suites.
- The pre-existing untracked `" 2"` duplicate files remain broken and untouched
  (as at `main`).

## 5. Remaining gates

Codex review of the PR; owner authorization for merge (not requested, not
taken). M05D is complete on this branch; no scheduled acquisition, application
tracking, new providers, LLM inference or real-provider smoke tests were
started.
