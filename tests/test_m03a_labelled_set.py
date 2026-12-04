"""M03A labelled identity review set (release evidence): >= 30 labelled pairs
across mirrors, near-miss requisitions, conflicting IDs/URLs, reposts, absent
evidence, transitive groups, provider-host and generic URLs, ATS corroboration
and the Himalayas exclusion. Labels are independent of predictions (posting
IDs / official URLs). Synthetic fixtures only; scored with TP/FP/FN/TN,
precision, recall and unresolved counts. Indeterminate labels stay out of both
denominators; an abstained known positive counts as a false negative.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.catalog.planner import MatchingConfig
from roleradar.catalog.service import apply_page
from roleradar.domain import ObservationPage, SourceObservation, WorkMode
from roleradar.models import SourceOccurrence
from tests.conftest import (
    GREENHOUSE_ACME_BOARD,
    LEVER_ACME_BOARD,
    registry_boards,
    registry_mc,
)

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
HOSTS = frozenset({"freehire.me", "jobicy.com", "himalayas.app", "jobs.ashbyhq.com"})
MC = registry_mc(
    hosts=HOSTS,
    boards=registry_boards(GREENHOUSE_ACME_BOARD, LEVER_ACME_BOARD),
)
MC_NO_HIM = registry_mc(
    hosts=HOSTS,
    boards=registry_boards(GREENHOUSE_ACME_BOARD, LEVER_ACME_BOARD),
    matchable=frozenset({"ashby-teton", "ashby-pandektes", "freehire", "jobicy", "careersdenmark"}),
)

U1 = "11111111-1111-4111-8111-111111111111"
U2 = "22222222-2222-4222-8222-222222222222"
U3 = "33333333-3333-4333-8333-333333333333"


def obs(external_id: str, title: str, **kwargs) -> SourceObservation:
    return SourceObservation(external_id=external_id, title=title, **kwargs)


@dataclass
class Case:
    name: str
    occs: list[tuple[str, SourceObservation]]  # (source_key, observation)
    labels: dict[
        tuple[str, str], str
    ]  # pair of external refs "src:ext" -> same|different|indeterminate
    mc: MatchingConfig = MC
    # expected partition (None = derive from labels: sames grouped, differents split)
    expected: list[frozenset[str]] | None = None
    shuffle_seed: int = 0
    extra: dict = field(default_factory=dict)


def ref(source: str, ext: str) -> str:
    return f"{source}:{ext}"


CASES: list[Case] = [
    Case(
        "mirror-upstream-board",
        [
            (
                "ashby-teton",
                obs(U1, "ML Engineer", listing_url=f"https://jobs.ashbyhq.com/teton/{U1}"),
            ),
            (
                "freehire",
                obs(
                    "fh-1",
                    "ML Engineer (fh)",
                    upstream_source="ashby",
                    upstream_external_id=f"teton:{U1}",
                ),
            ),
        ],
        {(ref("ashby-teton", U1), ref("freehire", "fh-1")): "same"},
    ),
    Case(
        "mirror-ats-url-corroboration",
        [
            (
                "ashby-teton",
                obs(U1, "ML Engineer", listing_url=f"https://jobs.ashbyhq.com/teton/{U1}"),
            ),
            (
                "jobicy",
                obs(
                    "j-1",
                    "ML Engineer (j)",
                    listing_url=f"https://jobs.ashbyhq.com/teton/{U1}",
                    work_mode=WorkMode.REMOTE,
                ),
            ),
        ],
        {(ref("ashby-teton", U1), ref("jobicy", "j-1")): "same"},
    ),
    Case(
        "canonical-greenhouse-url",
        [
            (
                "jobicy",
                obs(
                    "j-1",
                    "Backend",
                    listing_url="https://boards.greenhouse.io/acme/jobs/42",
                    work_mode=WorkMode.REMOTE,
                ),
            ),
            (
                "freehire",
                obs("fh-1", "Backend", listing_url="https://boards.greenhouse.io/acme/jobs/42"),
            ),
        ],
        {(ref("jobicy", "j-1"), ref("freehire", "fh-1")): "same"},
    ),
    Case(
        "near-miss-requisition-ids",
        [
            (
                "jobicy",
                obs(
                    "j-1",
                    "Backend",
                    listing_url="https://boards.greenhouse.io/acme/jobs/42",
                    work_mode=WorkMode.REMOTE,
                ),
            ),
            (
                "freehire",
                obs("fh-1", "Backend", listing_url="https://boards.greenhouse.io/acme/jobs/43"),
            ),
        ],
        {(ref("jobicy", "j-1"), ref("freehire", "fh-1")): "different"},
    ),
    Case(
        "same-title-distinct-ashby",
        [
            (
                "ashby-teton",
                obs(U1, "Backend Engineer", listing_url=f"https://jobs.ashbyhq.com/teton/{U1}"),
            ),
            (
                "ashby-teton",
                obs(U2, "Backend Engineer", listing_url=f"https://jobs.ashbyhq.com/teton/{U2}"),
            ),
        ],
        {(ref("ashby-teton", U1), ref("ashby-teton", U2)): "different"},
    ),
    Case(
        "repost-new-posting-id",
        [
            ("ashby-teton", obs(U1, "Role", listing_url=f"https://jobs.ashbyhq.com/teton/{U1}")),
            (
                "freehire",
                obs(
                    "fh-1",
                    "Role (repost)",
                    upstream_source="ashby",
                    upstream_external_id=f"teton:{U2}",
                ),
            ),
        ],
        {
            (ref("ashby-teton", U1), ref("freehire", "fh-1")): "different",
            (ref("ashby-teton", U1), ref("ashby-teton", U1)): "same",
        },
    ),
    Case(
        "conflicting-id-vs-url",
        [
            ("ashby-teton", obs(U1, "R", listing_url=f"https://jobs.ashbyhq.com/teton/{U1}")),
            (
                "freehire",
                obs(
                    "fh-1",
                    "R",
                    upstream_source="ashby",
                    upstream_external_id=f"teton:{U1}",
                    listing_url=f"https://jobs.ashbyhq.com/teton/{U2}",
                ),
            ),
            ("ashby-teton", obs(U2, "R2", listing_url=f"https://jobs.ashbyhq.com/teton/{U2}")),
        ],
        {
            (ref("ashby-teton", U1), ref("freehire", "fh-1")): "indeterminate",
            (ref("ashby-teton", U2), ref("freehire", "fh-1")): "indeterminate",
            (ref("ashby-teton", U1), ref("ashby-teton", U2)): "different",
        },
    ),
    Case(
        "generic-careers-url",
        [
            (
                "jobicy",
                obs(
                    "j-1",
                    "Engineer",
                    listing_url="https://acme.example.com/careers",
                    work_mode=WorkMode.REMOTE,
                ),
            ),
            ("freehire", obs("fh-1", "Engineer", listing_url="https://acme.example.com/careers")),
        ],
        {(ref("jobicy", "j-1"), ref("freehire", "fh-1")): "different"},
    ),
    Case(
        "shared-apply-landing",
        [
            (
                "jobicy",
                obs(
                    "j-1",
                    "Engineer A",
                    listing_url="https://acme.example.com/apply",
                    work_mode=WorkMode.REMOTE,
                ),
            ),
            ("freehire", obs("fh-1", "Engineer B", listing_url="https://acme.example.com/apply")),
        ],
        {(ref("jobicy", "j-1"), ref("freehire", "fh-1")): "different"},
    ),
    Case(
        "provider-host-url",
        [
            (
                "jobicy",
                obs(
                    "j-1",
                    "Role",
                    listing_url="https://jobicy.com/jobs/9001",
                    work_mode=WorkMode.REMOTE,
                ),
            ),
            ("freehire", obs("fh-1", "Role", listing_url="https://jobicy.com/jobs/9001")),
        ],
        {(ref("jobicy", "j-1"), ref("freehire", "fh-1")): "different"},
    ),
    Case(
        "absent-evidence",
        [
            ("jobicy", obs("j-1", "Anything", work_mode=WorkMode.REMOTE)),
            ("freehire", obs("fh-1", "Anything")),
        ],
        {(ref("jobicy", "j-1"), ref("freehire", "fh-1")): "different"},
    ),
    Case(
        "transitive-group",
        [
            ("ashby-teton", obs(U1, "R", listing_url=f"https://jobs.ashbyhq.com/teton/{U1}")),
            (
                "freehire",
                obs(
                    "fh-1",
                    "R",
                    upstream_source="ashby",
                    upstream_external_id=f"teton:{U1}",
                    listing_url="https://boards.greenhouse.io/acme/jobs/100",
                ),
            ),
            (
                "jobicy",
                obs(
                    "j-1",
                    "R",
                    listing_url="https://boards.greenhouse.io/acme/jobs/100",
                    work_mode=WorkMode.REMOTE,
                ),
            ),
        ],
        # M04A (ADR 0006): fh-1 asserts TWO different strong ATS posting keys
        # (ashby claim teton:U1 + typed greenhouse URL acme:100) — a
        # contradiction between validated claims, so it is quarantined and no
        # pair links.
        {
            (ref("ashby-teton", U1), ref("freehire", "fh-1")): "different",
            (ref("freehire", "fh-1"), ref("jobicy", "j-1")): "different",
            (ref("ashby-teton", U1), ref("jobicy", "j-1")): "different",
        },
    ),
    Case(
        "cross-board-namespace",
        [
            ("ashby-teton", obs(U1, "R", listing_url=f"https://jobs.ashbyhq.com/teton/{U1}")),
            (
                "ashby-pandektes",
                obs(U1, "R", listing_url=f"https://jobs.ashbyhq.com/pandektes/{U1}"),
            ),
        ],
        {(ref("ashby-teton", U1), ref("ashby-pandektes", U1)): "different"},
    ),
    Case(
        "himalayas-excluded",
        [
            (
                "jobicy",
                obs(
                    "j-1",
                    "R",
                    listing_url="https://boards.greenhouse.io/acme/jobs/500",
                    work_mode=WorkMode.REMOTE,
                ),
            ),
            (
                "himalayas",
                obs(
                    "https://himalayas.app/job/x-1",
                    "R",
                    listing_url="https://boards.greenhouse.io/acme/jobs/500",
                ),
            ),
        ],
        {(ref("jobicy", "j-1"), ref("himalayas", "https://himalayas.app/job/x-1")): "different"},
        mc=MC_NO_HIM,
    ),
    Case(
        "lever-url-allowlist",
        [
            (
                "jobicy",
                obs(
                    "j-1",
                    "R",
                    listing_url="https://jobs.lever.co/acme/" + U3,
                    work_mode=WorkMode.REMOTE,
                ),
            ),
            ("freehire", obs("fh-1", "R", listing_url="https://jobs.lever.co/acme/" + U3)),
        ],
        {(ref("jobicy", "j-1"), ref("freehire", "fh-1")): "same"},
    ),
    Case(
        "different-ats-vendors-same-shape",
        [
            (
                "jobicy",
                obs(
                    "j-1",
                    "R",
                    listing_url=f"https://jobs.ashbyhq.com/teton/{U1}",
                    work_mode=WorkMode.REMOTE,
                ),
            ),
            ("freehire", obs("fh-1", "R", listing_url=f"https://jobs.lever.co/acme/{U1}")),
        ],
        {(ref("jobicy", "j-1"), ref("freehire", "fh-1")): "different"},
    ),
    Case(
        "url-vs-board-claim-agree",
        [
            ("ashby-teton", obs(U1, "R", listing_url=f"https://jobs.ashbyhq.com/teton/{U1}")),
            (
                "freehire",
                obs(
                    "fh-1",
                    "R",
                    upstream_source="ashby",
                    upstream_external_id=f"teton:{U1}",
                    listing_url=f"https://jobs.ashbyhq.com/teton/{U1}",
                ),
            ),
        ],
        {(ref("ashby-teton", U1), ref("freehire", "fh-1")): "same"},
    ),
    Case(
        "two-boards-same-uuid-different-tenant",
        [
            (
                "freehire",
                obs("fh-1", "R", upstream_source="ashby", upstream_external_id=f"teton:{U1}"),
            ),
            (
                "freehire",
                obs("fh-2", "R", upstream_source="ashby", upstream_external_id=f"pandektes:{U1}"),
            ),
        ],
        {(ref("freehire", "fh-1"), ref("freehire", "fh-2")): "different"},
    ),
    Case(
        "greenhouse-vs-ashby-distinct",
        [
            (
                "jobicy",
                obs(
                    "j-1",
                    "R",
                    listing_url="https://boards.greenhouse.io/acme/jobs/42",
                    work_mode=WorkMode.REMOTE,
                ),
            ),
            ("ashby-teton", obs(U1, "R", listing_url=f"https://jobs.ashbyhq.com/teton/{U1}")),
        ],
        {(ref("jobicy", "j-1"), ref("ashby-teton", U1)): "different"},
    ),
    Case(
        "bridge-two-groups",
        [
            (
                "jobicy",
                obs(
                    "j-1",
                    "R",
                    listing_url="https://boards.greenhouse.io/acme/jobs/601",
                    work_mode=WorkMode.REMOTE,
                ),
            ),
            (
                "freehire",
                obs("fh-1", "R", listing_url="https://boards.greenhouse.io/acme/jobs/601"),
            ),
            (
                "freehire",
                obs("fh-2", "R", listing_url="https://boards.greenhouse.io/acme/jobs/602"),
            ),
            (
                "jobicy",
                obs(
                    "j-2",
                    "R",
                    listing_url="https://boards.greenhouse.io/acme/jobs/602",
                    work_mode=WorkMode.REMOTE,
                ),
            ),
        ],
        {
            (ref("jobicy", "j-1"), ref("freehire", "fh-1")): "same",
            (ref("freehire", "fh-2"), ref("jobicy", "j-2")): "same",
            (ref("jobicy", "j-1"), ref("freehire", "fh-2")): "different",
            (ref("freehire", "fh-1"), ref("jobicy", "j-2")): "different",
        },
    ),
    Case(
        "same-source-two-rows-no-identity",
        [
            ("jobicy", obs("j-1", "Anything", work_mode=WorkMode.REMOTE)),
            ("jobicy", obs("j-2", "Anything else", work_mode=WorkMode.REMOTE)),
        ],
        {(ref("jobicy", "j-1"), ref("jobicy", "j-2")): "different"},
    ),
    Case(
        "himalayas-same-source-dedup-not-cross-source",
        [
            ("himalayas", obs("https://himalayas.app/job/y-1", "R")),
            (
                "jobicy",
                obs(
                    "j-1",
                    "R",
                    listing_url="https://himalayas.app/job/y-1",
                    work_mode=WorkMode.REMOTE,
                ),
            ),
        ],
        {(ref("himalayas", "https://himalayas.app/job/y-1"), ref("jobicy", "j-1")): "different"},
        mc=MC_NO_HIM,
    ),
    Case(
        "mirror-chain-three",
        [
            ("ashby-teton", obs(U1, "R", listing_url=f"https://jobs.ashbyhq.com/teton/{U1}")),
            (
                "freehire",
                obs("fh-1", "R", upstream_source="ashby", upstream_external_id=f"teton:{U1}"),
            ),
            (
                "careersdenmark",
                obs("c-1", "R", upstream_source="ashby", upstream_external_id=f"teton:{U1}"),
            ),
        ],
        {
            (ref("ashby-teton", U1), ref("freehire", "fh-1")): "same",
            (ref("freehire", "fh-1"), ref("careersdenmark", "c-1")): "same",
            (ref("ashby-teton", U1), ref("careersdenmark", "c-1")): "same",
        },
        # M04A: upstream claims need an explicit PER-AGGREGATOR decoder; this
        # case registers one for careersdenmark as well as freehire.
        mc=registry_mc(
            hosts=HOSTS,
            boards=registry_boards(GREENHOUSE_ACME_BOARD, LEVER_ACME_BOARD),
            decoders=("freehire:ashby", "careersdenmark:ashby"),
        ),
    ),
]


def _predicted_groups(session_factory) -> dict[str, int]:
    with session_factory() as session:
        out: dict[str, int] = {}
        for o in session.execute(select(SourceOccurrence)).scalars():
            out[ref(o.source_key, o.external_id)] = o.vacancy_id
        return out


def test_labelled_identity_set_scores_clean(engine: Engine, session_factory: sessionmaker) -> None:
    from sqlalchemy import text

    tp = fp = fn = tn = 0
    unresolved: list[str] = []
    total_pairs = 0
    for case in CASES:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "TRUNCATE ingestion_runs, provider_requests, occurrence_removals, "
                    "match_edges, match_rejections, vacancy_aliases, "
                    "source_occurrences, vacancies RESTART IDENTITY CASCADE"
                )
            )
        # Determinism: apply in a rotated order per case.
        occs = (
            case.occs[case.shuffle_seed % len(case.occs) :]
            + case.occs[: case.shuffle_seed % len(case.occs)]
        )
        for source_key, observation in occs:
            with session_factory() as session:
                apply_page(
                    session,
                    source_key,
                    ObservationPage(observations=[observation]),
                    NOW,
                    matching=case.mc,
                )
                session.commit()
        groups = _predicted_groups(session_factory)
        for (a, b), label in case.labels.items():
            total_pairs += 1
            if label == "indeterminate":
                continue
            same_predicted = groups[a] == groups[b]
            if label == "same":
                if same_predicted:
                    tp += 1
                else:
                    fn += 1
                    unresolved.append(f"{case.name}: {a} !grouped {b}")
            else:
                if same_predicted:
                    fp += 1
                    unresolved.append(f"{case.name}: FALSE MERGE {a} ~ {b}")
                else:
                    tn += 1
    precision = tp / (tp + fp) if (tp + fp) else None
    recall = tp / (tp + fn) if (tp + fn) else None
    print(
        f"\nlabelled set: pairs={total_pairs} TP={tp} FP={fp} FN={fn} TN={tn} "
        f"precision={precision} recall={recall} unresolved={unresolved}"
    )
    assert total_pairs >= 30
    assert fp == 0, f"false merges: {unresolved}"
    assert fn == 0, f"abstained/missed known positives: {unresolved}"
    assert precision == 1.0 and recall == 1.0
