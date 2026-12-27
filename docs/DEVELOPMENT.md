# Development

RoleRadar is one Python package (`roleradar/`) run by uv, a loopback-only PostgreSQL 17 via Docker Compose, an ingestion CLI, a FastAPI service, and a React frontend. CI (`.github/workflows/ci.yml`) runs the same Python 3.13 and PostgreSQL 17 as local. All tests use synthetic fixtures and mocked transports — no external provider calls.

## Run locally

1. Install uv and a Docker engine with Compose.
2. Run `uv sync --locked` from the repository root. This pins Python 3.13 (`.python-version`) and creates `.venv/` with locked dependencies. The project itself is NOT installed into `.venv/` (`[tool.uv] package = false`), so run all CLI commands from the repository root as `uv run python -m roleradar ...` (see [Running the CLI from source](#running-the-cli-from-source)).
3. Run `docker compose up -d db`. The database binds to `127.0.0.1:5432` only.
4. Configuration comes from `config.toml` (git-ignored; copy `config.example.toml`) or `ROLERADAR_CONFIG`; the database URL can be overridden with `ROLERADAR_DATABASE_URL`.
5. Run `uv run alembic upgrade head`. Running it again at head is a no-op. Run upgrades with the scheduler stopped (`ops/scheduler.sh ensure-stopped`).
6. Build the frontend: `cd frontend && npm ci && npm run build && cd ..`. Without `frontend/dist/`, `serve` starts the API only (dashboard routes return 404).
7. Run `uv run python -m roleradar serve`. The API and dashboard are at `http://127.0.0.1:8000`; OpenAPI UI at `/docs`.

### Ingest sample data

```sh
# Bounded live runs (M01 sources):
uv run python -m roleradar ingest --source freehire --max-pages 2 --page-size 5
uv run python -m roleradar ingest --source jobicy --max-pages 2 --page-size 5

# Named scopes and board sources (M02A+):
uv run python -m roleradar ingest --source freehire --scope remote-dk --max-pages 2 --page-size 10
uv run python -m roleradar ingest --source ashby-teton --max-pages 2

# Broad sources (M02C+):
uv run python -m roleradar ingest --source himalayas --max-pages 2   # hourly cadence
uv run python -m roleradar ingest --source remotive --max-pages 1    # ≤4 req/day cadence

# All enabled sources, one pass:
uv run python -m roleradar ingest --all [--max-pages 2] [--scope next]
```

Disabled and lookup-only sources are skipped with zero requests. Exit codes: `0` completed, `1` partial/failed, `2` usage/config/disabled, `3` lock busy, `4` cadence not elapsed, `5` infrastructure failure (M03C).

## CLI reference

```sh
# Scheduling — in-process loop, clean SIGINT/SIGTERM shutdown, no catch-up backlog:
uv run python -m roleradar schedule [--tick-seconds 300] [--max-pages 2] [--max-ticks N]

# Retention — enforce per-source removal policies (e.g. Himalayas expired listings):
uv run python -m roleradar retention --all [--dry-run]

# Operational metrics — runs, outcomes, freshness, cadence, requests, retention:
uv run python -m roleradar eval-report [--days 7]

# Identity correction (all under writer lock, all with --dry-run):
uv run python -m roleradar reconcile-matches [--dry-run]       # full-catalog replan (no network)
uv run python -m roleradar matches inspect --vacancy ID
uv run python -m roleradar matches reject SOURCE:EXT_A SOURCE:EXT_B [--dry-run]
uv run python -m roleradar matches reverse MATCH_ID [--dry-run]
uv run python -m roleradar matches split --vacancy ID SIDE_A SIDE_B [--dry-run]

# Board registry (M04A, ADR 0006):
uv run python -m roleradar boards list      # registry + durable binding state (read-only)
uv run python -m roleradar boards verify    # writer-lock check of registry vs bindings; exit 2 on conflict

# MCP probe (lookup-only, persists nothing, aggregate-only output):
uv run python -m roleradar probe-mcp --source careersdenmark --max-pages 2

# Scheduler approval (M09A.2):
uv run python -m roleradar schedule-approval approve|revoke|verify|status --file ... --tick-seconds N --max-pages M

# Private boundary probe (synthetic, temporary):
uv run python -m roleradar probe-private-boundary --url http://127.0.0.1:8000 --origin https://<machine>.<tailnet>.ts.net --login <owner-login>
```

## API reference

All endpoints are on the loopback API (`http://127.0.0.1:8000`). Private mode adds a fail-closed boundary (see [Private HTTPS access](#private-https-access-m09a1)).

### Discovery

```sh
# Job list — filters applied before total/order/pagination at one clock:
curl 'http://127.0.0.1:8000/jobs'                                    # default: discoverable, newest
curl 'http://127.0.0.1:8000/jobs?view=local'                          # onsite/hybrid/unknown-mode, in-area workplace
curl 'http://127.0.0.1:8000/jobs?view=remote'                         # remote, not classified ineligible
curl 'http://127.0.0.1:8000/jobs?view=combined'                       # union of local + remote, deduplicated
curl 'http://127.0.0.1:8000/jobs?view=all'                            # everything retained
curl 'http://127.0.0.1:8000/jobs?availability=inspect'                # all retained entries with state/reason
curl 'http://127.0.0.1:8000/jobs?order=relevance'                     # opt-in deterministic ranking
curl 'http://127.0.0.1:8000/jobs?q=backend&work_mode=remote'         # substring search + enum filter
curl 'http://127.0.0.1:8000/jobs?role_family=software'                # software|ai_ml|data_engineering|adjacent|not_engineering|unknown
curl 'http://127.0.0.1:8000/jobs?seniority_signal=early'              # early|senior|unknown
curl 'http://127.0.0.1:8000/jobs?employment_signal=full_time'         # full_time|other_known|unknown
curl 'http://127.0.0.1:8000/jobs?discovered_within_days=7'            # 7|30 only
curl 'http://127.0.0.1:8000/jobs?source=himalayas&limit=20&offset=0'

# Job detail:
curl 'http://127.0.0.1:8000/jobs/42'                                  # legacy inspection contract
curl 'http://127.0.0.1:8000/jobs/42?presentation=list'               # same projection as list row
curl 'http://127.0.0.1:8000/jobs/42?presentation=inspect'            # all retention-visible evidence
curl 'http://127.0.0.1:8000/jobs/42?order=relevance'                 # detail + relevance explanation

# Catalog summary and source health:
curl 'http://127.0.0.1:8000/catalog/summary'
curl 'http://127.0.0.1:8000/sources'
curl 'http://127.0.0.1:8000/sources/jobicy'
curl 'http://127.0.0.1:8000/ingestion-runs'
```

### Review (M07A, ADR 0008)

All review responses are `Cache-Control: no-store`. Mutations require a loopback Host, an exact same Origin when one is sent, and a ≤ 16 KiB JSON body.

```sh
curl 'http://127.0.0.1:8000/review?tab=saved|dismissed|conflicts&limit=25&offset=0'
curl -X PUT 'http://127.0.0.1:8000/review/vacancies/42' -H 'Content-Type: application/json' \
  -d '{"state":"saved","basis":"<action_basis from a prior read>"}'
curl -X PUT 'http://127.0.0.1:8000/review/decisions/<decision_id>' -H 'Content-Type: application/json' -d '{}'
curl -X POST 'http://127.0.0.1:8000/review/undo' -H 'Content-Type: application/json' -d '{"receipt":"<receipt>"}'
```

Decisions persist in `vacancy_decisions` (migration `0008`). Undo receipts are in-process only (10-minute window, forgotten on restart); the decision itself persists. Restore clears the personal decision; on conflict it clears the whole group atomically.

### Applications (M07B, ADR 0010)

All application and profile responses are `Cache-Control: no-store`. Mutations require a loopback Host, an exact same Origin when one is sent, and a ≤ 16 KiB JSON body. First submission (`preparing → applied`) requires explicit confirmation, a fresh application-bound basis from the detail's `identity.basis`, and acknowledgment of any missing document; later corrections among submitted statuses use the revision alone. The entry-context basis from `GET /applications/entry/{handle}` is creation-kind and is not valid for submission.

```sh
curl 'http://127.0.0.1:8000/career-profile'                          # singleton career profile + revision
curl -X PUT 'http://127.0.0.1:8000/career-profile' -H 'Content-Type: application/json' \
  -d '{"revision":1,"profile":{...}}'                                 # save / confirmed clear
curl 'http://127.0.0.1:8000/applications/entry/42'                   # entry context + creation basis
curl 'http://127.0.0.1:8000/applications?status=preparing&limit=20&offset=0'
curl -X POST 'http://127.0.0.1:8000/applications' -H 'Content-Type: application/json' \
  -d '{"target_handle":42,"basis":"<entry creation basis>"}'
curl 'http://127.0.0.1:8000/applications/7'                          # detail + full draft + identity.basis
curl -X PUT 'http://127.0.0.1:8000/applications/7' -H 'Content-Type: application/json' \
  -d '{"revision":2,"draft":{...}}'                                   # revision-checked draft/notes/reminder
curl -X POST 'http://127.0.0.1:8000/applications/7/status' -H 'Content-Type: application/json' \
  -d '{"revision":2,"to_status":"applied","confirm_submit":true,"basis":"<identity.basis>"}'
curl -X POST 'http://127.0.0.1:8000/applications/7/delete' -H 'Content-Type: application/json' \
  -d '{"revision":2,"confirm":true}'
```

Applications persist in `applications` / `application_drafts` / `application_status_events` with the singleton `career_profile` (migration `0009`). An application is keyed by its own stable private ID with a polymorphic `target_handle` (no FK to `vacancies`) and a nullable `anchor_occurrence_id` (`ON DELETE SET NULL`), so erasure or a merge never cascades loss of the owner's record. Submitted drafts freeze; notes and reminders stay editable.

### Live lookup (M04E/M04F, mode C — transient, no-store, memory-only)

Served only when `[live_lookup].allow` / `search_allow` are non-empty in config.

```sh
curl 'http://127.0.0.1:8000/live/boards'                              # list allowlisted boards
curl -X POST 'http://127.0.0.1:8000/live/lookup' -H 'Content-Type: application/json' \
  -d '{"source":"lever-veo"}'                                         # one bounded page per click
curl 'http://127.0.0.1:8000/live/search-sources'                      # list search sources
curl -X POST 'http://127.0.0.1:8000/live/search' -H 'Content-Type: application/json' \
  -d '{"source":"careersdenmark","query":"backend","area":"copenhagen","pages":1}'
```

Live results are never persisted — no catalog rows, no run records, no caches. Only allowlisted `provider_requests` accounting persists. Durable `Retry-After` embargoes (`live_embargoes`, migration `0007`) are restart-safe and checked on every path sharing the scope.

### Health and readiness

```sh
curl 'http://127.0.0.1:8000/health'    # process-only
curl 'http://127.0.0.1:8000/ready'     # bounded DB check; returns release + schema_revision or 503
```

## Frontend

The `frontend/` directory is a React 19 + TypeScript + Vite app that talks only to the JSON API. It has five route destinations on one root URL (query-state model, no router): **Browse** (bare URL; Discover in phone navigation), **For You** (`?dest=foryou`), **Saved** (`?dest=review`, retaining the Review route), **Live search** (`?dest=live`), and **Operations** (`?dest=ops`). Desktop and compact layouts keep the result list and detail pane independent; phones stay list-only until explicit selection. Optional Focus works in memory over the current loaded page and preserves query, filters, order, page, and scroll on exit. On desktop, an ordinary Focus exit syncs the URL selection (via history replacement, never a push) to the last focused role so the detail pane matches; on phones the exit stays list-only. An explicit URL selection always supersedes a saved resume position on re-entry. Shared Copenhagen tokens and secondary aliases are owned by `src/design/tokens.css`; feature styles consume them without competing global resets.

```sh
cd frontend
npm ci            # install locked dependencies (Node.js >= 22)
npm run dev       # dev server on http://127.0.0.1:5173, proxies API to :8000
npm test          # vitest + Testing Library interaction tests (synthetic data)
npm run typecheck # tsc --noEmit
npm run build     # production build into frontend/dist/
```

To serve the built dashboard from the API process (single origin):

```sh
cd frontend && npm run build && cd ..
uv run python -m roleradar serve   # dashboard at http://127.0.0.1:8000/
```

## Verify a change

Pre-commit hooks (ruff format + ruff check) run automatically on commit.
One-time setup: `uv sync && uv run pre-commit install`.

```sh
uv run ruff format --check
uv run ruff check
uv run mypy
uv run pytest
cd frontend && npm run typecheck && npm test && npm run build
# ops tooling: shell syntax + plist lint of rendered templates
for f in ops/*.sh; do bash -n "$f"; done
ops/host.sh render armed /tmp/web.plist && plutil -lint /tmp/web.plist
ops/scheduler.sh render false /tmp/sched.plist && plutil -lint /tmp/sched.plist
```

Tests run against a disposable PostgreSQL database configured with `ROLERADAR_TEST_DATABASE_URL` (default `postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_test`). Create it once and apply migrations before the suite:

```sh
docker compose exec db psql -U roleradar -d postgres -c "CREATE DATABASE roleradar_test"
ROLERADAR_TEST_DATABASE_URL=postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_test \
  uv run alembic upgrade head
uv run pytest
```

## Scheduler (launchd)

M03C provides a macOS launchd wrapper (`ops/scheduler.sh`). M09A.2 adds a separate explicit approval digest. Installation registers the job disarmed; every activation is an explicit owner action.

```sh
ops/scheduler.sh install        # register disarmed (RunAtLoad=false, KeepAlive=false)
ops/scheduler.sh approve        # record the approval digest (owner action, M09A.2+)
ops/scheduler.sh start          # verify approval, arm KeepAlive + bootstrap
ops/scheduler.sh stop           # unregister + KeepAlive=false; approval kept
ops/scheduler.sh revoke         # remove the approval (start then fails closed)
ops/scheduler.sh status         # launchd state + approval validity + pid + log tail
ops/scheduler.sh logs [N]       # persistent log tail
ops/scheduler.sh ensure-stopped # must pass before migrations or live catalog writes
ops/scheduler.sh remove         # stop + unregister + delete rendered plist (logs kept)
```

The running scheduler re-verifies the approval before every pass and fails closed on drift. A plain in-process loop also remains supported: `uv run python -m roleradar schedule --tick-seconds 300 --max-pages 2 --max-ticks N`.

### Seven-day operational evaluation

After owner authorization of the scheduler, record seven consecutive calendar days on the actual deployment. Use `uv run python -m roleradar eval-report --days 7` for actual attempts, outcomes, freshness, longest gaps, scope coverage, retention, and request-group counts. Report the real window and any documented interruptions; never attribute gaps to Mac sleep without corroborating evidence. See the [M09A.2 brief](milestones/09a.2-automatic-operation.md#seven-day-operational-evaluation) for the full procedure and report template.

## Private HTTPS access (M09A.1, ADR 0009)

Opt-in private deployment mode beside the default `local` mode. Configuration lives under `[api]` in the git-ignored `config.toml`:

```toml
[api]
host = "127.0.0.1"
port = 8000
deployment_mode = "tailscale-serve"
private_origin = "https://<machine>.<tailnet>.ts.net"   # implicit port 443 only
tailscale_owner_login = "<owner-login>"
# Optional: withhold unresolved retained boards from private reads (PR #35):
# private_excluded_namespaces = ["<namespace-a>", "<namespace-b>"]
```

In private mode `serve` enforces a startup preflight (loopback bind, loopback DSN, built frontend) and a fail-closed request boundary (raw loopback peer, exact Host, exact Tailscale-User-Login, no Funnel marker; review writes and live POSTs additionally require exact Origin, same-origin fetch metadata, ≤ 16 KiB JSON body). See [PRIVATE-HOSTING.md](PRIVATE-HOSTING.md) for the full owner activation procedure.

## Automatic operation on the Mac (M09A.2, ADR 0009)

The launchd operation layer in `ops/`. Nothing is installed or started by the code; every activation is an explicit owner action. All host state lives in owner-readable files outside the checkout (`~/.config/roleradar/`, mode 0700/0600).

```sh
ops/host.sh install     # register com.roleradar.web DISARMED
ops/host.sh start       # explicit arm: RunAtLoad + conditional KeepAlive, bootstrap
ops/host.sh stop        # bootout + disarm
ops/host.sh status      # launchd state, listener, startup status, DB + schema preflight
ops/host.sh update --release DIR [--allow-serve-off] [--allow-no-backup] [--resume-scheduler]
ops/host.sh render [armed|disarmed] [out]
ops/host.sh logs [N]

# Encrypted local backup/restore (inert until owner approves):
ops/backup.sh approve [--note ...]
ops/backup.sh run [--dest DIR]
ops/backup.sh status
ops/restore.sh run --backup FILE.enc --target-db NAME
```

See [PRIVATE-HOSTING.md](PRIVATE-HOSTING.md) for the full operate/update/recover procedures.

## Running the CLI from source

RoleRadar is an application run from the source tree, not an installed library. `pyproject.toml` sets `[tool.uv] package = false`, so `uv sync --locked` installs only dependencies and never creates an editable-install `.pth` file. Run every CLI command from the repository root as:

```sh
uv run python -m roleradar <command> ...
```

`python -m` puts the repository root first on `sys.path`, so the `roleradar/` source tree is imported directly — no `.pth` file, no `PYTHONPATH`, no `chflags` repair after `uv sync`. This works identically on macOS and Linux with any CPython 3.13 point release. (Background: uv marks installed files `UF_HIDDEN` on macOS, and CPython 3.13 skips hidden `.pth` files — the old editable install broke after every `uv sync`. `package = false` avoids the issue entirely.)

## Hand a milestone back

Branch from the reviewed base and keep changes scoped to the milestone. Run the brief's acceptance checks and add a dated completion report next to the brief. Include exact commands, test results, safe live counts, and outstanding dependencies. Preserve local databases and existing workspace changes. Use the [agent instructions](../AGENTS.md) to route architecture and scope decisions.
