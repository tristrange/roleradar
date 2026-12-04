# ADR 0004. Reconcilable vacancy identity and source removal

Status: accepted and merged in M03A (`1ddb418`). M04 proposes explicit board binding in [ADR 0006](0006-employer-board-identity.md).

Date: 2026-12-03.

Supersedes the merge, reversal, and retention mechanics of ADR 0002 and M02C–M02D. Retains ADR 0003's posting-level URL requirement and ADR 0002's provenance boundaries. The verified ATS exception below supersedes ADR 0003's blanket exclusion of configured provider hosts.

## Decision

Keep occurrence ownership keyed by provider namespace and external ID. Compute current grouping from supported posting-level evidence and durable operator rejections. Compare all relevant occurrences and current groups together. A posting key asserted by a mirror is useful only under a reviewed mapping. The generic provider-host block also catches configured Ashby hosting today. Allow the public posting host of a verified ATS through a typed, allowlisted host/tenant/posting parser. Keep redirect and aggregator hosts excluded. Contradictory strong identifiers and rejected pairs can prevent a transitive merge. Field authority resolves presentation claims after grouping and has no vote on identity compatibility. See the [M03 algorithm and acceptance contract](../milestones/03-identity-and-lifecycle.md#identity).

Compute the affected partitions before changing membership. Start with a simple indexed evidence build and a shared partition planner. A full pass over minimal identity facts is acceptable at current catalog size if the completion report measures the cost; scope writes to changed groups. This replaces first-hit row moves and snapshot replay. A greedy sequence of pairwise moves would make conflict resolution depend on which component formed first. An event-sourced identity system would retain more data and complicate required purges.

## Stable references

Separate the internal vacancy handle from the current catalog projection. The existing active handle remains if its group stays intact. A merge picks an existing survivor by earliest handle creation time then ID. An absorbed handle remains resolvable through its anchor when that anchor survives. A split keeps the active handle with its anchor, restores eligible absorbed handles for other components, and allocates new handles where needed. Choose stable ties by occurrence namespace and external ID. If an anchor is removed and the group remains intact, keep the active handle with a surviving member. If the remainder splits and the lost anchor cannot disambiguate it, keep that handle as a content-free unresolved reference. Handles are never reused for unrelated work. Existing numeric IDs may legitimately differ between independently built catalogs with different ingestion histories. Their grouping must agree given the same current evidence and rejections.

Later saved and application records will have their own IDs and refer to a stable vacancy handle and optionally a permitted occurrence anchor. A merge leaves records intact. A split follows a surviving captured anchor, otherwise the record needs review. No automatic duplication, dropping, or reassignment across split branches. A content-free handle remains when no lawful source content survives. User-entered notes and progress survive independently. Copying provider text, IDs, links, or snapshots into a user record remains subject to source policy.

Canonical first discovery is the earliest RoleRadar first observation among members whose discovery evidence may still be retained. Preserve occurrence first observation on replay. A split or required purge can advance the date or leave it unknown. Handle creation time is separate and must not appear as discovery time.

## Correction and erasure

Correction records an unordered rejected pair, or the cross-pairs of a reviewed partition, and replans in one transaction. Rejections are checked across candidate groups and survive reconciliation. Store opaque local endpoint references where they suffice and retain provider identifiers across deletion only with a documented permission basis. For a required-erasure source with no permitted durable key, disable its automatic matching eligibility so reingestion cannot recreate a rejected match. Never preserve a hash of restricted data as a substitute for permission.

Apply source removal to evidence, snapshots, catalog projections, and logs. Keep a typed, allowlisted removal record with source namespace, operation time, reason, and counts. Keep permissible internal handles free of source content. Removing an evidence endpoint can split the remaining graph. Recompute surviving fields from surviving independently sourced claims. Do not copy claims to keep a vacant projection alive. Removal alone carries no information about vacancy closure.
