# ADR 0002. Vacancy identity and source evidence

Status: accepted for the first milestone.

Date: 2026-12-02.

## Context

A provider may change a listing's title, link, or deadline. Two requisitions at one employer may have the same title. A provider can return a paginated search, a rolling feed, an authoritative current board, or a status response. Those results carry different evidence.

## Decision

Give the canonical vacancy an internal ID. Assign each source occurrence a unique pair of source namespace and provider-issued listing ID. A namespace identifies the provider dataset or ATS board. Search parameters define the scope of a run and do not change the occurrence identity. Repeated records update the occurrence and preserve the original discovery time.

Start with one canonical vacancy per new occurrence. Add exact cross-source matching only after collecting overlapping examples. Use a trustworthy shared employer board posting ID, documented requisition ID with matching namespace semantics, or a verified employer listing URL that uniquely identifies a posting. Preserve the original outbound URL separately and leave provider redirects opaque. Similarity can propose candidates for review after there is a labelled baseline. Record the match evidence and keep occurrence links reversible. Saved or tracked vacancies need explicit merge and split behavior before automatic changes can affect them.

Store the source claims used to present a job. Resolve a field from permitted, authoritative employer evidence when available. Resolve ties using field-specific evidence and recency. Keep conflicting evidence available and honor attribution and required outbound links even when another source supplies a field.

Record observation, verification, publication, deadline, and expiry independently. A completed filtered search or a rolling feed cannot establish disappearance. In a documented complete authoritative snapshot, omission can mark an occurrence missing and trigger recheck. Confirm closure through an explicit, attributable signal. An aggregator can confirm its own listing closed. Closing the canonical vacancy requires evidence about the underlying vacancy and resolution of current conflicting evidence.

## Alternatives

A flat row per posting URL would be small, but redirect URLs and mirrored listings would either duplicate jobs or discard provenance. Automatic fuzzy matching on title and employer would combine legitimate separate requisitions, and a later split could move user actions to the wrong role. The two identities give us safe replay now and room to match sources after examining the evidence.
