# Milestone 01. Ingest and inspect live vacancies

Status: ready for implementation by Mistral.

## Objective

On a fresh local install, ingest small samples from Freehire and Jobicy. Inspect them through a read-only API with attribution, original URLs returned by each provider, and honest timestamps. Prove that replay and failure preserve the catalog.

Read [architecture](../ARCHITECTURE.md), both [ADRs](../decisions/), and the [source entries](../SOURCES.md#milestone-01-sources). The work uses a private, loopback-only environment with zero paid API usage.

## Implementation sequence

1. **Recheck live access first.** Review the two source entries and their terms. Use the bounded milestone runs below as the live smoke. An early throwaway probe can replace the source checks until the CLI exists. Document and continue independently if a provider is temporarily unavailable. Raise a change in use rights, cost, or source selection before substituting a source or expanding access.
2. **Set up one runnable package.** Add `pyproject.toml`, `uv.lock`, the pinned Python version, example configuration, and ignore rules. Use Python 3.13, HTTPX, FastAPI with Pydantic response models, PostgreSQL, SQLAlchemy 2 with psycopg 3, Alembic, and pytest. Use Ruff for formatting and linting, and choose one Python type checker. Use Compose for the database and the same schema and database major in GitHub Actions.
3. **Implement one complete provider path.** Start with Freehire. Use one initial migration for canonical vacancies, source occurrences, and ingestion runs. Implement the synchronous provider contract and shared ingestion service once. Prove repeatable writes through the CLI and make the result visible through the API.
4. **Add Jobicy using the same path.** Use real differences in identity, cursor paging, rate limits, geography, and dates to verify the shared contract. Keep both sources independently configurable and disableable. A disabled source makes zero requests.
5. **Run bounded live ingestion and inspect the results.** Use the defaults in [the source register](../SOURCES.md#milestone-01-sources). Keep an equivalent documented command if flags change.

```sh
uv run roleradar ingest --source freehire --max-pages 2 --page-size 5
uv run roleradar ingest --source jobicy --max-pages 2 --page-size 5
uv run roleradar serve
curl -fsS 'http://127.0.0.1:8000/jobs?source=freehire&limit=5'
curl -fsS 'http://127.0.0.1:8000/jobs?source=jobicy&limit=5'
curl -fsS 'http://127.0.0.1:8000/ingestion-runs?limit=5'
```

Limit the first live run to two pages of five per provider. Count retries as requests. Respect the Jobicy cadence when repeating real checks. Use synthetic replay for deterministic verification.

## Required behavior

### Fetch and persist

- Give each adapter its own typed parsing and mapping. Freehire uses `public_slug` and offset, and Jobicy uses `id` and `nextCursor`. Treat search filters and pagination as run data. Freehire's ignored scope parameters make the response unsuitable for this run.
- Persist only normalized metadata needed for inspection. Keep title, provider employer label, displayed location, available work mode and employment type, source geography text where present, and available publication and expiry data. Keep source name, provider listing ID, upstream references where present, and provider listing and apply links with their original meanings. Do not retain response bodies, full descriptions, contact details, account data, or model-generated summaries.
- Use one unique occurrence per `(source_key, external_id)`. Link a new occurrence and canonical vacancy in the same transaction. Replay preserves both IDs and the first observation time. An accepted re-observation updates last observation and can update mutable source claims, including links. Leave publication and last verification unknown where evidence is missing. M01 does not perform explicit per-listing verification, so its verification timestamps are null.
- Validate row identity and required inspection fields. Count rejected rows with safe reasons. A mixed valid and rejected page persists valid observations and makes the run partial. A response with an invalid envelope fails the page. A well-formed empty response is a valid observation of zero matches for that scope.
- Commit a page and its counters atomically. Use a database lock for ingestion, kept on a dedicated connection. A failed page rolls back and the run reports failure or partial success. On retry after process interruption, release the lock on connection close, reconcile the stale run record on next acquisition, and start a fresh run. The same source occurrence can be seen in several query scopes without creating a second vacancy.
- Set finite connection, read, and run budgets. Start with 5-second connect and 15-second read timeouts, three attempts per page, and a 90-second run budget. Reuse one HTTP client per run. Retry transient errors and 429s with backoff and jitter, and respect `Retry-After` within the run budget. Stop when retrying would exceed that budget. Cap pages and reject repeated cursors. Apply RoleRadar's one-second minimum between Jobicy requests within a pass and enforce any stricter provider settings. Record why a source ended, including normal exhaustion, a configured bound, or an error.
- Record run ID, source, scope, outcome, elapsed time, stop reason, pages committed, rows seen, rejected, inserted and updated, and retry count. Distinguish an exhausted query from a successful bounded sample. A fetch or write failure after an earlier commit reports a partial run. A failure before any commit reports a failed run. Partial or failed invocations exit nonzero and preserve earlier committed pages. A source outage, an empty search, or an exhausted rolling feed changes no previously stored occurrence's availability.

### Inspect

- Expose `GET /jobs`, `GET /jobs/{id}`, and `GET /ingestion-runs`. Bound list sizes and use stable ordering. Add a source filter to jobs and runs. Give callers a way to page lists. Include source occurrence metadata in each job response.
- Show provider credit and provider links in the response. Leave operator-facing strings and URIs as data. Use valid HTTP(S) links and preserve provider redirect and attribution requirements.
- Include work mode, Denmark eligibility, and raw geographic evidence as separate fields. Leave Denmark eligibility unknown in this milestone. A Jobicy feed filter can select candidates, and the same flag is insufficient to confirm eligibility.
- Treat the read API as sample inspection. An observed row has no implied current availability. Distinguish an elapsed provider expiry from current observations in the response. The application stays on loopback and uses explicit ingestion commands.

## Acceptance checks

| Check | Evidence required |
| --- | --- |
| Fresh install | The locked environment and a clean PostgreSQL database work from documented commands. Alembic applies the initial migration and can run again at head. |
| Live data | One bounded run for each provider persists at least one uniquely identified real vacancy. Report rows and pages for each source and the actual observed location evidence. If an endpoint returns zero or is unavailable, document the live gate as pending and preserve the deterministic results. |
| Replay | Run each two-page synthetic source twice in the same database. The second run creates zero new occurrences or canonical vacancies. Stable IDs and first observations match. Changed links or titles update only the expected occurrence. |
| Identity | Explicit cases cover the same provider ID across two sources, across two query scopes on the same source, and two same-title listings with distinct IDs. |
| Failure and concurrency | Simulate throttling, a timeout and retry exhaustion, malformed rows, invalid envelopes, repeated pagination, and a second ingestion invocation under the lock. Test page rollback and a page-one success followed by page-two failure against PostgreSQL. Assert preservation of the first page and absence of false closure. |
| Inspection | Assert the three API routes return stable paged results, source attribution and source-specific links, nullable timestamps, distinct work mode and eligibility, and useful failure summaries. Check unknown IDs and invalid list bounds. |
| Offline checks | Formatter, lint, types, and pytest pass in CI without external provider calls. Test against the same PostgreSQL major used locally. |
| Safe changes | Confirm no real provider payloads, local databases, personal data, or secrets appear in the diff. Confirm source disabling and no implicit network call on server startup. |

## Non-goals

Cross-source matching, employer normalization, explicit status polling, closure and repost logic, scheduled ingestion, MCP integration, additional adapters, production hosting, frontend work, CV processing, LLMs, scraping, and LinkedIn integration are later milestones. M01 records evidence that supports those decisions.

## Deliverables and completion report

Ship the project configuration, migrations, CLI, adapters, read API, synthetic fixtures, tests, and CI. Update [the development guide](../DEVELOPMENT.md) with commands that ran and [the source register](../SOURCES.md) with new live evidence. Add a dated report under this directory with these items.

1. Branch, head commit, setup and verification commands, and exact check results.
2. Per-source live request scope, request and page counts, insert and reject counts, aggregate location observations, and any source usage limits encountered.
3. Acceptance criteria met or pending, with reproducible evidence for replay, page failure, and source isolation.
4. Owned decisions that differ from this brief, any schema or provider-contract changes, and questions for the architecture review.

## Mistral handoff

Implement this milestone on a new branch from the reviewed documentation revision. Run the automated and bounded live checks, document the results, and hand the branch back to Codex for architecture and milestone review.
