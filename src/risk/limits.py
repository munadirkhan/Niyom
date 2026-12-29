"""Risk limits. Validated at construction so a bad config cannot start the system."""

from __future__ import annotations

from dataclasses import dataclass

from src.risk.controls import SymbolControl
from src.risk.sizing import (
    DEFAULT_MIN_CONVICTION,
    DEFAULT_SIZE_CEILING,
    DEFAULT_SIZE_FLOOR,
    HARD_MAX_POSITION_PCT,
    size_pct,
)

# Hard ceiling on holding period. This is a product constraint (short-term only),
# not a tunable. Config may set a LOWER value but never a higher one.
HARD_MAX_HOLD_DAYS = 7.0


@dataclass(frozen=True)
class RiskLimits:
    max_position_pct: float = HARD_MAX_POSITION_PCT  # absolute per-name cap (<= 0.60)
    min_conviction: float = DEFAULT_MIN_CONVICTION  # below this, size is 0
    size_floor_pct: float = DEFAULT_SIZE_FLOOR  # lerp start
    size_ceiling_pct: float = DEFAULT_SIZE_CEILING  # lerp end (<= max_position_pct cap)
    max_leverage: float = 2.0  # max gross notional / equity
    max_hold_days: float = 5.0  # force flatten at this age (<= HARD_MAX_HOLD_DAYS)
    daily_loss_stop_pct: float = 0.03  # stop opening risk at -3% vs start-of-day equity
    flatten_on_daily_stop: bool = True  # also flatten everything when the stop trips
    extreme_funding_apr: float = 1.0  # block opening on the paying side beyond |100%| APR
    min_notional: float = 50.0  # minimum order notional (except full closes)
    max_data_age_sec: float = 180.0  # block opening on stale market data
    max_mark_oracle_dev_bps: float = 300.0  # block opening when mark/oracle diverge
    reentry_cooldown_hours: float = 24.0  # after a forced exit, block re-entry for this long

    def __post_init__(self) -> None:
        def require(cond: bool, msg: str) -> None:
            if not cond:
                raise ValueError(f"invalid RiskLimits: {msg}")

        require(0 < self.max_position_pct <= HARD_MAX_POSITION_PCT,
                f"max_position_pct must be in (0, {HARD_MAX_POSITION_PCT}]")
        require(0 <= self.min_conviction <= 1, "min_conviction must be in [0, 1]")
        require(0 < self.size_floor_pct <= self.size_ceiling_pct <= HARD_MAX_POSITION_PCT,
                f"need 0 < size_floor_pct <= size_ceiling_pct <= {HARD_MAX_POSITION_PCT}")
        require(0 < self.max_leverage <= 20.0, "max_leverage must be in (0, 20]")
        require(0 < self.max_hold_days <= HARD_MAX_HOLD_DAYS, f"max_hold_days must be in (0, {HARD_MAX_HOLD_DAYS}]")
        require(0 < self.daily_loss_stop_pct < 1.0, "daily_loss_stop_pct must be in (0, 1)")
        require(self.extreme_funding_apr > 0, "extreme_funding_apr must be > 0")
        require(self.min_notional >= 0, "min_notional must be >= 0")
        require(self.max_data_age_sec > 0, "max_data_age_sec must be > 0")
        require(self.max_mark_oracle_dev_bps > 0, "max_mark_oracle_dev_bps must be > 0")
        require(self.reentry_cooldown_hours >= 0, "reentry_cooldown_hours must be >= 0")

    def size_pct(self, conviction: float | None, control: SymbolControl | None = None) -> float:
        """Conviction-derived target size as a fraction of equity, after every cap.

        A per-symbol ``control`` can only tighten: the threshold used is the higher
        one, and the cap used is the lower one.
        """
        threshold = self.min_conviction
        cap = self.max_position_pct
        if control is not None:
            if control.min_conviction is not None:
                threshold = max(threshold, control.min_conviction)
            if control.max_position_pct is not None:
                cap = min(cap, max(0.0, control.max_position_pct))
        raw = size_pct(conviction, min_conviction=threshold, floor=self.size_floor_pct,
                       ceiling=self.size_ceiling_pct)
        return min(raw, cap)

    def effective_min_conviction(self, control: SymbolControl | None = None) -> float:
        if control is not None and control.min_conviction is not None:
            return max(self.min_conviction, control.min_conviction)
        return self.min_conviction
