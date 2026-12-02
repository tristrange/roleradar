# Development

The initial checkout has documentation only. Milestone 01 adds the commands below and updates this guide with the actual setup and output. The architecture pass found uv and a working Docker Compose engine on the development Mac. The system Python is independent of the project's pinned runtime.

## Run locally after milestone 01

1. Install uv and a Docker engine with Compose.
2. Run `uv sync --locked` from the repository root.
3. Create and start the local PostgreSQL service using `docker compose up -d db`. Configure the local database URL from the committed example configuration.
4. Run `uv run alembic upgrade head`.
5. Run the two bounded live commands in [the milestone](milestones/01-ingest-and-inspect.md#implementation-sequence).
6. Run `uv run roleradar serve`. Query the loopback API at `http://127.0.0.1:8000/jobs` or open its local OpenAPI documentation.

Keep account credentials and local settings out of version control. Bind the database and API to loopback. Keep live sample data in the local database. Use the documented disposable setup to remove sample data when finished.

## Verify a change

Run the formatter check, lint, type check, and pytest using the locked project environment. Use a disposable PostgreSQL database for migration and persistence tests. Configure tests with a separate URL from the development database. Document a repeatable command to create this database and run the complete suite.

Ordinary tests and CI use synthetic provider responses and make no external provider calls. Run the live probe explicitly when verifying provider availability, schema, filters, authentication, rate behavior, or costs. Record request shape, scope, outcome, and safe counts in the source register. Respect the provider's request and retention rules.

Review public PR text, screenshots, and CI logs and artifacts for live provider content, secrets, and personal data. Use synthetic records in examples and screenshots. Report live checks with request shapes, aggregate counts, and sanitized failures. [GitHub repository visibility](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/managing-repository-settings/setting-repository-visibility).

## Hand a milestone back

Branch from the reviewed base and keep changes scoped to the milestone. Run the brief's acceptance checks and add a dated completion report next to the brief. Include exact commands, test results, safe live counts, and outstanding dependencies. Preserve local databases and existing workspace changes. Use the [agent instructions](../AGENTS.md) to route architecture and scope decisions.
