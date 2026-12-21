# ADR 0009. Private RoleRadar on the owner's Mac

Status: proposed, 2026-12-07. Baseline `a5d88ad`. This ADR supersedes the localhost-client restriction in [ADR 0001](0001-local-modular-monolith.md) and [ADR 0008](0008-personal-vacancy-decisions.md) for an explicit private deployment. The listeners stay on loopback. ADR 0004 and ADRs 0007–0008 still govern erasure, source use, and personal decisions.

## Decision

Run one FastAPI process on the owner's MacBook Air and use the existing PostgreSQL 17 database. FastAPI serves the production React build and API under one origin. Tailscale Serve terminates HTTPS on TCP 443 at the Mac's single MagicDNS FQDN and proxies `/` over HTTP to `127.0.0.1:8000`. PostgreSQL publishes only `127.0.0.1:5432` through Docker Desktop. The Mac stays the provider client. RoleRadar uses the existing Python, uv, and React/TypeScript/CSS tools.

```mermaid
flowchart LR
    Phone[Owner iPhone or approved desktop] -->|Tailnet HTTPS 443| Serve[Tailscale Serve on the Mac]
    Serve -->|HTTP on 127.0.0.1:8000| App[FastAPI and built React app]
    App -->|Loopback 5432| DB[(Existing PostgreSQL)]
    Scheduler[Authorized launchd scheduler] --> DB
    Scheduler --> Providers[Reviewed providers]
    App -->|Explicit live action| Providers
```

Use the free Personal plan and personal-use Docker Desktop. The target is zero recurring hosting charges using the existing Mac and internet connection. Tailscale's coordination service and, where needed, encrypted relays are dependencies. The HTTPS certificate publishes the hostname in Certificate Transparency. Pick a neutral machine and tailnet name and settle it before installing the PWA. [Tailscale free plans](https://tailscale.com/docs/account/manage-plans/free-plans-discounts) · [Connection types](https://tailscale.com/docs/reference/connection-types) · [HTTPS certificate disclosure](https://tailscale.com/docs/how-to/set-up-https-certificates) · [Docker Desktop licensing](https://docs.docker.com/desktop/setup/install/mac-install)

### Access and browser threats

| Threat | Control |
| --- | --- |
| Internet, LAN or unrelated tailnet peer reaches content or actions | The owner reviews the effective tailnet policy before enabling Serve. Allow only the named personal client devices to the Mac on `tcp:443`. Keep ports 8000 and 5432 on loopback. Keep Funnel, router forwarding, node sharing, and public listeners disabled. |
| Authorized device is lost or its account is compromised | Use device approval and strong sign-in on the tailnet account. Revoke the device and remove its selectors. Disable the Serve mapping if access is in doubt. Treat approved devices, the Mac and its local processes, tailnet administrators, and the owner's sign-in as trusted. Host compromise is outside this boundary. |
| An attacker-controlled page causes a review write or a provider request from an approved browser | Require the configured exact HTTPS origin on private writes and live POSTs, reject conflicting Fetch Metadata if supplied, insist on bounded JSON, and keep CORS disabled. Check target and prior state in the existing writer transaction. |
| Host or forwarding header spoof changes the origin or bypasses auth | Check the actual loopback socket peer, exact HTTP Host and the single proxy-authored owner login. Ignore generic forwarding headers and disable Uvicorn proxy header processing. Reject Funnel-marked and missing, duplicate, or foreign identity values. These checks cover static files, API reads, errors, and actions. |
| Browser restores expired live results or erased catalog content | Keep API responses and sensitive browser state network-only. Hide and invalidate sensitive views before a page can be suspended, then render from fresh authorized reads after restoration. Start with no service worker. |
| Logs, backups or a second device retain provider or personal content | Keep approved data on the Mac and its reviewed backup media. Suppress request URLs, queries, bodies, identity headers, action bases, and receipts in logs. Apply source rules to restored data before serving. Treat a device's screen and OS snapshots as part of the trusted device boundary. |

### Trusted proxy and configuration

`local` is the default deployment mode and needs no Tailscale setup. `tailscale-serve` is an explicit private mode with exactly one HTTPS origin and one owner login in private configuration. The running process uses one mode at a time. In private mode, access from the host Mac also uses the configured HTTPS URL. Direct loopback requests without proxy identity get no private content. A local process with arbitrary access to loopback can impersonate Serve, so the proxy header is an assertion within the trusted Mac boundary. An origin check alone supplies no authentication. M09A.1 specifies validation and how to prove Mac self-access on the supported client.

Read the Serve docs and inspected the released `v1.106.4` HTTP proxy and identity code. With the TCP-backed HTTP target, the rewrite preserves inbound `Host`, passes the browser's ordinary `Origin` without deriving one, and sets its own `X-Forwarded-Host`, `X-Forwarded-Proto`, and `X-Forwarded-For`. Serve removes incoming identity and Funnel markers, including underscore variants. It supplies the user login for an identified user node, omits it for tagged nodes, and adds a Funnel marker for Funnel traffic. HTTPS handler selection uses SNI, so a working certificate is insufficient evidence of an acceptable HTTP Host. These are source observations. The owner-approved synthetic probe must confirm behavior on the installed Mac variant and Safari before live use. [Serve documentation](https://tailscale.com/docs/features/tailscale-serve) · [Released proxy source](https://github.com/tailscale/tailscale/blob/v1.106.4/ipn/ipnlocal/serve.go)

### Source use

Serve changes where the same owner can read data. It adds a second device and an encrypted network transit path, with the same provider client, request scopes, and retention modes. It does not create a public feed or give another person access. The current source register gives a basis for proposing private personal viewing. Provider-specific terms can still govern remote delivery, device copies, attribution, retention, or removal. Before production rollout, review the actual catalog sources and both live allowlists against current evidence. Record the approved usage in the source register. Hold live exposure for any unresolved retained source until the owner reviews an enforceable exclusion or resolves the terms. Turning off acquisition alone leaves retained rows readable. [Source register](../SOURCES.md) · [ADR 0007](0007-source-use-by-acquisition-mode.md)

Keep links and attribution on the phone as on desktop. Himalayas expiry/removal includes visible content and affected backups. Jobicy, Remotive, Remote OK, Arbeitnow, and WWR RSS keep their separate attribution and link rules. Lever Veo and Inpay and Careers Denmark remain explicit mode C actions under their existing approvals. Keep the provider call on the Mac and send only existing supported fields. No external analytics, fonts, or proxy cache is needed for this deployment. [Himalayas API terms](https://himalayas.app/api) · [Remotive public API](https://github.com/remotive-com/remote-jobs-api) · [Careers Denmark policies](https://careersdenmark.dk/policies)

### Enforceable read-boundary exclusion for unresolved retained boards

For a retained source whose private display is unresolved, the owner can hold it out of the first private deployment with an enforceable, validated exclusion instead of relying on acquisition being off. The deployment-specific namespace list lives only in the git-ignored `config.toml` as `api.private_excluded_namespaces` (tracked examples use placeholders); it is valid only with `deployment_mode = "tailscale-serve"`, and config validation fails closed on invalid or unknown keys, duplicates, local-mode contradiction, and any namespace that also appears on `[live_lookup].allow` or `search_allow` (contradictory live allowlists are a startup error, and the live service guards again at runtime).

When set, the running app omits, at one request snapshot, every vacancy tied to an excluded namespace — an occurrence directly on that namespace, a typed upstream claim or ATS listing or application link from another provider that resolves to that board through the same registry machinery as the planner (ADR 0006), or a closure fact attested by that namespace. The omission is fail-closed at the whole-vacancy level: partial filtering could let excluded contributions leak through canonical fields, aliases, or identity references, so a mixed-source vacancy is omitted entirely while unaffected records behave normally. Ambiguous access (a claim or URL that does not resolve to a registered board) stays inspection evidence and does not tie the vacancy. The affected surfaces are `GET /jobs` (all views, filters, relevance order, totals, pagination, both availability modes), `GET /jobs/{id}` (direct and aliased handles answer 404), `GET /catalog/summary` (source/totals/derived counts), `GET /ingestion-runs`, `GET /sources[/key]`, the live board/search listings and dispatches, and the Review surface: an excluded group appears only as a content-free, non-actionable reference, no action basis is issued for it, and review writes and Undo are refused against it (Undo recreates any captured occurrence reference detached). A legacy content-free review reference that cannot expose excluded content may be retained on that basis.

Source health inventory, freshness and due status rechecks use the visible vacancies, including for any permitted source with mixed vacancies. Historical ingestion runs for permitted sources remain source-level request and run accounting.

The exclusion is a read/write-time boundary only: no data migration, purge, or second deployment; the database keeps the retained rows and the ordinary `local` view is unchanged. Roll back by removing the key (or the whole list) from the private config and restarting. Caveats: the tie set is computed from current occurrences, typed claim/URL resolution, and closure facts — match edges and rejection rows are internal and never served, but they are not re-derived for the boundary; a source whose terms resolve later simply leaves the exclusion list after owner review, and its retained rows reappear with their existing attribution and lifecycle state.

## Operation and portability

Use macOS user LaunchAgents and Docker Desktop at owner login. The web service and scheduler have separate start authorizations. The Mac can serve while awake, logged in, connected, and ready. Record gaps during sleep, power loss, logout, network changes, and dependency startup. Preserve one database and one web process, including the process-local M07A Undo receipt. A release restart discards the receipt. The durable decision remains in the same catalog lineage.

Keep the origin policy behind runtime configuration and the launchd tooling in `ops/`. The same app, built frontend, and database schema can run on a different private host. Any future cloud origin requires a reviewed authentication and proxy boundary, cost review, and source-use decision.

To roll back private access, turn off the specific Serve mapping first and verify remote denial. Stop the private process, clear private mode, and resume ordinary loopback operation with the same database. Stop scheduler authorization separately if changing operation or entering maintenance. [Owner guide](../PRIVATE-HOSTING.md)

## Implementation order

1. [M09A.1 private HTTPS access](../milestones/09a.1-private-remote-access.md)
2. [M09A.2 macOS operation and recovery](../milestones/09a.2-automatic-operation.md)
3. [M09B installed iPhone experience](../milestones/09b-iphone-pwa.md)
