"""Conviction sizing policy + its enforcement inside the risk kernel."""

from __future__ import annotations

import pytest

from conftest import ctx
from src.risk.kernel import RiskKernel, Verdict
from src.risk.limits import RiskLimits
from src.risk.sizing import HARD_MAX_POSITION_PCT, lerp, size_pct

SYM = "AAPL-PERP"


def test_lerp():
    assert lerp(0.2, 0.6, 0) == 0.2 and lerp(0.2, 0.6, 1) == 0.6 and lerp(0.2, 0.6, 0.5) == pytest.approx(0.4)


@pytest.mark.parametrize("conviction,expected", [
    (0.0, 0.0), (0.2, 0.0), (0.3499, 0.0),          # below threshold -> 0
    (0.35, 0.34), (0.5, 0.40), (0.75, 0.50), (1.0, 0.60),  # lerp(0.20, 0.60, c)
    (1.7, 0.60), (None, 0.0), (float("nan"), 0.0),  # clamped / invalid
])
def test_size_pct_policy(conviction, expected):
    assert size_pct(conviction) == pytest.approx(expected)


def test_hard_cap_is_below_100_percent_and_enforced():
    assert HARD_MAX_POSITION_PCT == 0.60
    for c in [i / 100 for i in range(0, 201)]:
        assert size_pct(c) <= 0.60
        assert size_pct(c, ceiling=5.0) <= HARD_MAX_POSITION_PCT  # even a bad ceiling arg is capped
    for bad in (0.61, 1.0, 1.5):
        with pytest.raises(ValueError):
            RiskLimits(max_position_pct=bad)
        with pytest.raises(ValueError):
            RiskLimits(size_ceiling_pct=bad)


def test_limits_size_pct_respects_lower_max_position():
    assert RiskLimits(max_position_pct=0.25).size_pct(1.0) == pytest.approx(0.25)


def _approved_pct(equity: float, conviction: float, current_pct: float = 0.0) -> float:
    k = RiskKernel(RiskLimits(max_leverage=2.0))
    mark = 100.0
    cur = current_pct * equity / mark
    want = 0.9 * equity / mark  # ask for far more than allowed; the kernel sizes
    r = k.evaluate(SYM, want, ctx(equity=equity, positions={SYM: cur} if cur else {}), conviction=conviction)
    return (cur + r.approved_qty) * mark / equity


@pytest.mark.parametrize("conviction", [0.2, 0.35, 0.42, 0.5, 0.66, 0.8, 0.95, 1.0])
def test_equity_10k_and_50k_behave_identically_in_percent(conviction):
    a = _approved_pct(10_000, conviction)
    b = _approved_pct(50_000, conviction)
    assert a == pytest.approx(b, abs=1e-6)
    assert a == pytest.approx(size_pct(conviction), abs=1e-5)


def test_scale_invariance_with_existing_position():
    assert _approved_pct(10_000, 0.8, current_pct=0.3) == pytest.approx(_approved_pct(50_000, 0.8, current_pct=0.3))


def test_never_full_equity_on_one_name():
    for conviction in (0.35, 0.6, 1.0):
        assert _approved_pct(10_000, conviction) <= 0.60 + 1e-9
    # already at the cap: further adds are vetoed
    k = RiskKernel(RiskLimits())
    r = k.evaluate(SYM, 10, ctx(equity=10_000, positions={SYM: 60}), conviction=1.0)  # 60 * 100 = 6000 = 60%
    assert r.verdict is Verdict.VETO


def test_opening_requires_conviction_closing_does_not():
    k = RiskKernel(RiskLimits())
    assert "missing_conviction" in k.evaluate(SYM, 10, ctx()).reasons
    low = k.evaluate(SYM, 10, ctx(), conviction=0.2)
    assert low.verdict is Verdict.VETO and any("conviction_below_threshold" in x for x in low.reasons)
    close = k.evaluate(SYM, -40, ctx(positions={SYM: 40}))  # no conviction needed to reduce
    assert close.verdict is Verdict.APPROVE


def test_lower_conviction_shrinks_existing_target_but_never_forces_more():
    k = RiskKernel(RiskLimits())
    # holding 50% of equity, conviction now 0.4 -> target 36%; an add is vetoed
    r = k.evaluate(SYM, 10, ctx(equity=10_000, positions={SYM: 50}), conviction=0.4)
    assert r.verdict is Verdict.VETO


def test_sizing_cap_combines_with_leverage():
    k = RiskKernel(RiskLimits(max_leverage=1.0))
    c = ctx(equity=10_000, positions={"NVDA-PERP": 80}, marks={"NVDA-PERP": 100})  # 80% gross already
    r = k.evaluate(SYM, 100, c, conviction=1.0)  # size allows 60%, leverage leaves 20%
    assert r.verdict is Verdict.RESIZE and r.approved_qty == pytest.approx(20)
    assert any("max_leverage" in x for x in r.reasons)
