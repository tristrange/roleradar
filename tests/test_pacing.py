"""MinIntervalGate: source-level request pacing that stays inside the run budget.

The runner installs a remaining-budget hook; the pacing wait is capped by it
and no request is sent once the budget is exhausted (Codex PR #3 finding).
"""

from __future__ import annotations

import pytest

from roleradar.domain import RunBudgetExceededError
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
