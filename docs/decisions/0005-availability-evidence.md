# ADR 0005. Availability derived from scoped evidence

Status: accepted and merged in M03B (`ea185bb`) with follow-ups in M03C (`03f6839`).

Date: 2026-12-03.

Extends the lifecycle section of [ADR 0002](0002-vacancy-identity-and-evidence.md).

## Decision

Store compact, typed latest facts for positive observation, direct listing verification, authoritative snapshot coverage, and applicable expiry. Keep their timestamps, scope, and evidence basis separate. Derive a discovery state from those facts and the current time. A single mutable lifecycle enum would lose the distinction between discovery, verification, and a negative result. An unrestricted event log would complicate removal and is unnecessary for this milestone.

A valid direct status refers to the target it actually checks. Jobicy status is about the Jobicy listing. Ashby can attest that a posting is currently published on a tenant board. Disappearance from a complete board flags the occurrence as missing and due for recheck. Publication, public listing, and underlying vacancy closure are distinct. Reserve canonical confirmed closure for an explicit, applicable signal about the underlying vacancy with current conflicts resolved. The M03 production adapters do not supply that signal. Cover the rule with synthetic evidence.

Normal discovery surfaces fresh observed and verified-active vacancies that have an eligible source link. Inspection can show stale, missing, expired, conflicting, provider-closed, and canonical-closed cases with a reason and evidence time, where retention permits. Source removal and statuses that suppress discovery must be effective before pagination and apply links must respect the contributing occurrence's state.

The [M03 brief](../milestones/03-identity-and-lifecycle.md#availability-and-discovery) defines precedence, provider coverage checks, and operational limits. The [source register](../SOURCES.md#m03-lifecycle-and-retention-evidence) records the source evidence.

M04 starts each new employer board with positive-only discovery. Certifying omissions requires independently reviewed full-snapshot evidence for that board and its endpoint profile. See [ADR 0006](0006-employer-board-identity.md).
