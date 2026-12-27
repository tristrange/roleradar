# RoleRadar

RoleRadar is a personal job intelligence platform for finding software, AI, machine learning, and data engineering roles around Copenhagen or available remotely from Denmark. It aggregates listings from multiple providers, preserves provenance and source attribution, and helps surface roles suited to an early-career candidate.

**The code is public. The job-search instance and its live data are private.** A portfolio demo with synthetic data is planned. See [Product and data boundaries](docs/PRODUCT.md#public-code-and-private-data).

## What it does today

- **Discovery dashboard** — Browse, For You, Live search, and Operations destinations with local/remote/combined views, evidence-based filters (role family, seniority, employment type, discovery age), and deterministic relevance ranking. The Copenhagen workspace keeps desktop list/detail independent, uses explicit phone detail, and offers optional Focus over the current loaded page ([M05](docs/milestones/05-discovery-dashboard.md), [M06A](docs/milestones/06a-initial-personalized-ranking.md)).
- **Personal vacancy review** — Direct Save, dismiss, restore, and 10-minute Undo on retained vacancies, collected in Saved with conflict visibility across identity changes ([M07A](docs/milestones/07a-personal-vacancy-review.md), [ADR 0008](docs/decisions/0008-personal-vacancy-decisions.md)).
- **Application tracking** — Prepare a tailored CV and cover letter from an owner-authored career profile, record the submission only on explicit confirmation, and follow status history (applied, interview, offer, rejected, withdrawn) with private notes and date-only reminders. Submitted documents freeze as independent snapshots that survive later profile edits and source loss; downloads render locally ([M07B](docs/decisions/0010-application-tracking-and-private-documents.md), [ADR 0010](docs/decisions/0010-application-tracking-and-private-documents.md)).
- **Bounded live lookup** — On-demand employer board lookup (Lever) and Careers Denmark keyword search, transient and memory-only, with durable rate-limit embargoes ([M04E](docs/milestones/04e-lever-live-lookup.md), [M04F](docs/milestones/04f-careers-denmark-live-search.md)).
- **Scheduled ingestion** — Multi-source acquisition with per-source cadence, request-ledgers, scope rotation, retention enforcement, and operational reporting ([M02D](docs/milestones/02d-operational-ingestion-report-2026-12-03.md), [M03C](docs/milestones/03c-operational-closeout-report-2026-12-03.md)).
- **Private self-hosting** — Opt-in HTTPS access via Tailscale Serve, iPhone PWA, launchd-managed operation, encrypted backups ([M09](docs/decisions/0009-private-mac-deployment.md), [owner guide](docs/PRIVATE-HOSTING.md)).

## Engineering choices

| Choice | Why |
| --- | --- |
| Python 3.13 + FastAPI + PostgreSQL 17 | Single modular monolith; one writer path; loopback-only by default ([ADR 0001](docs/decisions/0001-local-modular-monolith.md)) |
| React 19 + TypeScript + Vite frontend | Served from the same origin as the API; no separate backend |
| Deterministic identity matching | No fuzzy/LLM matching; posting-level evidence only ([ADR 0004](docs/decisions/0004-reconcilable-identity-and-removal.md), [ADR 0006](docs/decisions/0006-employer-board-identity.md)) |
| Evidence-based availability | Closure requires explicit provider signals, never absence ([ADR 0005](docs/decisions/0005-availability-evidence.md)) |
| Source adoption gates | Per-source, per-mode approval with documented terms ([ADR 0007](docs/decisions/0007-source-use-by-acquisition-mode.md), [register](docs/SOURCES.md)) |
| Owner-controlled activation | Private deployment, scheduler, and backups are all explicit opt-in ([ADR 0009](docs/decisions/0009-private-mac-deployment.md)) |

## Get started

```sh
uv sync --locked
docker compose up -d db
uv run alembic upgrade head
cd frontend && npm ci && npm run build && cd ..
uv run python -m roleradar serve
# API + dashboard at http://127.0.0.1:8000
```

Without the frontend build, `serve` starts the API only (dashboard routes return 404). See [Development](docs/DEVELOPMENT.md) for details.

See [Development](docs/DEVELOPMENT.md) for the full workflow, [Architecture](docs/ARCHITECTURE.md) for system design, and [Roadmap](docs/ROADMAP.md) for milestone status.

## Documentation

| Guide | Purpose |
| --- | --- |
| [Product](docs/PRODUCT.md) | Job search scope, user capabilities, data boundaries |
| [Architecture](docs/ARCHITECTURE.md) | Modules, identity, availability, acquisition modes, operation |
| [Development](docs/DEVELOPMENT.md) | Local setup, CLI reference, API surface, testing |
| [Private hosting](docs/PRIVATE-HOSTING.md) | Mac + iPhone deployment, tailnet policy, backup/restore |
| [Roadmap](docs/ROADMAP.md) | Milestone status, dependencies, exit criteria |
| [Source register](docs/SOURCES.md) | Provider terms, adoption states, live probe evidence |
| [Decisions](docs/decisions/) | Architecture decision records (ADR 0001–0010) |
| [Agent instructions](AGENTS.md) | Working agreements and data invariants |
