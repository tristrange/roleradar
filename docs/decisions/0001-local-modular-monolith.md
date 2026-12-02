# ADR 0001. Local modular monolith with PostgreSQL

Status: accepted for the first milestone.

Date: 2026-12-02.

## Context

RoleRadar starts on one Mac and serves one user. The first meaningful result is two independently populated sources in a database, inspectable from a local API and CLI. Correctness depends on repeatable writes, source-specific evidence, and later changes to vacancy identity.

## Options considered

| Design | Consequences |
| --- | --- |
| Fetch scripts with local SQLite and a CLI | Fastest path to the first list, and a valid option for a smaller project. An installed server and network port are unnecessary. Concurrent update behavior, migrations, and any PostgreSQL search support would be exercised after a database change. |
| One Python application and one PostgreSQL database | Exercises constraints, transaction behavior, migrations, and independent read/write entry points in the first slice. Adds one local database process and a CI service. |
| Separate ingestion service, scheduler, and API | Independent deployments and scale could help if ingestion becomes long-running. A personal workload has neither that need nor an operator for additional services and a queue. |

## Decision

Use the second design. Run application code through uv and use Docker Compose for PostgreSQL. Pin Python 3.13 and a supported PostgreSQL major in the first implementation. Pin the same runtime and database major in CI. Use SQLAlchemy 2 with psycopg 3 and Alembic. One owner runs the first ingestion command sequentially, with one lock per database for concurrent invocations. FastAPI serves read-only views. The CLI and API compose the same application modules and do not call each other over HTTP. [uv project sync](https://docs.astral.sh/uv/concepts/projects/sync/), [SQLAlchemy PostgreSQL dialect](https://docs.sqlalchemy.org/en/20/dialects/postgresql.html).

Start with synchronous HTTPX and SQLAlchemy. When an MCP adapter enters the shared pipeline, use one run-scoped client session. Decide at that point whether an adapter-owned bridge or an async runner is simpler. Keep the provider data and persistence contracts transport-neutral. [Official Python MCP SDK](https://github.com/modelcontextprotocol/python-sdk).

Use FastAPI for typed inspection responses and an OpenAPI contract. Keep ingestion behind the CLI while it is a local maintenance task. Use SQLAlchemy for mappings and transactions and Alembic for repeatable schema changes. Start with PostgreSQL's native constraints and indexes. This slice needs no search service or database extensions.

## Revisit when

- External users, availability while the Mac sleeps, or a wider privacy boundary require a hosting decision.
- Measured run duration, contention, or data volume calls for concurrency beyond one ingestion command at a time.
- Search evaluation shows an improvement from PostgreSQL full-text search, trigram candidates, or embeddings. Add each extension only for a demonstrated use case.
