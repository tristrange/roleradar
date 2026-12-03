# M02B completion report — early inspection dashboard — 2026-12-02

Implementer: Mistral. Reviewer: Codex (pending). Branch: `feat/m02b-early-inspection-dashboard` from `main` @ `96445c4`; PR [#4](https://github.com/tristrange/roleradar/pull/4), head `a605919`, 3 commits, 36 files changed, not merged.

## 1. Branch, head, setup and verification commands, exact results

- Branch: `feat/m02b-early-inspection-dashboard`; commits `45d7f4b` (backend filters/summary/area/SPA mount + tests) and `629c8e5` (frontend + CI + docs), plus this report commit.
- Setup (repo root, dev Mac): `uv sync --locked`; `docker compose up -d db` (postgres:17, 127.0.0.1:5432); `uv run alembic upgrade head` (no new migration — **no schema change**; `alembic current` = `0001_initial (head)`); commands run with `PYTHONPATH=$PWD` (macOS `.pth` workaround). Frontend: `cd frontend && npm ci` (Node v26.14.0, npm 11.21.3; `engines: node >= 22`).
- Checks (2026-12-02/03 UTC), all from the repo root unless noted:

| Check | Command | Result |
| --- | --- | --- |
| Format | `uv run ruff format --check` | 47 files already formatted |
| Lint | `uv run ruff check` | All checks passed |
| Types (backend) | `uv run mypy` | Success: no issues in 20 source files (strict) |
| Tests (backend) | `ROLERADAR_TEST_DATABASE_URL=…roleradar_test uv run pytest` | **100 passed** in ~1s (87 pre-M02B tests unmodified and passing + 13 new), disposable PostgreSQL 17 |
| Types (frontend) | `cd frontend && npm run typecheck` (tsc --noEmit) | clean |
| Tests (frontend) | `cd frontend && npm test` (vitest) | **10 passed** (1 file), jsdom, synthetic fixtures only |
| Build (frontend) | `cd frontend && npm run build` | `✓ built` — dist/index.html 0.45 kB, CSS 6.75 kB, JS 234.99 kB (73 kB gzip) |
| CI | `.github/workflows/ci.yml` gains a `frontend` job (setup-node 24, `npm ci`, typecheck, test, build) next to the existing `test` job | runs on the PR |

New backend tests: `tests/test_api_filters.py` (q bounds 422 at 0/101 chars and 200 at 100; case-insensitive q over title/employer/location/geography; `%`/`_` escaped as literals; work_mode enum incl. 422 on invalid; `view` local/remote/all incl. 422 on invalid; view+work_mode+source+q composition with consistent totals and stable id-desc paging; `/catalog/summary` counts incl. `local_unresolved_area`; area-list configurability; static mount serves the SPA while API routes keep precedence) and two `[area]` parsing tests appended to `tests/test_config.py`.

New frontend tests: `frontend/src/App.test.tsx` — 10 interaction tests over a mock fetch that mirrors the backend filter semantics on synthetic fixtures: initial render with summary chips and pagination, Local/Remote view switching (`view=local`/`view=remote` in the request URL), debounced search (`q=engineer`), pagination (`offset=20`, "Page 2 of 2 · 25 total"), job detail (attribution link, listing/apply hrefs, unverified-eligibility badge, published vs discovered timestamps, close), error state with retry, empty state, runs panel, and `jobsPath` query-building unit tests.

## 2. Live verification against the locally collected catalog (2026-12-02 UTC)

Local DB holds the M02A live collection: 112 vacancies / 112 occurrences (freehire 50, ashby-teton 39, jobicy 16, ashby-pandektes 7), 10 ingestion runs. `frontend/dist` was built and `uv run roleradar serve` ran with the dashboard mounted ("serving read-only API on http://127.0.0.1:8000 (loopback only) with dashboard at /").

API (curl against 127.0.0.1:8000):

| Request | Result |
| --- | --- |
| `GET /` | 200, SPA index.html; `GET /assets/index-*.js` 200 (234,984 B, text/javascript); no external assets referenced |
| `GET /health`, `/docs` | 200; `GET /jobs/999999` → 404 |
| `GET /jobs` | 200, total=112, 20 items, id desc |
| `?view=all` / `?view=local` / `?view=remote` | 200, totals 112 / **42** / **47** |
| `?work_mode=remote` / `?onsite` | totals 47 / 40 (remote view == work_mode=remote) |
| `?q=engineer` / `?q=Copenhagen` / `?q=københavn` | totals 56 / 44 / 3 |
| `?source=ashby-teton` / `?source=freehire&work_mode=hybrid&limit=5` / `?view=local&q=python` | totals 39 / 8 (5 items) / 0 |
| `?q=%` / `?q=_` | totals 0 / 25 — literal matching confirmed against SQL (`ILIKE '%\_%' ESCAPE '\'` = 25 rows; unescaped wildcard would be 112) |
| `?q=` (empty), `?q=` + 101 chars, `?work_mode=banana`, `?view=banana`, `?limit=0`, `?offset=-1` | all **422** |
| `GET /catalog/summary` | 112 vacancies, 112 occurrences; by_work_mode {remote 47, hybrid 10, onsite 40, unknown 15}; by_source with names/urls (Freehire 50, Ashby — Teton AI 39, Jobicy 16, Ashby — Pandektes 7); 22 area municipalities; `local_unresolved_area` = **8** (42 local + 8 unresolved = 50 onsite/hybrid — internally consistent) |
| `GET /ingestion-runs?limit=3` | total=10; latest runs show source, scope name, outcome, counters |

Browser (T3 preview, real page against the live API):

- All view: header chips "112 vacancies / 112 source occurrences / remote: 47 / hybrid: 10 / onsite: 40 / mode unknown: 15", source links, tabs "112 in view", filter form, 20-row table with Title/Employer/Location/Mode/Source/Published/Discovered.
- Local tab → URL `?view=local`, "42 in view", and the area note: "Copenhagen area (Copenhagen, København, …): 8 onsite/hybrid roles have unresolved locations — inspect them in the All view." Hamburg/London onsite rows are absent from Local (work mode ≠ area eligibility).
- Remote tab → URL `?view=remote`; every row (incl. "US office", "United Kingdom"-only roles) carries the **"Denmark eligibility unverified"** badge — provider geography filters are not presented as eligibility.
- Search "engineer" → URL `?q=engineer`, "56 in view", 20 rows (matches the API total).
- Job detail (URL `?view=remote&job=88`): overlay shows provider attribution link (Ashby — Teton AI → jobs.ashbyhq.com/teton), "Original listing" and "Apply" links to the ashbyhq.com posting, "Denmark eligibility unverified", raw geography evidence "United States", published 2026-10-08 21:50 UTC vs first/last observed 2026-12-02 22:22 UTC, "Last verified: not verified", provider expiry "none recorded".
- Responsive: at 390 px (verified via a fixed-width same-origin iframe, `matchMedia('(max-width: 760px)')` true) the table becomes labelled block cards (`td` display block, thead hidden, `::before` labels like "Title: "), 20 rows render, no horizontal scroll; at 1280 px the normal table with column headers renders (accessibility snapshot).

## 3. M02B acceptance criteria

| Criterion (brief WS-8, adapted to the React+TS direction in the tasking) | Status | Evidence |
| --- | --- | --- |
| `/jobs` `q` bounded 1-100, wildcards escaped, substring over title/employer/location/geography; 422 outside bounds | Met | tests + live 422/200 table above |
| `/jobs` `work_mode` enum filter; 422 on invalid | Met | same |
| Local / Remote / All views with honest unknown eligibility | Met | `view` param + frontend tabs; live browser check; eligibility always `unknown` → "unverified" badge |
| Filters + pagination consistent incl. totals, stable id desc | Met | composition tests; live totals; `count(distinct id)` + `unique()` |
| Attribution, listing/apply links, published/discovered timestamps, provider-expiry indicator | Met | detail overlay live check; expiry badge in list and detail |
| Remote DK eligibility shown honestly; unresolved locations inspectable in All; provider filters not implied to guarantee eligibility | Met | `denmark_eligibility` separate from work mode; `local_unresolved_area` surfaced; All view unfiltered |
| Configurable Copenhagen-area definition for initial filtering | Met | `[area] municipalities` (default 22-entry Capital Region list, both EN/DA spellings; "Denmark" deliberately excluded); read-side only, independent of acquisition scopes |
| Catalog and source counts; recent ingestion runs | Met | `/catalog/summary` + `/ingestion-runs` panel |
| Loading / error / empty states | Met | component + 3 interaction tests |
| No external assets; loopback-only; works from the built bundle served by the same origin | Met | index.html references only same-origin bundle + `data:` favicon; SPA mounted only when `frontend/dist` exists |
| API otherwise unchanged; pre-M02B tests unmodified | Met | 87 baseline tests untouched, passing within the 100 |
| Frontend typecheck + production build + focused interaction tests | Met | Section 1 |
| Responsive layouts tested | Met | 390 px iframe computed-style check + desktop snapshot |
| No live provider content, personal data or secrets committed | Met | `git ls-files` shows source only; fixtures use example domains; `config.toml`, `frontend/dist`, `frontend/node_modules` git-ignored |
| Development instructions updated for backend + frontend | Met | DEVELOPMENT.md dashboard section + verify commands |
| CI green | Local equivalents green; PR runs both jobs | Section 1 |

## 4. Findings carried forward to later milestones (documented for review)

Also appended to [the M02 brief](02-expand-acquisition.md#findings-carried-forward-from-m02b-2026-12-02):

1. **Request pacing resets between invocations** — `MinIntervalGate` is per provider instance, so pacing restarts each `ingest` call; when scheduling lands (M02D) the shared per-source request limits must be enforced across invocations, not just within one run.
2. **Request timeouts vs elapsed pacing** — `read_timeout_seconds`/`connect_timeout_seconds` do not account for time already spent waiting in the pacing gate; add a regression test and fix if straightforward (M02C/M02D).
3. **Ashby secondary locations omitted** — the adapter maps only the primary `location`; secondary `address` entries on multi-location postings are dropped (M02C adapter work / M04).
4. **Canonical field resolution must not become last-write-wins** — today `apply_page` overwrites vacancy claim fields on every re-observation; once cross-source matching (M02C) links several occurrences to one canonical vacancy, resolution needs field-specific evidence and recency per ADR 0002 (M02C/M03).
5. **Source-filtered pagination with multi-occurrence vacancies** — currently `count(distinct vacancy.id)` + join + `.unique()`; keep these semantics correct (and tested) when canonical vacancies acquire multiple occurrences in M02C.
6. **Relationship loading efficiency** — `to_job` lazy-loads `vacancy.occurrences` per row (N+1) and builds full detail objects for list pages; fine at 112 rows, evaluate joined/selectin loading as the catalog grows (M05).

## 5. Owned decisions, deviations, open questions

- **Frontend direction deviation (per tasking):** the brief's WS-8 allowed a temporary server-rendered UI; the M02B tasking prefers a minimal React+TS+Vite frontend that can evolve into the M05 dashboard. Implemented as `frontend/` (React 19 + Vite 8, no router/state library — state lives in the URL query string), built to `frontend/dist/` and served by `roleradar serve` from the same loopback origin when present (`--static-dir`, API routes keep precedence). In dev, `npm run dev` proxies the API. API contracts stay separate: the SPA only consumes the JSON API.
- **`view` param beyond the brief:** the brief specifies `q` and `work_mode` on `/jobs`; the tasking allows minimal read-side filtering for the frontend, so `/jobs` also takes `view=local|remote|all` (local = onsite/hybrid AND area-matching location evidence from `[area]`). `view` and `work_mode` compose with AND semantics; the UI shows the work-mode select only in the All view (the other views imply the mode).
- **Search is over canonical vacancy fields** (title, employer_label, location_text, geography_text). With 1:1 vacancy:occurrence today this equals occurrence fields; when M02C matching lands, re-decide whether `q` should also search occurrence-level text.
- **Area matching is substring-based** over raw location+geography text against the configured list (case-insensitive, wildcards escaped). It is intentionally simple and inspectable; unresolved rows are counted in the summary and reachable in All.
- **Ruff config:** added `extend-immutable-calls = ["fastapi.Query"]` — multi-line `Query(...)` defaults in route signatures trip B008 otherwise; single-line ones did not, so the config makes the exemption explicit and uniform.
- **CI node version:** frontend job pins Node 24 (lockfile generated with npm 11); local dev used Node 26 — `engines: node >= 22`.
- **Runs panel** reuses the existing `/ingestion-runs` endpoint (per "where already supported by the API"); M02D's `/sources` health projection is untouched and not duplicated — `/catalog/summary` carries counts only.
- Open question for review: whether `GET /jobs` list responses should embed full occurrences (current shape, unchanged from M01) or a slimmer list projection as the catalog grows — related to finding 6 above.

## Addendum — PR #4 review fixes (2026-12-03, after Codex review of `a605919`)

All three findings were fixed in `f31c22e`; the suite grew from 100 to 101 backend tests and from 10 to 11 frontend tests (all green; ruff/mypy/tsc/build clean):

1. **Workflow permissions (CodeQL).** `.github/workflows/ci.yml` now sets top-level `permissions: contents: read` so the `GITHUB_TOKEN` is least-privilege in both jobs.
2. **Empty area list 500 (P2).** `area_match` used `func.false()`, which renders `false()` — a PostgreSQL syntax error (verified: `SELECT … WHERE false()` fails). It now uses SQLAlchemy's `false()` literal, so `[area] municipalities = []` yields an empty local view and valid summary counts instead of a 500. New test `test_empty_area_list_is_valid_and_matches_nothing`.
3. **Search input vs browser navigation (P2).** `qInput` was initialized from the URL only on mount, so Back left the input showing a filter that was no longer applied. The URL `q` is now the single source of truth: a `popstate` handler mirrors it into the input, and the debounced URL push is cancelled by a `navNonce` incremented on navigation, so the debounce cannot overwrite history. New regression test `syncs the search input with browser back navigation`.
