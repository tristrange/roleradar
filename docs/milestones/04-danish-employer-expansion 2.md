# M04. Danish employer coverage and personalized relevance (DRAFT — not started)

**Status: requirements documented in M03C for review. No implementation.** M03
(A/B/C) resolves identity, availability and operational closeout first; this
milestone starts only after M03 is merged. Codex owns design and review; Mistral
owns implementation once started.

M02C found 41 Copenhagen-area vacancies among 964 collected. The primary
acquisition priority is now verified Copenhagen-area and Denmark-eligible
employer coverage, measured by incremental relevant yield — not total catalog
size. Deterministic personalization (M06A in the roadmap) follows shortly after
sufficient employer coverage exists.

## Requirements for M04 (as recorded in the M03C closeout)

1. **Explicitly verified source namespace, ATS vendor, tenant and region
   mappings.** Every enabled board must carry a verified mapping of RoleRadar
   source namespace → ATS vendor → tenant → region, with dated evidence in the
   [source register](../SOURCES.md#direct-employer-boards) — not inferred from
   source-key naming conventions. One source namespace must always identify the
   same board (M03A invariant); each new mapping is recorded before enabling.
2. **Copenhagen-first employer registry expansion.** Grow the verified
   employer registry Copenhagen-first from the existing
   [verification queue](../SOURCES.md#direct-employer-boards): store stable
   employer keys, aliases, ATS vendor, board key and region, plus dated
   employer-to-board evidence; probe each board before enabling it; support
   multiple boards/brands per employer.
3. **Reusable Ashby, Greenhouse, Lever and further ATS adapters where
   justified.** Prefer two verified tenants on one ATS before adding a second
   ATS. For each new adapter, verify tenant/region, post identity, full snapshot
   scope, termination and unlisted behavior against the provider documentation
   BEFORE enabling absence checks (a post can disappear while the underlying
   vacancy still exists). Ashby snapshot validation/quarantine from M03B is the
   model for complete-board sources; aggregator/redirect hosts stay excluded
   from identity rules (ADR 0003/0004).
4. **Shared provider pacing and scheduling as employer boards grow.** Use the
   existing `[[request_groups]]` shared host/provider quotas and per-source
   cadence; keep the single writer lock, one pass per source per cadence window,
   and no catch-up backlog. Add group caps when a host's shared quota requires
   it; keep the loopback-only boundary and the launchd-managed single scheduler
   instance (M03C `ops/scheduler.sh`).
5. **Incremental relevant Danish vacancy yield, not total catalog size.**
   Measure, on a common window, the incremental Copenhagen-area and
   Denmark-eligible canonical vacancies that would disappear from the combined
   feed without each source (roadmap "Measure source value"), plus overlap and
   unknown eligibility — never by enabling questionable sources to hit a number.
6. **Basic deterministic personalized ranking shortly after sufficient
   employer coverage.** Start from the existing discovery read path with
   explainable rules over supported fields (role, seniority, eligibility,
   skills) and private editable preferences; compare against a recency baseline
   on the same reviewed Copenhagen/Denmark-eligible sample (roadmap M06A). Not
   part of M04's first slice unless coverage proves sufficient.

## Non-goals (unchanged)

No scraping or LinkedIn, no generic aggregator expansion beyond the reviewed
register, no fuzzy/embedding/LLM matching or ranking in M04, no hosted service,
no queue or new scheduler. Keep provider content, CVs and secrets out of Git.

## Exit evidence (when implemented)

- Each enabled board: verified namespace/vendor/tenant/region mapping recorded
  in SOURCES.md with dated evidence and a bounded live probe within cadence.
- Incremental relevant-yield measurement per source on a common window, with
  overlap and unknown-eligibility counts and denominators.
- Reused ATS adapters behind the M03B snapshot/quarantine and request-group
  machinery; scheduler still a single instance under the writer lock.
- Deterministic ranking (if started) compared to a recency baseline on the same
  reviewed sample, with abstentions and unknown evidence reported.
