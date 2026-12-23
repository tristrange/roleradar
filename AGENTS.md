# Working on RoleRadar

RoleRadar is a single-user job search tool for Copenhagen-area roles and remote roles available from Denmark. Keep the approved milestone small enough to run and review end to end.

## Start a milestone

1. Read the assigned brief in [docs/milestones](docs/milestones/) and the [architecture](docs/ARCHITECTURE.md). Use the [roadmap](docs/ROADMAP.md) for status and dependencies.
2. Before changing acquisition, read the matching entry in the [source register](docs/SOURCES.md). Verify the intended use and record new evidence there. Use synthetic fixtures in the repository.
3. Before changing identity, lifecycle, persistence, or access boundaries, read the relevant decision in [docs/decisions](docs/decisions/). Record a superseding decision when the contract changes.
4. Work on a focused branch, preserve existing checkout changes, and use the checks in the milestone brief.
5. When behavior changes, update the owning docs: [README](README.md), [PRODUCT](docs/PRODUCT.md), [ARCHITECTURE](docs/ARCHITECTURE.md), [DEVELOPMENT](docs/DEVELOPMENT.md), [PRIVATE-HOSTING](docs/PRIVATE-HOSTING.md), [ROADMAP](docs/ROADMAP.md) as applicable.

## Responsibility

Codex owns architecture and milestone review. Mistral owns implementation, routine debugging, tests, and implementation documentation. Within the brief, choose package structure, names, and ordinary defaults independently. Raise decisions that change the product scope, source access or rights, recurring cost, privacy boundary, or durable data guarantees. Continue any work that can proceed independently.

Use the brief's completion report to hand back evidence. Identify remaining gates and leave the work ready for review. The owner authorizes publication, deployment, and merging.

## Data invariants

- Give each occurrence its provider namespace and external ID. Preserve provenance and distinguish upstream timestamps from RoleRadar observations.
- Treat provider failures and incomplete or filtered results as insufficient evidence of absence. Record confirmed closure only from a documented signal.
- Keep remote work mode, Denmark eligibility, and the evidence for that eligibility as separate facts. Leave uncertain facts unknown.
- Keep provider content, CVs, application records, and secrets out of Git and ordinary logs. Send only the fields a supported integration needs. Preserve source-specific attribution and link rules.
