# M06A. Deterministic personalized relevance — completion report (2026-12-04)

Branch `feat/m06a-deterministic-relevance` from `main@ce018c5`. Implements the
[approved M06A brief](06a-initial-personalized-ranking.md) on the retained
lawful catalog. Merged as `1b0fe5e`. The default feed ordering is `order=newest`.
Relevance is opt-in (`order=relevance`). It computes order and explanations
at read time with zero provider requests or durable writes. The
scheduler remains stopped; the seven-day operational evaluation is untouched.

## 1. Implementation summary

- **`roleradar/catalog/ranking.py`** (new): the versioned bilingual
  (English/Danish) rule set (`RULES_VERSION = "m06a.5-2026-12-04"`), the five
  independent classification dimensions, the transparent lexicographic
  ordering key, the suitability/uncertainty labels, and the private
  `PreferenceProfile` loader/validator (`load_profile`, version 1).
- **Read path**: `GET /jobs?order=relevance` (and `GET /jobs/{id}?order=relevance`)
  in `roleradar/api/app.py`. Relevance is computed over the qualifying
  candidate set **after all filters, before pagination**, at the request's
  single clock, from the projection over the presented (retention-visible,
  qualifying) occurrences only — so retention-suppressed evidence can never
  contribute. Sort key: `(occupation, seniority, employment, geography,
  technical, -vacancy_id)` — deterministic, stable pagination, tie-break
  identical to the default newest-first order. Each item carries a
  `relevance` explanation: per-dimension value/rank/evidence (contributing
  field, literal matched term, source when provenance exists), `reasons`,
  `unknowns`, `suitability`, `uncertainty`, `sort_key`, rules/profile versions.
  `JobList.order` reports which order was used. Default `order=newest` is
  byte-identical to the previous behavior.
- **Private preference profile**: `[ranking].profile_path` in `config.toml`
  (default `profile.toml` next to the config file; `""` disables). The file is
  git-ignored; `profile.example.toml` documents the format with generic
  placeholder values. A missing file is not an error (neutral built-in
  default: every dimension value equally accepted); an invalid file is a
  config error. The owner's real profile never enters Git, fixtures,
  screenshots or logs.
- **Frontend**: an "Order" select in the filter bar ("Newest first" default /
  "Relevance (opt-in)", URL param `order=relevance`, resets pagination), a
  compact one-line explanation under each title in relevance mode (suitability
  badge + top reasons, full explanation incl. unknowns in the tooltip), and a
  full relevance section in the job detail. No dashboard redesign.
- No provider adapters, no ingestion, no retention, no ATS changes; the
  ranking module is provider-independent and reusable for future transient
  live-result ranking in [M06A.1](06a.1-ranking-refinement-and-live-results.md).

## 2. Ranking design and rationale

- **Dimensions stay independent**: occupation family, seniority evidence,
  employment compatibility, geographic suitability, technical evidence (only
  literal title wording, word-bounded — no tags exist in the catalog), plus an
  overall `suitability` label (`strong`/`plausible`/`uncertain`/`low`) and an
  `uncertainty` level (count of abstaining dimensions). Work mode, workplace
  geography and remote eligibility remain separate facts (same separation as
  `catalog.geo`).
- **No opaque score**: ordering is a lexicographic tuple of per-dimension
  ranks in the documented order above, with `-vacancy_id` as the final
  tie-break. No numerical score is exposed anywhere; nothing is presented as
  a probability of employment or interview success.
- **Structured vs title-derived evidence is separated**: employment type comes
  from the explicit `employment_type` field first, title wording only as a
  labelled fallback; seniority is title-derived (the catalog has no structured
  seniority field — recorded as such, never as years-of-experience claims);
  occupation and technical signals are title-literal with the matched term as
  provenance.
- **Abstention**: missing, conflicting or uninterpretable evidence is
  `unknown` — never a confirmed incompatibility, never fabricated. A senior
  title is a senior signal; a missing senior marker is *not* positive junior
  evidence. Unknown employment type stays browsable. Negative cases (sales,
  recruiting, data entry, open applications, business operations/marketing
  labelled AI, pre-sales/solutions/support engineering) classify
  `not_engineering` and rank last but remain browsable. Qualified
  non-software engineering titles (hardware/network/mechanical/...) abstain
  instead of being claimed by a bare "engineer" word.
- **Geography**: in-area onsite/hybrid, in-area with unknown mode (labelled),
  outside area, unresolved; remote eligible / unresolved / ineligible, using
  the same `matches_area` helper and the same eligibility classifier as the
  views. Known-ineligible remote rows never enter the confirmed-remote list
  (enforced by the view filter, verified in the evaluation).
- **Preference profile** only orders and labels; it never excludes rows and
  never fabricates vacancy evidence.

## 3. Preference configuration format

`profile.toml` (git-ignored), version 1, all sections optional:
`[role_families].preferred`, and per dimension
`[seniority]`/`[employment]`/`[geography]` with
`preferred`/`accepted`/`discouraged` lists over the fixed value sets, plus
`[technical].terms` (literal, word-bounded title terms). Validation rejects
unknown values, duplicates and cross-list overlaps; an absent `accepted`
defaults to every value not named elsewhere. The local area itself stays the
editable `[area].municipalities` list in `config.toml`. See
`profile.example.toml`.

## 4. Paired evaluation (private; aggregates only)

Method: frozen clock `2026-12-04T22:00:00Z`, frozen candidate set (the
qualifying read projection at that clock), frozen profile and rules. Order A =
`order=newest` (newest-ID-first, the current operational recency proxy, which
differs from publication recency). Order B = `order=relevance`. Views
evaluated separately: Copenhagen-area local (`view=local`) and confirmed
Denmark-eligible remote (`view=remote&eligibility=eligible`). The union of
each order's first 20 per view was labelled privately by Mistral using job
metadata and context while rank and classifier output were visible. B ranks
21–40 were inspected separately, with aggregate notes. The historical M04
baseline (1,826 actionable / 41 local / 245 eligible-remote) was remeasured.
The label file mentions full-time and early-career preferences in its
objective and carries a single relevance label per row. The table preserves
those historical labels. It cannot measure occupational relevance and
employment or experience suitability independently.

### Remeasured catalog at the frozen clock

- 1,828 vacancies / 1,829 occurrences retained; **1,775 discoverable**
  (51 stale, 2 provider-closed listing-level states).
- Work mode: remote 617, onsite 38, hybrid 15, unknown 1,158.
- Denmark eligibility: eligible 245, ineligible 152, unknown 1,431.
- Local view: **41** candidates. Remote view: 412. Confirmed-eligible remote:
  **245**. Ineligible remote rows in the remote view: 0.
- Evidence coverage, discovery feed (n=1,775): explicit full-time 722,
  other known type 382, missing 671; title seniority markers: early 35,
  senior 857, unknown 883.
- Local view (n=41): full-time 22, missing 19; early 0, senior 17, unknown 24.
- Confirmed-eligible remote (n=245): full-time 36, other 22, missing 187;
  early 4, senior 133, unknown 108. Explicit junior/graduate title evidence
  remains scarce, as in the M04 baseline; missing evidence is treated as
  unknown, not as incompatibility.
- Role-family evidence (rule labels, v3), discovery feed n=1,775: unknown 1,054,
  software 297, not_engineering 249, adjacent 102, ai_ml 61, data_engineering 12.
  Local n=41: unknown 19, software 12, not_engineering 5, adjacent 2, ai_ml 2,
  data_engineering 1. Confirmed-eligible remote n=245: unknown 137, software 44,
  not_engineering 38, adjacent 16, ai_ml 9, data_engineering 1. The large
  `unknown` share is honest abstention on titles without a supported signal.

### Paired results (exploratory labels and actual denominators)

| View | Order | precision@10 | relevant in top 20 | union reviewed (rel/irrel/unres) |
| --- | --- | --- | --- | --- |
| local (n=41) | A newest | 0.30 (3/10) | 7/20 | 29 (14/11/4) |
| local (n=41) | B relevance | **0.90 (9/10)** | **14/20** | — |
| remote eligible (n=245) | A newest | 0.20 (2/10) | 3/20 | 39 (14/24/1) |
| remote eligible (n=245) | B relevance | **0.70 (7/10)** | **11/20** | — |

- **Geographic eligibility violations in the confirmed-eligible view: 0**
  (asserted over both orders' full qualifying sets, required gate).
- The rule-generated `suitability` badges in the reviewed unions were 9 strong,
  1 plausible, 15 uncertain and 4 low (local), and 20 strong, 2 plausible,
  11 uncertain and 6 low (eligible remote). A strong badge could coexist with
  missing employment or seniority evidence under the M06A rules.
- B's top 20 contained 14 of 14 relevant local union vacancies and 11 of 14
  relevant eligible-remote union vacancies. The three remote union vacancies
  below B rank 20 all had explicit seniority markers and received software,
  AI/ML and adjacent family labels respectively. They are shortlist misses on
  the exploratory relevance labels. They have recognized occupational signals
  and evidence of a seniority mismatch under an early-career preference. The
  union comparison alone cannot isolate which rank dimension caused each miss.
- The B ranks 21–40 boundary notes cite local non-engineering and abstaining
  engineering titles, and predominantly senior/staff/principal roles remotely.
  The boundary overlaps the paired union by eight local and one remote row.
  Aggregate notes leave classifier false-negative rates and feed-wide recall
  unmeasured.
- Rules version note (brief safeguard, "freeze rules … or label exploratory
  tuning separately and use a later untouched set for promotion"): v1
  (`m06a.1`) was evaluated and reviewed first and showed two title weaknesses
  on live data (a bare "engineer" word claiming hardware/network titles; the
  discipline wording "software engineering" not matching). Both were fixed as
  **labelled exploratory tuning** in v2 (`m06a.2`); the same frozen clock,
  candidate set and profile were then re-run end to end and the table above
  reported v2 (v1 local B precision@10 was 0.60, reported separately). After
  the PR's automated Codex review, three further correctness fixes landed as
  v3 (`m06a.3`): (i) an onsite/hybrid vacancy with NO location/geography
  evidence now classifies geography as unresolved instead of "outside area";
  (ii) provider-verbatim underscore employment values (`full_time`,
  `part_time` from Remotive/Arbeitnow) are normalized and classified;
  (iii) equally accepted profile values now share one rank, so the neutral
  profile leaves dimensions fully inert instead of imposing enum order. The
  same frozen clock, candidate set, profile and review labels were re-run
  under v3: all reported metrics are unchanged. A second automated review pass
  then fixed two more correctness issues as v4 (`m06a.4`): suitability
  acceptance now uses profile tier membership (an explicitly discouraged
  value can never satisfy the strong-tier checks regardless of shared ranks),
  and technical terms match at token edges via lookarounds so
  punctuation-bearing terms (`c++`, `c#`, `.net`) classify while
  java-vs-javascript protection is preserved. Re-run under v4 on the same
  frozen setup: all reported metrics are unchanged. A third review pass fixed
  one more title-signal issue as v5 (`m06a.5`): "smart contract" is masked
  before title-derived employment matching, so `Smart Contract Developer` is
  not read as contract employment (neither a false other_known nor a false
  conflict with an explicit full-time value). Re-run under v5 on the same
  frozen setup: all reported metrics are unchanged (table above is v5). No
  promotion decision is taken from this tuned comparison: the default feed
  ordering remains `newest` and switching it is explicitly deferred to the
  owner (see next steps). Use a later untouched slice for promotion.
- Reversed/date-sensitive conclusions: none observed. The ordering never
  reads publication dates; the tie-break is the vacancy id, and the newest-ID
  proxy differs from publication recency by construction (documented as the
  operational recency proxy in the brief). Availability freshness is
  evaluated at the single frozen clock only.

### Runtime

`GET /jobs?limit=100` over the full discoverable feed (1,775 rows),
in-process TestClient at the frozen clock, 5 reps each: `order=newest`
median 0.081 s; `order=relevance` median 0.150 s (+~70 ms, ~1.8x) — the
read-time classification of the whole qualifying set. No material performance
impact for a local single-user read path; pagination unchanged.

### Exact evaluation commands

The paired evaluation ran read-only against the live local database through
the real app factory, with the frozen clock, candidate set, profile and rules:

```sh
# from the repository root, with config.toml + the private profile.toml present
uv run python <session-scratchpad>/m06a/eval_m06a.py     # remeasure + paired A/B + timing
uv run python <session-scratchpad>/m06a/metrics_m06a.py  # aggregate metrics from private labels
```

The scripts, row sets and label file are in the private session scratchpad.
The session record shows Mistral wrote the labels. Independent owner review
is unverified. The metrics script sums those labels, and its saved aggregates
can be reproduced from the exports. A read-only replay on merged `1b0fe5e`
using the local catalog and private profile at `2026-12-04T22:00:00Z` also
reproduced both candidate sets, both orders' top-20 lists, B ranks 21–40 and
the tabulated hit counts. Every row in both eligible-remote orders passed the
work-mode and eligible-field check. The scratchpad records candidate IDs,
rules and profile source. Exact future replay from the database requires the
same catalog state and profile contents. Review rows and the profile stay
private.

## 5. Verification (exact commands, all run on this branch)

- `uv run ruff format --check` — 147 files already formatted, clean.
- `uv run ruff check` — all checks passed.
- `uv run mypy` — no issues in 47 source files (strict).
- `uv run pytest` — **692 passed** (591 pre-existing + 101 new M06A cases) against
  the disposable migrated PostgreSQL (`roleradar_test`).
- Frontend: `npm run typecheck` clean; `npm test` **43 passed**; `npm run build`
  production build succeeds.
- CLI form used throughout: `uv run python -m roleradar ...`.
- New regression coverage (`tests/test_m06a_ranking.py`): EN/DA occupation
  classification incl. all brief example pairs and negative cases; adjacent
  roles; seniority markers vs unknown vs conflicts; explicit full-time /
  incompatible / unknown / conflicting / title-derived employment; local
  unknown-mode, outside, unresolved and remote eligible/ineligible/unresolved
  geography; retention-suppressed occurrences (expired `remove_expired`
  source) never contributing; stable relevance ordering across pages with no
  duplicates/missing at one clock; default order and all existing filters
  unchanged; reproducible explanations; `order` validation (422); profile
  loading/validation incl. the committed example file; and a no-writes /
  no-provider-requests assertion (row counts identical before/after relevance
  reads).

## 6. Limitations and observed failure cases

- Title-only evidence: no descriptions, tags or structured occupation/seniority
  fields exist in the retained catalog, so occupation/seniority are
  title-derived and abstain when the title is ambiguous. Explicit
  junior/graduate markers are rare (35/1,775), so seniority mostly stays
  unknown — by design, not evidence of junior suitability.
- A bare unqualified "engineer/developer/udvikler" title still classifies as
  software (reasonable default in this catalog, documented in the module).
- "Finance Systems Engineer", "Security & Compliance Engineer", support and
  solutions-engineer titles abstain or rank low; some are genuinely
  borderline — reviewable via the explanations.
- Workplace vs office geography: an out-of-area workplace can appear in the
  local view when the raw geography text mentions an area municipality
  (pre-existing area-match semantics, shared with the view filter); the
  relevance explanation shows the matched evidence.
- The paired evaluation is a small local sample (41 local, 245 eligible-remote
  candidates with 29 and 39 union rows reviewed). The exploratory labels and
  reuse of the comparison set during tuning limit what the gains establish.
- Relevance ordering is not integrated with Lever / Careers Denmark live
  results (explicitly out of scope for M06A).

## 7. Recommended next steps (supported by the evaluation)

1. Keep `order=newest` as the default feed for now; the opt-in relevance view
   already shows a large shortlist improvement (precision@10 0.30→0.90 local,
   0.20→0.70 confirmed-remote; 0 eligibility violations). Re-evaluate after
   more catalog freshness and possibly switch the default.
2. Fold relevance ranking into the M04E/M04F live-result views (same module,
   in-memory projection) as the next milestone — the module is already
   provider-independent.
3. If title-only ambiguity repeatedly changes the shortlist, propose the
   small authorized text/evidence pilot from M04D *before* any description
   retention — not started here.
4. Bring forward the separate reversible save/dismiss slice only if repeated
   browsing shows the same entries reappearing (per M04D handoff).
