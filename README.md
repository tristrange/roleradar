# RoleRadar

RoleRadar is a personal job intelligence platform for finding software, AI, machine learning, and data engineering vacancies around Copenhagen or available remotely from Denmark. It brings listings together, preserves where they came from, and will help surface roles suited to someone with limited professional experience.

The code is public. The job-search instance and its live data are private. The planned portfolio demo uses synthetic data. [Product and data boundaries](docs/PRODUCT.md#public-code-and-private-data).

The first implementation milestone (ingest and inspect) is implemented: a local PostgreSQL database, an ingestion CLI, and a read-only inspection API. Quick start from the repository root: `uv sync --locked`, `docker compose up -d db`, `uv run alembic upgrade head`, then `uv run python -m roleradar serve` (the API at `http://127.0.0.1:8000`). See [development](docs/DEVELOPMENT.md) for the full workflow.

| Start here | Use it to |
| --- | --- |
| [First implementation milestone](docs/milestones/01-ingest-and-inspect.md) | Build and verify the first working slice. |
| [Second implementation milestone](docs/milestones/02-expand-acquisition.md) | Expand sources in batches M02A–M02D, schedule ingestion, and browse the catalog. |
| [Product](docs/PRODUCT.md) | Understand the job search, feed behavior, and owner decisions. |
| [Architecture](docs/ARCHITECTURE.md) | See how providers, vacancy identity, storage, and read clients fit together. |
| [Source register](docs/SOURCES.md) | Check live probe results, provider terms, and the acquisition queue. |
| [Roadmap](docs/ROADMAP.md) | See milestone order, dependencies, and exit criteria. |
| [Development](docs/DEVELOPMENT.md) | Follow the local development and review workflow. |
| [Agent instructions](AGENTS.md) | Find the context and rules for a milestone. |

Architecture decisions live in [docs/decisions](docs/decisions/).
