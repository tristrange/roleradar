# Roadmap

Only milestone 01 is specified for implementation. Each later milestone gets its own brief once the previous work supplies evidence. Milestones 02 and 04 can start with source research while the catalog work proceeds. Expose inspection early so the owner can judge whether more ingestion is worthwhile.

| Milestone | Work and dependencies | Exit evidence |
| --- | --- | --- |
| 01. Ingest and inspect | Stand up a local database, shared provider pipeline, two bounded live adapters, and an inspection API. | Persist a nonempty sample from each source. Inspect it through the API. Prove replay, isolation, attribution, and bounded fetching. See [the implementation brief](milestones/01-ingest-and-inspect.md). |
| 02. Expand acquisition | Use the M01 adapter contract to add a Denmark-first source and test MCP with the official SDK. Verify unattended use, retention, rates, and source scope. Trial a local schedule with retry budgets and source health reporting. | Demonstrate a scripted MCP search with no model. Enable persistent MCP runs only for an accepted use. If MCP remains lookup-only, verify one permitted additional Denmark-focused dataset independently. Report seven days of runs, their completion rate and freshness, plus a manual coverage sample per source. |
| 03. Resolve identity and lifecycle | Use observed overlap to add exact cross-source matching, employer aliases, field provenance, last verification, and closure reconciliation. Add documented status checks where supported. Use synthetic cases for failure modes. | Review at least 30 labelled identity pairs, including mirrors and different requisitions with matching titles. Report precision, recall and unresolved cases with counts. Require zero false automatic merges on the reviewed release set and zero closure transitions caused by partial, failed, or rolling discovery runs. Demonstrate a reversible match decision. |
| 04. Add direct employer boards | Verify two employers on one documented ATS, starting with Teton AI and Pandektes. Add a registry and one reusable adapter. Reuse lifecycle features only where board completeness supports them. | Probe both tenants independently, store dated career-page evidence, and run both with one adapter. Show overlapping and incremental relevant vacancies over a common window. Document status and publication-date semantics. |
| 05. Ship a private discovery dashboard | Build against the read API. Add local, remote, and combined views, bilingual search, eligibility evidence, and freshness. Configure the Copenhagen-area municipality list. A small version can follow M01 while source breadth develops. | Verify that the local feed includes Copenhagen and configured nearby municipalities and handles out-of-area and unresolved workplaces. Check combined-feed uniqueness, attribution, and unknown eligibility in the daily discovery flow. |
| 06. Add evidence-based ranking | Start with editable experience and skill preferences, deterministic rules, and a labelled bilingual evaluation set. Trial local Ollama or MLX only for tasks where a model can improve results. | Compare against the same held-out rules baseline. Report requirement extraction precision and recall, eligibility errors, ranking quality at the top 10, abstentions, latency, and cost. Keep only features with measurable value. |
| 07. Add tracking and analytics | Store save, dismiss, applied, interview, and outcome data against canonical IDs. Add skill gaps and source health summaries, then market trends once history supports them. | Demonstrate actions through refresh and match correction. Verify aggregate counts and denominators against underlying rows, and test private backup and restore. |
| 08. Close measured coverage gaps | Audit a sample of employer boards and permitted alternatives. Consider alert emails, manual imports, structured job-page metadata, and permitted extraction only where the audit shows a recurring gap. | Publish an internal gap audit before implementing a new method. Show incremental relevant yield at an acceptable operating and maintenance cost. |

## Public portfolio demo

Prepare the demo after the discovery dashboard is usable. Show discovery and provenance with a separate synthetic dataset. Verify that the demo runs with the private database and provider credentials absent and makes zero live ingestion requests. The owner authorizes publication.

## Measure source value

Use a common query or label definition and a common time window. Show the denominator and report incomplete runs. After identity matching is available, compute the following measures by source.

- Run completion rate is successful finished runs divided by attempted runs. Report partial and failed runs separately. Measure freshness from the most recent successful observation or verification, and report provider publication lag separately.
- Duplicate rate is occurrences whose canonical vacancy is also represented in another source, divided by observed occurrences. Record which sources share the same upstream board.
- Incremental relevant coverage is the count of relevant canonical jobs that would disappear from the combined feed without that source. Review at least 20 sampled sightings per source when available. Report reviewed counts and unknown items separately. This measures the collected feed and does not estimate the whole job market.
- For a wider coverage check, spot-check real employer boards and current sources outside the collection. Log misses and their likely cause before expanding acquisition.

## Decide when evidence arrives

| Decision | Trigger |
| --- | --- |
| Write a retention and removal procedure per source | Before enabling unattended collection or backups containing live data. Include derived data when its source restricts reuse. |
| Choose a scheduler and wake-up policy | After a week of manual or supervised ingestion establishes the needed cadence and demonstrates sleep behavior. |
| Choose retained content and revision history | Before storing full job text or enriching vacancies. Check source rights, distinguish edits from reposts, and keep enough evidence to reproduce user-facing claims. |
| Choose server-rendered pages or React with TypeScript | When dashboard interactions are specified. Start with the smaller approach that satisfies them and keep the API independent. |
| Add PostgreSQL full-text search, `pg_trgm`, or `pgvector` | When bilingual search, candidate generation, or retrieval evaluations show a gap and quantify improvement. Add each extension separately. |
| Decide whether job data or a profile can leave the Mac | Before hosted AI inference, profile sync, or cloud deployment of the private app. Follow the [product decisions](PRODUCT.md). |
