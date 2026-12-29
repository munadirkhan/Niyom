"""Conviction-to-size policy. Pure functions, expressed only in percent of equity,
so a $10k and a $50k account size identically in percent terms.

    size_pct = 0                                   if conviction < min_conviction (0.35)
             = lerp(floor, ceiling, conviction)    otherwise (0.20 -> 0.60)
             capped at HARD_MAX_POSITION_PCT (0.60)

lerp's ``t`` is the conviction itself, so the smallest non-zero size is
lerp(0.20, 0.60, 0.35) = 0.34 of equity, and conviction 1.0 maps to 0.60.
No path can put 100% of equity on one name: the hard cap is a module constant
below 1, and ``RiskLimits`` refuses any config above it.
"""

from __future__ import annotations

import math

HARD_MAX_POSITION_PCT = 0.60  # never more than 60% of equity on one name, whatever the config
if not 0 < HARD_MAX_POSITION_PCT < 1.0:  # survives python -O, unlike assert
    raise RuntimeError("HARD_MAX_POSITION_PCT must be below 100% of equity")

DEFAULT_MIN_CONVICTION = 0.35
DEFAULT_SIZE_FLOOR = 0.20
DEFAULT_SIZE_CEILING = 0.60


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def size_pct(conviction: float | None, *, min_conviction: float = DEFAULT_MIN_CONVICTION,
             floor: float = DEFAULT_SIZE_FLOOR, ceiling: float = DEFAULT_SIZE_CEILING) -> float:
    """Target |position notional| / equity for a conviction in [0, 1]."""
    if conviction is None or not math.isfinite(conviction) or conviction < min_conviction:
        return 0.0
    t = min(1.0, conviction)
    return min(lerp(floor, ceiling, t), ceiling, HARD_MAX_POSITION_PCT)
