"""Per-symbol operator controls (set via the Desk Bot). Pure data, TIGHTEN-ONLY.

A control can pause a name or tighten its limits. It can never loosen them:
``RiskLimits.size_pct`` takes the *stricter* of the global limit and the control,
so a bad or tampered row in the DB still cannot raise size above the global
cap or lower the conviction threshold below the global one. ``"*"`` applies to
every symbol.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

ALL_SYMBOLS = "*"


@dataclass(frozen=True)
class SymbolControl:
    paused: bool = False  # blocks opening legs; closing (and force-flatten) still allowed
    max_position_pct: float | None = None  # per-name size cap (fraction of equity)
    min_conviction: float | None = None  # per-name conviction threshold

    @property
    def is_default(self) -> bool:
        return not self.paused and self.max_position_pct is None and self.min_conviction is None


def _valid(x: float | None) -> float | None:
    return x if x is not None and math.isfinite(x) else None


def merge(*controls: SymbolControl | None) -> SymbolControl:
    """Combine controls, keeping the strictest value of each field."""
    paused = False
    caps: list[float] = []
    thresholds: list[float] = []
    for c in controls:
        if c is None:
            continue
        paused = paused or c.paused
        if _valid(c.max_position_pct) is not None:
            caps.append(c.max_position_pct)  # type: ignore[arg-type]
        if _valid(c.min_conviction) is not None:
            thresholds.append(c.min_conviction)  # type: ignore[arg-type]
    return SymbolControl(paused, min(caps) if caps else None, max(thresholds) if thresholds else None)


def effective(controls: Mapping[str, SymbolControl], symbol: str) -> SymbolControl:
    return merge(controls.get(ALL_SYMBOLS), controls.get(symbol))
