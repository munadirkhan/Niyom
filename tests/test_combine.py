from __future__ import annotations

import pytest

from src.agents.combine import CombineParams, combine, funding_factor


def test_agreeing_signals_use_weighted_sum():
    c = combine(0.6, 0.0, 0.8, 0.0, 0.0)
    assert c.direction == 1
    assert c.combined == pytest.approx(0.45 * 0.6 + 0.55 * 0.8)
    assert c.conviction == pytest.approx(c.combined)


def test_agreeing_bearish():
    c = combine(-0.5, 0.0, -0.4, 0.0, 0.0)
    assert c.direction == -1 and c.conviction == pytest.approx(0.45 * 0.5 + 0.55 * 0.4)


@pytest.mark.parametrize("s,f", [(0.9, -0.9), (-0.2, 0.7), (0.0, 0.5), (0.5, 0.0), (None, 0.5), (0.5, None)])
def test_disagreement_or_missing_means_zero_conviction(s, f):
    c = combine(s, 0.0, f, 0.0, 0.0)
    assert c.conviction == 0 and c.direction == 0


def test_crowding_halves_conviction_at_most():
    base = combine(0.8, 0.0, 0.8, 0.0, 0.0).conviction
    assert combine(0.8, 1.0, 0.8, 0.0, 0.0).conviction == pytest.approx(base * 0.5)
    assert combine(0.8, 0.4, 0.8, 0.0, 0.0).conviction == pytest.approx(base * 0.8)


def test_hype_is_not_a_buy_signal():
    # extreme bullish crowded sentiment can only ever lower conviction vs the same signal uncrowded
    for crowded in (0.0, 0.3, 0.7, 1.0):
        assert combine(1.0, crowded, 0.5, 0.0, 0.0).conviction <= combine(1.0, 0.0, 0.5, 0.0, 0.0).conviction


def test_funding_penalty_only_on_paying_side():
    p = CombineParams(extreme_funding_apr=1.0)
    assert funding_factor(+1, 0.4, 1.0, 0.5) == 1.0  # below soft threshold
    assert funding_factor(+1, 0.75, 1.0, 0.5) == pytest.approx(0.5)  # halfway soft -> extreme
    assert funding_factor(+1, 1.2, 1.0, 0.5) == 0.0  # beyond extreme
    assert funding_factor(-1, 1.2, 1.0, 0.5) == 1.0  # shorts receive positive funding
    long_paying = combine(0.8, 0.0, 0.8, 0.75, 0.0, p).conviction
    short_receiving = combine(-0.8, 0.0, -0.8, 0.75, 0.0, p).conviction
    assert long_paying == pytest.approx(short_receiving * 0.5)


def test_anomaly_severity_penalty():
    base = combine(0.8, 0.0, 0.8, 0.0, 0.0).conviction
    assert combine(0.8, 0.0, 0.8, 0.0, 0.5).conviction == pytest.approx(base * 0.5)
    assert combine(0.8, 0.0, 0.8, 0.0, 1.0).conviction == 0.0


def test_conviction_bounded():
    for s in (-1, -0.3, 0.3, 1):
        for f in (-1, -0.3, 0.3, 1):
            c = combine(s, 0.0, f, 0.0, 0.0)
            assert 0.0 <= c.conviction <= 1.0
