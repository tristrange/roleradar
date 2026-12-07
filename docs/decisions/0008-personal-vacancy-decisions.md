# ADR 0008. Personal decisions on retained vacancies

Status: implemented and **merged** in M07A on main at `97c6961` (PR
[#25](https://github.com/tristrange/roleradar/pull/25)); both post-merge CI
workflows passed (see the
[completion report](../milestones/07a-personal-vacancy-review-report-2026-12-07.md)).
The post-merge focused correctness closeout (three findings on the undo
receipt, identical-request retries and reference action bases, all fixed with
regression tests) is recorded in the
[closeout report](../milestones/07a-focused-correctness-closeout-2026-12-07.md);
the contract below is unchanged.

## Decision

Keep saved vacancies in Browse and For You in their usual order. Mark them as **Saved** and also collect them in a dedicated **Review** destination. Moving them out of discovery would reduce repeat scanning, but it would also remove context when the owner searches again or follows an existing discovery link. Dismissal is the explicit way to hide a vacancy. A dismissal hides a resolved vacancy in both routine discovery and its retained inspection list. The Dismissed review tab and existing direct detail links provide access.

Store one row per personal decision in PostgreSQL. Each row has an ID, a state of `saved` or `dismissed`, a UTC decision time, the original RoleRadar vacancy handle, and the internal occurrence ID captured at the time of the decision. An absent decision means unreviewed. Restore clears it. Add no event history or provider snapshot. The original handle is a polymorphic reference to an active, content-free, or aliased handle, so a foreign key to `vacancies` alone would break at merge time. Validate it when the decision is created. The occurrence reference uses an indexed nullable foreign key with `ON DELETE SET NULL`. Store no title, employer, provider identifier, URL, description, rank, eligibility, or availability in the decision.

The captured occurrence is the only basis for automatically following a decision to a current group. Capture the requested alias's own lawful anchor when acting through an alias. For an active handle, use its lawful catalog anchor, or a deterministic lawful member if the handle has no anchor. Later catalog anchor changes never replace a captured anchor. An ambiguous alias or one that depends on a fallback target without a lawful anchor cannot start a decision. A retention-visible occurrence can anchor a decision even if it is stale or no longer active.

| Catalog change | Decision behavior |
| --- | --- |
| Merge with one decision or several agreeing decisions | Resolve to the one current canonical vacancy while the captured occurrences support that association. Show one row and apply the decision once. Keep the contributing records and their separate anchors for a later split. |
| Merge with both saved and dismissed decisions | Show one **Needs review** entry with both decisions. The current vacancy stays in discovery if otherwise eligible. An explicit **Restore both decisions** action clears all contributing decisions for the group. Without that action, a later split can resolve the conflict on its own. Neither timestamp nor canonical handle age picks a winner. |
| Split with a surviving captured occurrence | Follow that occurrence's current membership, including when a previously absorbed handle is restored. Apply each decision to one branch only. |
| Missing or ambiguous anchor, or ambiguous original alias | Keep the prior choice visible with its local reference and a reason. Give it no effect on discovery. The owner can clear the reference and make a fresh decision from retained content. There is no automatic reassignment or search for a lookalike. |
| Group contains an occurrence hidden by retention | Suspend automatic association while persisted membership can still depend on the hidden occurrence. Project the decision without provider content until the existing purge and replan settle membership. When a lawful captured anchor survives, resolve against the resulting group. |
| Group no longer has lawful content | Keep the prior choice as a reference-only entry labelled **Details unavailable**. The entry may carry the local reference, decision date, and an explanation. The absence of details records no lifecycle fact. |

Use the shared M03 availability and retention projection for review rows that can show catalog content. An ordinary expiry, stale observation, closed source listing, and confirmed vacancy closure have distinct labels and effects. A closed or stale vacancy may stay saved as long as its details can lawfully be displayed. A restore clears the personal decision without changing lifecycle evidence, so a vacancy reappears in discovery only when it qualifies. Source policy changes apply even to saved records. Erasure clears the occurrence pointer in the same transaction as the existing purge and replan. Current policies permit the remaining opaque local handle. If a changed policy requires severing even that reference, keep the affected source out of service until a reviewed removal path can detach it. The owner's independent decision can survive without an association. These rules extend the user-record contract in [ADR 0004](0004-reconcilable-identity-and-removal.md) and use the evidence rules in [ADR 0005](0005-availability-evidence.md).

## Private storage and recovery

The existing local PostgreSQL database owns both the catalog and decision rows. A private, consistent backup can preserve decisions together with the catalog's handle and occurrence identity. Restore them only into the same catalog lineage from a consistent backup. Numeric IDs from another catalog carry no identity authority. Reapply current retention obligations and known removals before serving a restored catalog. If a backup predates an erasure and exact removal cannot be established, purge the affected source from the restored copy before serving it or keep the copy offline. Backup storage, rotation, and disposal still have to meet the source's terms. A database purge alone does not erase old backup files. See [ADR 0007](0007-source-use-by-acquisition-mode.md).

Use the existing loopback deployment and writer lock. Review writes validate their target and prior state in the same transaction as the change. Review state never supplies match or closure evidence. Mode C results stay memory-only and have no review action or durable reference. [M07A implementation brief](../milestones/07a-personal-vacancy-review.md).
