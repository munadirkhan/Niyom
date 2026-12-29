"""Pure-code Risk Kernel.

No I/O, no clock reads, no randomness: every input arrives in ``RiskContext``, so
decisions are reproducible and unit-testable. The kernel can APPROVE, RESIZE or
VETO any proposed position change, and it reports which positions must be
force-flattened (max hold, daily loss stop).

Model
-----
A proposal is a signed quantity delta for one symbol. It is split into:

* a closing leg, which moves the position toward zero. It is always allowed,
  because risk reduction must never be blocked by a risk rule.
* an opening leg, which adds exposure or flips through zero. It is subject to
  every blocking rule (veto) and sizing rule (resize).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import Any

from src.adapters.types import EPS, AccountState, Instrument, MarketSnapshot, sign
from src.risk.controls import SymbolControl, effective
from src.risk.limits import RiskLimits


class Verdict(str, Enum):
    APPROVE = "approve"
    RESIZE = "resize"
    VETO = "veto"


@dataclass(frozen=True)
class RiskContext:
    now: datetime
    account: AccountState
    day_start_equity: float
    market: Mapping[str, MarketSnapshot]
    instruments: Mapping[str, Instrument]
    # Authoritative hold clock per symbol (tracked by the system, not trusted from venue).
    position_opened_at: Mapping[str, datetime] = field(default_factory=dict)
    # Time of the last forced exit (max hold / daily stop / desk flatten) per symbol.
    last_forced_exit_at: Mapping[str, datetime] = field(default_factory=dict)
    # Operator controls from the Desk Bot ("*" = all symbols). Tighten-only.
    symbol_controls: Mapping[str, SymbolControl] = field(default_factory=dict)


@dataclass(frozen=True)
class RiskResult:
    verdict: Verdict
    symbol: str
    requested_qty: float
    approved_qty: float
    reasons: tuple[str, ...]
    metrics: dict[str, Any]

    @property
    def approved(self) -> bool:
        return self.verdict is not Verdict.VETO and sign(self.approved_qty) != 0


@dataclass(frozen=True)
class FlattenRequirement:
    symbol: str
    qty: float  # signed delta that closes the position
    reason: str


class RiskKernel:
    def __init__(self, limits: RiskLimits) -> None:
        self.limits = limits

    # ------------------------------------------------------------------
    # Account-level state
    # ------------------------------------------------------------------
    def daily_pnl_pct(self, ctx: RiskContext) -> float:
        if ctx.day_start_equity <= 0:
            return -1.0
        return ctx.account.equity / ctx.day_start_equity - 1.0

    def daily_loss_breached(self, ctx: RiskContext) -> bool:
        return self.daily_pnl_pct(ctx) <= -self.limits.daily_loss_stop_pct

    def position_age(self, ctx: RiskContext, symbol: str) -> timedelta | None:
        opened = ctx.position_opened_at.get(symbol)
        if opened is None:
            pos = ctx.account.position(symbol)
            opened = pos.opened_at if pos else None
        return None if opened is None else ctx.now - opened

    def hold_expired(self, ctx: RiskContext, symbol: str) -> bool:
        age = self.position_age(ctx, symbol)
        if age is None:
            # Unknown age on an open position: fail closed.
            return ctx.account.position(symbol) is not None
        return age >= timedelta(days=self.limits.max_hold_days)

    def in_reentry_cooldown(self, ctx: RiskContext, symbol: str) -> bool:
        last = ctx.last_forced_exit_at.get(symbol)
        if last is None or self.limits.reentry_cooldown_hours <= 0:
            return False
        return ctx.now - last < timedelta(hours=self.limits.reentry_cooldown_hours)

    def required_flattens(self, ctx: RiskContext) -> list[FlattenRequirement]:
        """Positions that must be closed now, regardless of any signal."""
        out: list[FlattenRequirement] = []
        daily_stop = self.limits.flatten_on_daily_stop and self.daily_loss_breached(ctx)
        for pos in ctx.account.positions:
            if sign(pos.qty) == 0:
                continue
            if self.hold_expired(ctx, pos.symbol):
                age = self.position_age(ctx, pos.symbol)
                age_txt = "unknown" if age is None else f"{age.total_seconds() / 86400:.2f}d"
                out.append(FlattenRequirement(pos.symbol, -pos.qty,
                                              f"max_hold: age {age_txt} >= {self.limits.max_hold_days}d"))
            elif daily_stop:
                out.append(FlattenRequirement(pos.symbol, -pos.qty,
                                              f"daily_loss_stop: {self.daily_pnl_pct(ctx):.2%}"))
        return out

    # ------------------------------------------------------------------
    # Proposal evaluation
    # ------------------------------------------------------------------
    def evaluate(self, symbol: str, delta_qty: float, ctx: RiskContext, *, reduce_only: bool = False,
                 conviction: float | None = None) -> RiskResult:
        """Approve, resize or veto a signed position change.

        ``conviction`` (0..1) is required for any opening leg. The resulting
        position is capped at ``limits.size_pct(conviction) * equity``, which is
        0 below ``min_conviction``. Closing legs never need conviction.
        """
        L = self.limits
        reasons: list[str] = []
        metrics: dict[str, Any] = {}

        def veto(why: str) -> RiskResult:
            return RiskResult(Verdict.VETO, symbol, delta_qty, 0.0, tuple(reasons + [why]), metrics)

        if sign(delta_qty) == 0:
            return veto("zero_qty")
        inst = ctx.instruments.get(symbol)
        if inst is None:
            return veto("unknown_instrument")
        snap = ctx.market.get(symbol)
        if snap is None or snap.mark <= 0:
            return veto("no_market_data")

        mark = snap.mark
        equity = ctx.account.equity
        cur = ctx.account.qty(symbol)
        control = effective(ctx.symbol_controls, symbol)
        target_pct = L.size_pct(conviction, control)
        metrics.update(mark=mark, equity=equity, current_qty=cur, conviction=conviction, size_pct=target_pct)
        if not control.is_default:
            metrics["control"] = {"paused": control.paused, "max_position_pct": control.max_position_pct,
                                  "min_conviction": control.min_conviction}

        # --- split into closing and opening legs ---------------------------
        if sign(cur) != 0 and sign(delta_qty) == -sign(cur):
            close_qty = delta_qty if abs(delta_qty) <= abs(cur) else -cur
            open_qty = delta_qty - close_qty
        else:
            close_qty, open_qty = 0.0, delta_qty
        if reduce_only and sign(open_qty) != 0:
            reasons.append("reduce_only: opening leg dropped")
            open_qty = 0.0
        if sign(close_qty) == 0 and sign(open_qty) == 0:
            return veto("reduce_only_would_not_reduce")

        # Partial closes are rounded to step; full closes stay exact.
        if sign(close_qty) != 0 and abs(close_qty) < abs(cur) - EPS:
            close_qty = inst.round_qty(close_qty)
        base_after_close = cur + close_qty  # same sign as cur, or zero

        # --- blocking rules for the opening leg ----------------------------
        if sign(open_qty) != 0:
            block = self._opening_blockers(symbol, open_qty, cur, snap, ctx, metrics)
            if control.paused:
                block.append("symbol_paused (desk)")
            if conviction is None:
                block.append("missing_conviction")
            elif target_pct <= 0:
                block.append(f"conviction_below_threshold ({conviction:.2f} < "
                             f"{L.effective_min_conviction(control)})")
            if block:
                reasons.extend(block)
                open_qty = 0.0

        # --- sizing rules for the opening leg ------------------------------
        if sign(open_qty) != 0:
            cap_notional = target_pct * equity  # already min(conviction size, max_position_pct)
            room_pos = max(0.0, cap_notional - abs(base_after_close) * mark)

            cur_pos = ctx.account.position(symbol)
            gross_other = ctx.account.gross_notional - (cur_pos.notional if cur_pos else 0.0)
            gross_base = gross_other + abs(base_after_close) * mark
            room_lev = max(0.0, L.max_leverage * equity - gross_base)

            want = abs(open_qty) * mark
            allowed = min(want, room_pos, room_lev)
            metrics.update(cap_notional=cap_notional, room_position=room_pos, room_leverage=room_lev,
                           gross_before=ctx.account.gross_notional)
            if allowed < want - 1e-9:
                which = "position_size" if room_pos <= room_lev else "max_leverage"
                reasons.append(f"resized_by_{which}: {want:.2f} -> {allowed:.2f} notional")
                open_qty = sign(open_qty) * allowed / mark
            open_qty = inst.round_qty(open_qty)
            if sign(open_qty) != 0 and (abs(open_qty) * mark < L.min_notional or abs(open_qty) < inst.min_qty):
                reasons.append(f"opening_leg_below_min_notional ({abs(open_qty) * mark:.2f} < {L.min_notional})")
                open_qty = 0.0

        # --- min notional on partial closes -------------------------------
        if sign(close_qty) != 0 and abs(close_qty) < abs(cur) - EPS:
            if abs(close_qty) * mark < L.min_notional or abs(close_qty) < inst.min_qty:
                reasons.append(f"partial_close_below_min_notional ({abs(close_qty) * mark:.2f})")
                close_qty = 0.0

        final = close_qty + open_qty
        final = 0.0 if sign(final) == 0 else round(final, 12)
        metrics.update(final_qty=final, final_notional=abs(final) * mark,
                       resulting_qty=cur + final, daily_pnl_pct=self.daily_pnl_pct(ctx))

        if sign(final) == 0:
            return RiskResult(Verdict.VETO, symbol, delta_qty, 0.0, tuple(reasons or ["nothing_to_do"]), metrics)
        # Rounding to the venue step alone is not a resize.
        if not reasons and abs(final - delta_qty) < max(inst.qty_step, EPS) + EPS:
            return RiskResult(Verdict.APPROVE, symbol, delta_qty, final, tuple(reasons), metrics)
        return RiskResult(Verdict.RESIZE, symbol, delta_qty, final, tuple(reasons), metrics)

    # ------------------------------------------------------------------
    def _opening_blockers(self, symbol: str, open_qty: float, cur: float, snap: MarketSnapshot,
                          ctx: RiskContext, metrics: dict[str, Any]) -> list[str]:
        L = self.limits
        out: list[str] = []
        if ctx.account.equity <= 0:
            out.append("non_positive_equity")
        if self.daily_loss_breached(ctx):
            out.append(f"daily_loss_stop ({self.daily_pnl_pct(ctx):.2%} <= -{L.daily_loss_stop_pct:.2%})")
        age_sec = (ctx.now - snap.ts).total_seconds()
        metrics["data_age_sec"] = age_sec
        if age_sec > L.max_data_age_sec or age_sec < -5:
            out.append(f"stale_market_data ({age_sec:.0f}s)")
        dev = abs(snap.basis_bps)
        metrics["mark_oracle_dev_bps"] = dev
        if dev > L.max_mark_oracle_dev_bps:
            out.append(f"mark_oracle_divergence ({dev:.0f}bps)")
        apr = snap.funding_apr
        metrics["funding_apr"] = apr
        if sign(open_qty) > 0 and apr > L.extreme_funding_apr:
            out.append(f"extreme_funding_long_pays ({apr:.0%} APR)")
        if sign(open_qty) < 0 and apr < -L.extreme_funding_apr:
            out.append(f"extreme_funding_short_pays ({apr:.0%} APR)")
        if sign(cur) == sign(open_qty) and sign(cur) != 0 and self.hold_expired(ctx, symbol):
            out.append("max_hold_reached_no_adds")
        if self.in_reentry_cooldown(ctx, symbol):
            out.append(f"reentry_cooldown ({L.reentry_cooldown_hours}h after forced exit)")
        return out
