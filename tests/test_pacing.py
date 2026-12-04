"""MinIntervalGate: source-level request pacing that stays inside the run budget.

The runner installs a remaining-budget hook; the pacing wait is capped by it
and no request is sent once the budget is exhausted (Codex PR #3 finding).
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from roleradar.config import HttpBudgets
from roleradar.domain import RunBudgetExceededError
from roleradar.ingestion.service import IngestionService
from roleradar.providers.base import MinIntervalGate
from tests.conftest import FakeClock


def test_pacing_waits_the_min_interval() -> None:
    clock = FakeClock()
    gate = MinIntervalGate(60.0, sleep=clock.sleep, monotonic=clock.monotonic)
    gate.respect()
    clock.advance(10.0)
    gate.respect()
    assert clock.slept == [50.0]


def test_pacing_without_budget_hook_is_uncapped() -> None:
    clock = FakeClock()
    gate = MinIntervalGate(60.0, sleep=clock.sleep, monotonic=clock.monotonic)
    gate.respect()
    clock.advance(1.0)
    gate.respect()
    assert clock.slept == [59.0]


def test_pacing_is_capped_by_remaining_budget_and_raises_when_exhausted() -> None:
    clock = FakeClock()  # starts at t=1000
    gate = MinIntervalGate(60.0, sleep=clock.sleep, monotonic=clock.monotonic)
    # 20s run budget measured from the clock start.
    gate.set_remaining_budget(lambda: max(0.0, 20.0 - (clock.now - 1000.0)))
    gate.respect()  # first request: no wait
    clock.advance(1.0)  # t=1001, remaining 19
    with pytest.raises(RunBudgetExceededError):
        gate.respect()
    # Slept only up to the remaining budget (19s), not the full 59s wait.
    assert clock.slept == [19.0]
    assert clock.now == 1020.0


def test_pacing_within_budget_sends_request_normally() -> None:
    clock = FakeClock()
    gate = MinIntervalGate(5.0, sleep=clock.sleep, monotonic=clock.monotonic)
    gate.set_remaining_budget(lambda: max(0.0, 90.0 - (clock.now - 1000.0)))
    gate.respect()
    clock.advance(1.0)
    gate.respect()  # waits 4s, budget still has ~85s left: no error
    assert clock.slept == [4.0]


def test_last_attempt_recorded_tracks_the_ledger_record_boundary() -> None:
    """M04E closeout (PR #14 review): the gate exposes whether the most
    recent respect() actually RECORDED the outgoing request — the dispatch
    boundary (record happens just before sending) — so callers never infer
    dispatch from an exception type. A RunBudgetExceededError raised during
    pacing is raised BEFORE recording and must read False."""
    clock = FakeClock()
    recorded = 0
    gate = MinIntervalGate(60.0, sleep=clock.sleep, monotonic=clock.monotonic)

    def record() -> None:
        nonlocal recorded
        recorded += 1

    gate.set_pacing_hooks(
        persisted_last=lambda: None,
        window_wait=lambda: 0.0,
        record=record,
        now=lambda: datetime(2026, 12, 4, tzinfo=UTC),
    )
    assert gate.last_attempt_recorded() is False
    gate.respect()  # sends: records first
    assert recorded == 1
    assert gate.last_attempt_recorded() is True
    # budget exhausted during pacing: raises BEFORE recording -> refusal
    gate.set_remaining_budget(lambda: 0.0)
    clock.advance(1.0)
    with pytest.raises(RunBudgetExceededError):
        gate.respect()
    assert recorded == 1  # nothing new was recorded
    assert gate.last_attempt_recorded() is False


def test_request_timeout_accounts_for_elapsed_pacing_wait(
    engine, http_budgets, session_factory
) -> None:
    """Regression (M02B finding 2): the per-request timeout must shrink by the
    time already spent waiting in the pacing gate, not just by the run budget
    measured before the wait."""
    from roleradar.providers.freehire import FreehireProvider
    from tests.conftest import load_fixture, make_source_config

    pages = {
        "0": load_fixture("freehire", "page0.json"),
        "3": load_fixture("freehire", "page1.json"),
    }
    seen_timeouts: list[float | None] = []
    holder: dict[str, httpx.Client] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_timeouts.append(holder["client"].timeout.read)
        position = request.url.params.get("offset") or "0"
        return httpx.Response(200, text=pages[position])

    def client_factory(**kwargs):
        client = httpx.Client(transport=httpx.MockTransport(handler), **kwargs)
        holder["client"] = client
        return client

    clock = FakeClock()
    # 5s source-level pacing, 30s read timeout, 20s run budget.
    budgets = HttpBudgets(
        connect_timeout_seconds=5.0,
        read_timeout_seconds=30.0,
        attempts_per_page=1,
        run_budget_seconds=20.0,
    )
    config = make_source_config("freehire")
    object.__setattr__(config, "min_request_interval_seconds", 5.0)
    provider = FreehireProvider(config, sleep=clock.sleep, monotonic=clock.monotonic)
    service = IngestionService(
        engine, budgets, sleep=clock.sleep, monotonic=clock.monotonic, client_factory=client_factory
    )
    result = service.run(provider, config, max_pages=2, page_size=3)
    assert result.pages_committed == 2
    # First request: no pacing wait yet, timeout = min(30, budget 20) = 20.
    assert seen_timeouts[0] == 20.0
    # Second request: the gate waited 5s, so only 15s of budget remain and the
    # timeout must have been shrunk to 15 (not left at 20).
    assert seen_timeouts[1] == 15.0
