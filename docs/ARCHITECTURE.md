# Architecture

RoleRadar runs as one Python application and one PostgreSQL database. The ingestion CLI writes job data. A local FastAPI service reads the same database. Both entry points use the same domain types and application services. [ADR 0001](decisions/0001-local-modular-monolith.md) records the stack decision.

```mermaid
flowchart LR
    CLI[Ingestion CLI] --> Runner[Ingestion service]
    Runner --> Provider[Provider adapters]
    Provider --> Sources[HTTP APIs, feeds, MCP, ATS]
    Runner --> Catalog[Vacancy catalog]
    Catalog --> DB[(PostgreSQL)]
    API[Read API] --> Catalog
    Inspector[API client or future dashboard] --> API
```

## Module ownership

| Module | Owns |
| --- | --- |
| Providers | External requests and protocol sessions, response validation, mapping into observations, and provider-specific URLs, pagination, and rate constraints. |
| Ingestion | Runs, budgets, retry policy, failure reporting, and the order in which pages are committed. |
| Vacancy catalog | Shared normalization rules, occurrence identity, canonical vacancy membership, field provenance, lifecycle evidence, and read projections. |
| Persistence | PostgreSQL mapping, migrations, constraints, and transaction boundaries. Catalog writes use one path. |
| Entry points | Local CLI and HTTP schemas, configuration and dependency wiring. Future scheduling invokes the CLI. |

Keep modules in one package. An adapter receives a configured source and fetches one page at a time. The ingestion service owns paging and hands each validated page to the catalog. Keep HTTP, MCP, Pydantic response models, and database entities on their respective sides of the contract.

```python
# Contract sketch for milestone 01. The names are illustrative.
report = ingest(source_key="freehire", scope=copenhagen_sample, max_pages=2)
jobs = list_jobs(source_key="freehire", limit=20)


class Provider(Protocol):
    def fetch_page(self, scope: SearchScope, position: PagePosition | None) -> ObservationPage: ...
```

An `ObservationPage` contains observations, a continuation position, and counts for rejected rows. The runner passes the position through as supplied by the adapter. A provider can report retryable transport, throttling, permanent request, or invalid response failures. Keep source policy and fetch scope in configuration. Add snapshot coverage declarations and durable incrementality when a source can prove their semantics. A pagination position for a changing search is scoped to one run.

An observation carries a provider-issued listing ID, source attribution and links, observed title, employer label, and available source claims. Claims can include location, language, employment type, work mode, geographic restrictions, publication, deadline, and expiry. Apply shared normalization and validation before writing the catalog. Preserve useful original values and leave fields unknown when the evidence is absent or ambiguous.

## Vacancy and occurrence identity

| Record | Purpose |
| --- | --- |
| Canonical vacancy | Stable internal identity used by searches, saved jobs, and application tracking. Several occurrences can point to it. |
| Source occurrence | Listing in one provider namespace. It stores that provider's claims, links, first and last observations, and later its verification state. |
| Ingestion run | A source and query scope, start and finish times, limits, outcome, counters, and a safe failure summary. |
| Employer and board registry | Later, verified employer key and aliases plus one or more board identities and dated evidence. A display-name match alone cannot establish identity. |

Use the provider's listing identifier within its dataset or board namespace. Query filters, cursors, employer display names, and redirects do not belong in the uniqueness key. Store immutable first observation time and update last observation with the latest successful observation. Keep publication and explicit verification separate. Use UTC for instants. Preserve date-only precision when the source provides a date without a time.

M01 creates a canonical vacancy for each new occurrence and updates existing occurrences on replay. **M02C adds deterministic cross-source matching** (`vacancy_matches` table, reversible via `reversed_at` + absorbed-vacancy snapshot): an automatic merge happens only on strong identity evidence — an upstream authoritative board identity (e.g. an aggregator row whose `source`/`external_id` claims point at the same ATS board posting) or an identical canonical employer listing URL on a host no configured provider owns. No title-only, fuzzy, embedding, or LLM matching; provider-owned URLs never drive a merge; distinct requisitions stay separate. `roleradar reconcile-matches` reconciles existing catalog entries deterministically and idempotently; ingestion matches each page's occurrences as they arrive. A source must justify why a shared ID or direct URL identifies a single posting before it can drive an automatic merge. Similar title, employer, and location can nominate a pair for review. Keep ambiguous and distinct requisitions separate. A repost with a new official identity is a separate vacancy with a possible relationship to the earlier one. [ADR 0002](decisions/0002-vacancy-identity-and-evidence.md).

Canonical vacancy fields resolve per field from the occurrence with the best **authority tier** (config `authority_tier`; employer ATS boards are 0, aggregators 1), ties broken by most recent observation — never last-write-wins. Every occurrence keeps its own claims, links, and timestamps, so attribution and conflicting evidence stay visible. Read APIs page over unique vacancy ids before limit/offset and eager-load occurrences (selectinload).

## Writes, errors, and lifecycle

A page commits as a unit. The transaction creates or updates occurrences and their canonical membership and records the committed page counters. Network calls and retry waits stay outside write transactions. If a later fetch fails, earlier committed pages remain usable. A new run can replay them without duplicating vacancies. A failed page write leaves its vacancy changes and counters uncommitted. A hard interruption can leave an interrupted run to reconcile on the next lock acquisition.

M01 runs sources sequentially. A session-scoped PostgreSQL advisory lock on a dedicated connection guards an ingestion invocation and releases when that connection closes. Database uniqueness also protects the occurrence invariant. Read-only API calls continue while ingestion runs.

Track what the source proved. A search result is a listing observation. Failed calls, limited pages, arbitrary filters, and rolling windows give no basis for marking an occurrence missing. A complete authoritative board can support a missing observation and recheck. An explicit status response can verify availability for that occurrence. Only evidence about the underlying vacancy can confirm canonical closure. Provider expiry can suppress provider content from active views without asserting canonical closure.

## Location, eligibility, and ranking

Represent work mode and eligibility independently. Work mode can be remote, hybrid, onsite, or unknown. Denmark eligibility can be eligible, ineligible, or unknown, with source evidence and the basis used to decide. Keep countries, regions, and time-zone restrictions separately when available. Resolve conflicting requirements conservatively. A provider's Denmark filter is a discovery signal.

**M02C adds a deterministic geographic eligibility classifier** (`roleradar/catalog/geo.py`): it reads only explicit, provider-stated restrictions kept as structured claims on occurrences (`candidate_locations`, e.g. Himalayas `locationRestrictions`, Jobicy `jobGeo`, Remotive `candidate_required_location`, Remote OK/WWR region-country-state; and `timezone_restrictions`, e.g. Himalayas UTC offsets). It never infers candidate ineligibility from an employer's office address, workplace location text stays separate, and conflicting evidence resolves to `unknown`. Where explicit evidence establishes a remote vacancy cannot be performed from Denmark, the normal remote view excludes it (still inspectable in the all view and via the `eligibility` filter); the classifier's evidence is stored on the vacancy and exposed by the API. Geographic eligibility is not employment authorization.

The local feed applies the configured municipality list to normalized workplace evidence. Keep that list independent of acquisition filters, which can return a wider set of candidates. [Product scope](PRODUCT.md#the-job-search).

Build an explainable baseline before model inference. Match role, seniority and experience claims, eligibility, and required versus preferred skills. Later, compare lexical search and ranking with a local model on the same held-out examples. Cache enrichment by vacancy content revision, model, and prompt or schema version. Deduplicate first and send only data permitted by the source and user. Store derived claims with evidence and their version.

## Operation

Log run and source identifiers, elapsed time, retries, counts, and sanitized failures. Keep the application and database on loopback. Treat provider links and content as untrusted. Keep browser-facing descriptions as plain text initially. Fetch only configured, reviewed provider API origins, and validate pagination and redirect targets before following them. Use source-specific display, retention, and outbound link rules at ingestion and reading boundaries.

Start with manual runs. Add a local OS schedule after measuring rate, data freshness, and missed runs while the Mac sleeps. Add a job queue or separate services only if observed workload and failure isolation call for them.
