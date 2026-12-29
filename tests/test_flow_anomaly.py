from __future__ import annotations

import math
import random
from datetime import datetime, timedelta, timezone

import pytest

from src.adapters.types import Bar, MarketSnapshot
from src.agents.anomaly import AnomalyParams, detect
from src.agents.flow import FlowParams, directional_view, price_features

NOW = datetime(2026, 3, 2, 15, tzinfo=timezone.utc)


def bars(n: int = 60, seed: int = 1, drift: float = 0.0, last: dict | None = None) -> list[Bar]:
    rng = random.Random(seed)
    out, px = [], 100.0
    for i in range(n):
        day = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(days=i)
        o = px
        c = px * math.exp(drift + rng.gauss(0, 0.015))
        out.append(Bar(day, o, max(o, c) * 1.005, min(o, c) * 0.995, c, 1e6 * math.exp(rng.gauss(0, 0.2))))
        px = c
    if last:
        b = out[-1]
        prev = out[-2].close
        c = prev * (1 + last.get("ret", 0.0))
        o = prev * (1 + last.get("gap", 0.0))
        out[-1] = Bar(b.ts, o, max(o, c) * 1.002, min(o, c) * 0.998, c, b.volume * last.get("vol", 1.0))
    return out


def snap(funding_apr: float = 0.0, basis_bps: float = 0.0, oracle_age_sec: float = 0.0) -> MarketSnapshot:
    oracle = 100.0
    return MarketSnapshot(symbol="AAPL-PERP", ts=NOW, mark=oracle * (1 + basis_bps / 1e4), oracle=oracle,
                          funding_rate=funding_apr / 8760, funding_interval_hours=1.0, open_interest=1e5,
                          oracle_ts=NOW - timedelta(seconds=oracle_age_sec))


P = FlowParams()


# --- anomaly ----------------------------------------------------------------

def test_quiet_bars_low_severity():
    r = detect(bars(), AnomalyParams(use_iforest=False))
    assert r.severity == 0 and not [f for f in r.flags if ">" in f]


@pytest.mark.parametrize("last,flag", [({"ret": 0.12}, "abs_return>0.1"), ({"vol": 8.0}, "volume_spike>3"),
                                       ({"gap": 0.06, "ret": 0.06}, "gap>0.05")])
def test_rule_flags(last, flag):
    r = detect(bars(last=last), AnomalyParams(use_iforest=False))
    assert flag in r.flags and 0.5 <= r.severity <= 1.0


def test_rule_severity_scales_to_one_at_double_threshold():
    assert detect(bars(last={"ret": 0.20}), AnomalyParams(use_iforest=False)).severity == pytest.approx(1.0)


def test_iforest_flags_outlier_bar():
    pytest.importorskip("sklearn")
    r = detect(bars(last={"ret": 0.08, "vol": 2.5, "gap": 0.04}), AnomalyParams())  # below every rule threshold
    assert "iforest" in r.flags and r.severity > 0
    assert r.severity <= AnomalyParams().iforest_weight
    assert detect(bars(), AnomalyParams()).severity < 0.3


def test_insufficient_bars():
    assert "insufficient_bars" in detect(bars(1)).flags


# --- directional view -------------------------------------------------------

def test_weekly_reversal_sign():
    up = price_features(bars(drift=0.01), NOW, P)
    down = price_features(bars(drift=-0.01), NOW, P)
    assert up["momentum_z"] > 0 > down["momentum_z"]
    b_up, comp_up, _ = directional_view(snap(), up, 0.0, P)
    b_down, _, _ = directional_view(snap(), down, 0.0, P)
    assert comp_up["reversal"] < 0 and b_down > b_up  # contrarian at a 1-7 day horizon
    trend = FlowParams(momentum_sign=1)
    assert directional_view(snap(), up, 0.0, trend)[1]["reversal"] > 0


def test_high_volume_without_big_move_is_bullish():
    f = {"momentum_5d": 0.0, "momentum_z": 0.0, "volume_ratio": 3.0}
    _, comp, _ = directional_view(snap(), f, 0.0, P)
    assert comp["volume"] > 0
    _, comp_low, _ = directional_view(snap(), {**f, "volume_ratio": 0.4}, 0.0, P)
    assert comp_low["volume"] < 0


def test_funding_is_contrarian_and_asymmetric():
    f = {"momentum_5d": None, "momentum_z": None, "volume_ratio": None}
    neg = directional_view(snap(funding_apr=-0.8), f, 0.0, P)[1]["funding"]
    pos = directional_view(snap(funding_apr=+0.8), f, 0.0, P)[1]["funding"]
    assert neg > 0 > pos and abs(pos) == pytest.approx(abs(neg) * P.positive_funding_weight)
    amplified = directional_view(snap(funding_apr=-0.8), f, 20.0, P)[1]["funding"]  # OI build-up
    assert amplified > neg


def test_basis_ignored_when_oracle_stale():
    f = {"momentum_5d": None, "momentum_z": None, "volume_ratio": None}
    fresh = directional_view(snap(basis_bps=80), f, 0.0, P)
    stale = directional_view(snap(basis_bps=80, oracle_age_sec=3 * 3600), f, 0.0, P)
    assert fresh[1]["basis"] < 0 and "basis" not in stale[1] and "oracle_stale" in stale[2]


def test_bias_bounded():
    for apr in (-5, 5):
        for basis in (-500, 500):
            for drift in (-0.05, 0.05):
                b, _, _ = directional_view(snap(apr, basis), price_features(bars(drift=drift), NOW, P), 50, P)
                assert -1 <= b <= 1


def test_volume_ratio_skips_todays_partial_bar():
    bs = bars()
    today = Bar(NOW.replace(hour=0), bs[-1].close, bs[-1].close, bs[-1].close, bs[-1].close, 1.0)
    f = price_features(bs + [today], NOW, P)
    assert f["volume_ratio"] is not None and f["volume_ratio"] > 0.3  # not the tiny partial volume
