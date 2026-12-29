from __future__ import annotations

import random
from datetime import timedelta

import pytest

from conftest import NOW, ctx, snap
from src.risk.kernel import RiskKernel, Verdict
from src.risk.limits import HARD_MAX_HOLD_DAYS, RiskLimits

SYM = "AAPL-PERP"


def ev(k: RiskKernel, *args, **kw):
    """evaluate() with full conviction by default, so these tests isolate the other rules."""
    kw.setdefault("conviction", 1.0)
    return k.evaluate(*args, **kw)


def kernel(**overrides) -> RiskKernel:
    base = dict(max_position_pct=0.10, max_leverage=2.0, max_hold_days=5, daily_loss_stop_pct=0.03,
                extreme_funding_apr=1.0, min_notional=50.0, max_data_age_sec=180, max_mark_oracle_dev_bps=300,
                reentry_cooldown_hours=24)
    base.update(overrides)
    return RiskKernel(RiskLimits(**base))


# --- limits validation ------------------------------------------------------

def test_max_hold_cannot_exceed_hard_cap():
    assert HARD_MAX_HOLD_DAYS == 7
    RiskLimits(max_hold_days=7)
    with pytest.raises(ValueError):
        RiskLimits(max_hold_days=7.01)
    with pytest.raises(ValueError):
        RiskLimits(max_hold_days=0)


@pytest.mark.parametrize("field,value", [("max_position_pct", 0), ("max_position_pct", 0.61),
                                         ("max_position_pct", 1.0), ("size_ceiling_pct", 0.7),
                                         ("max_leverage", 0), ("daily_loss_stop_pct", 0),
                                         ("min_notional", -1), ("extreme_funding_apr", 0)])
def test_invalid_limits_rejected(field, value):
    with pytest.raises(ValueError):
        RiskLimits(**{field: value})


# --- basic verdicts ---------------------------------------------------------

def test_approve_within_limits():
    r = ev(kernel(), SYM, 50, ctx())  # 5k notional on 100k equity
    assert r.verdict is Verdict.APPROVE and r.approved_qty == 50


def test_rounding_to_step_is_still_approve():
    r = ev(kernel(), SYM, 50.00049, ctx())
    assert r.verdict is Verdict.APPROVE
    assert r.approved_qty == pytest.approx(50.0)


def test_zero_qty_veto():
    r = ev(kernel(), SYM, 0, ctx())
    assert r.verdict is Verdict.VETO and r.reasons == ("zero_qty",)


def test_unknown_instrument_and_missing_data_veto():
    assert ev(kernel(), "ZZZ-PERP", 1, ctx()).reasons == ("unknown_instrument",)
    c = ctx()
    object.__setattr__(c, "market", {})
    assert ev(kernel(), SYM, 1, c).reasons == ("no_market_data",)


# --- max position % equity --------------------------------------------------

def test_resize_to_max_position_pct():
    r = ev(kernel(), SYM, 200, ctx())  # wants 20k, cap 10k
    assert r.verdict is Verdict.RESIZE
    assert r.approved_qty == pytest.approx(100)
    assert any("position_size" in x for x in r.reasons)


def test_resize_accounts_for_existing_position():
    r = ev(kernel(), SYM, 50, ctx(positions={SYM: 80}))
    assert r.verdict is Verdict.RESIZE and r.approved_qty == pytest.approx(20)


def test_at_cap_adds_vetoed():
    r = ev(kernel(), SYM, 10, ctx(positions={SYM: 100}))
    assert r.verdict is Verdict.VETO


# --- max leverage -----------------------------------------------------------

def test_resize_to_max_leverage():
    k = kernel(max_position_pct=0.6, max_leverage=1.0)
    c = ctx(positions={"NVDA-PERP": 475, "TSLA-PERP": 475}, marks={"NVDA-PERP": 100, "TSLA-PERP": 100})
    r = ev(k, SYM, 100, c)  # gross 95k + 10k > 100k
    assert r.verdict is Verdict.RESIZE
    assert r.approved_qty == pytest.approx(50)
    assert any("max_leverage" in x for x in r.reasons)


def test_leverage_full_veto_when_no_room():
    k = kernel(max_position_pct=0.6, max_leverage=1.0)
    c = ctx(positions={"NVDA-PERP": 1000}, marks={"NVDA-PERP": 100})
    assert ev(k, SYM, 10, c).verdict is Verdict.VETO


def test_reducing_is_allowed_even_when_over_leverage():
    k = kernel(max_position_pct=0.6, max_leverage=1.0)
    c = ctx(positions={SYM: 1500})  # 150k gross on 100k equity: already over
    r = ev(k, SYM, -500, c)
    assert r.verdict is Verdict.APPROVE and r.approved_qty == -500


# --- max hold days ----------------------------------------------------------

def test_max_hold_forces_flatten():
    k = kernel(max_hold_days=5)
    c = ctx(positions={SYM: 40, "NVDA-PERP": -10},
            opened_at={SYM: NOW - timedelta(days=5), "NVDA-PERP": NOW - timedelta(days=4, hours=23)})
    flat = k.required_flattens(c)
    assert [(f.symbol, f.qty) for f in flat] == [(SYM, -40)]
    assert "max_hold" in flat[0].reason


def test_max_hold_blocks_adds_but_allows_close():
    k = kernel(max_hold_days=2)
    c = ctx(positions={SYM: 40}, opened_at={SYM: NOW - timedelta(days=3)})
    assert "max_hold_reached_no_adds" in ev(k, SYM, 10, c).reasons
    assert ev(k, SYM, -40, c, reduce_only=True).verdict is Verdict.APPROVE


def test_unknown_position_age_fails_closed():
    k = kernel()
    c = ctx(positions={SYM: 40}, opened_at={})
    assert [f.symbol for f in k.required_flattens(c)] == [SYM]


def test_reentry_cooldown_after_forced_exit():
    k = kernel(reentry_cooldown_hours=24)
    c = ctx(forced_exit={SYM: NOW - timedelta(hours=3)})
    r = ev(k, SYM, 10, c)
    assert r.verdict is Verdict.VETO and any("reentry_cooldown" in x for x in r.reasons)
    c2 = ctx(forced_exit={SYM: NOW - timedelta(hours=25)})
    assert ev(k, SYM, 10, c2).verdict is Verdict.APPROVE


# --- daily loss stop --------------------------------------------------------

def test_daily_loss_stop_blocks_opening_allows_closing():
    k = kernel(daily_loss_stop_pct=0.03)
    c = ctx(equity=96_900, day_start=100_000, positions={SYM: 40})
    assert k.daily_loss_breached(c)
    r = ev(k, SYM, 10, c)
    assert r.verdict is Verdict.VETO and any("daily_loss_stop" in x for x in r.reasons)
    assert ev(k, SYM, -40, c).verdict is Verdict.APPROVE


def test_daily_loss_stop_flattens_when_configured():
    c = ctx(equity=96_000, day_start=100_000, positions={SYM: 40, "NVDA-PERP": -5})
    assert {f.symbol for f in kernel(flatten_on_daily_stop=True).required_flattens(c)} == {SYM, "NVDA-PERP"}
    assert kernel(flatten_on_daily_stop=False).required_flattens(c) == []


def test_daily_loss_not_breached_just_above_threshold():
    c = ctx(equity=97_100, day_start=100_000)
    assert not kernel().daily_loss_breached(c)
    assert ev(kernel(), SYM, 10, c).verdict is Verdict.APPROVE


# --- extreme funding --------------------------------------------------------

def test_extreme_positive_funding_blocks_longs_not_shorts():
    hourly = 1.5 / 8760  # 150% APR, longs pay
    c = ctx(snaps={SYM: snap(SYM, funding_rate=hourly)})
    long_r = ev(kernel(), SYM, 10, c)
    assert long_r.verdict is Verdict.VETO and any("extreme_funding_long_pays" in x for x in long_r.reasons)
    assert ev(kernel(), SYM, -10, c).verdict is Verdict.APPROVE


def test_extreme_negative_funding_blocks_shorts():
    c = ctx(snaps={SYM: snap(SYM, funding_rate=-1.5 / 8760)})
    assert ev(kernel(), SYM, -10, c).verdict is Verdict.VETO
    assert ev(kernel(), SYM, 10, c).verdict is Verdict.APPROVE


def test_funding_interval_is_normalized():
    # 0.05% per 8h = 54.75% APR: below a 100% threshold
    c = ctx(snaps={SYM: snap(SYM, funding_rate=0.0005, interval_h=8)})
    assert ev(kernel(), SYM, 10, c).verdict is Verdict.APPROVE


# --- min notional -----------------------------------------------------------

def test_min_notional_vetoes_small_open():
    r = ev(kernel(min_notional=50), SYM, 0.3, ctx())  # $30
    assert r.verdict is Verdict.VETO and any("min_notional" in x for x in r.reasons)


def test_full_close_of_dust_allowed():
    r = ev(kernel(min_notional=50), SYM, -0.2, ctx(positions={SYM: 0.2}))
    assert r.verdict is Verdict.APPROVE and r.approved_qty == pytest.approx(-0.2)


def test_partial_close_below_min_notional_vetoed():
    r = ev(kernel(min_notional=50), SYM, -0.2, ctx(positions={SYM: 40}))
    assert r.verdict is Verdict.VETO


def test_resize_below_min_notional_becomes_veto():
    r = ev(kernel(min_notional=50), SYM, 10, ctx(positions={SYM: 99.7}))  # room = $30
    assert r.verdict is Verdict.VETO


# --- data quality -----------------------------------------------------------

def test_stale_data_blocks_opening_only():
    old = snap(SYM, ts=NOW - timedelta(minutes=10))
    c = ctx(positions={SYM: 40}, snaps={SYM: old})
    assert any("stale_market_data" in x for x in ev(kernel(), SYM, 10, c).reasons)
    assert ev(kernel(), SYM, -40, c).verdict is Verdict.APPROVE


def test_mark_oracle_divergence_blocks_opening():
    c = ctx(snaps={SYM: snap(SYM, mark=104, oracle=100)})  # 400 bps
    assert any("mark_oracle_divergence" in x for x in ev(kernel(), SYM, 10, c).reasons)


def test_non_positive_equity_blocks_opening():
    assert ev(kernel(), SYM, 1, ctx(equity=0, day_start=100)).verdict is Verdict.VETO


# --- flips and reduce-only --------------------------------------------------

def test_flip_split_into_close_and_open():
    r = ev(kernel(), SYM, -150, ctx(positions={SYM: 50}))
    assert r.verdict is Verdict.APPROVE and r.approved_qty == pytest.approx(-150)


def test_flip_opening_leg_capped():
    r = ev(kernel(), SYM, -250, ctx(positions={SYM: 50}))  # open leg 200 > cap 100
    assert r.verdict is Verdict.RESIZE and r.approved_qty == pytest.approx(-150)


def test_flip_blocked_open_leg_still_closes():
    c = ctx(equity=96_000, day_start=100_000, positions={SYM: 50})
    r = ev(kernel(), SYM, -150, c)
    assert r.verdict is Verdict.RESIZE and r.approved_qty == pytest.approx(-50)


def test_reduce_only_drops_opening_leg():
    r = ev(kernel(), SYM, -150, ctx(positions={SYM: 50}), reduce_only=True)
    assert r.verdict is Verdict.RESIZE and r.approved_qty == pytest.approx(-50)
    assert ev(kernel(), SYM, 10, ctx(), reduce_only=True).verdict is Verdict.VETO


# --- invariants (randomized) ------------------------------------------------

def test_invariants_never_breached_by_opening_trades():
    rng = random.Random(1234)
    syms = ["AAPL-PERP", "NVDA-PERP", "TSLA-PERP"]
    for _ in range(3000):
        lim = dict(max_position_pct=rng.uniform(0.02, 0.5), max_leverage=rng.uniform(0.5, 5.0))
        k = kernel(**lim)
        equity = rng.uniform(1_000, 1_000_000)
        marks = {s: rng.uniform(5, 1000) for s in syms}
        positions = {s: rng.choice([0, rng.uniform(-1, 1) * equity * 0.3 / marks[s]]) for s in syms}
        c = ctx(equity=equity, positions=positions, marks=marks)
        sym = rng.choice(syms)
        delta = rng.uniform(-1, 1) * equity * rng.uniform(0, 3) / marks[sym]
        r = ev(k, sym, delta, c, reduce_only=rng.random() < 0.1)

        cur = positions[sym]
        new = cur + r.approved_qty
        mark = marks[sym]
        # never trades in a direction it wasn't asked to, never exceeds the request
        assert abs(r.approved_qty) <= abs(delta) + 1e-9
        assert r.approved_qty == 0 or (r.approved_qty > 0) == (delta > 0)
        increased = abs(new) > abs(cur) + 1e-9 or (cur and new and (new > 0) != (cur > 0))
        if increased:
            assert abs(new) * mark <= lim["max_position_pct"] * equity * (1 + 1e-9) + 1e-6
            gross_after = sum(abs(q) * marks[s] for s, q in positions.items() if s != sym) + abs(new) * mark
            assert gross_after <= lim["max_leverage"] * equity * (1 + 1e-9) + 1e-6


def test_kernel_is_deterministic():
    c = ctx(positions={SYM: 30})
    a = ev(kernel(), SYM, 123.4567, c)
    b = ev(kernel(), SYM, 123.4567, c)
    assert a == b
