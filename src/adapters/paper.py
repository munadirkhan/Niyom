"""Paper execution: simulated fills against any MarketDataAdapter.

Works with the mock feed or with a real (private) market-data adapter, so you can
paper trade on live prices without any order ever leaving the process.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from src.adapters.base import ExecutionAdapter, MarketDataAdapter
from src.adapters.types import (
    EPS,
    AccountState,
    OrderRequest,
    OrderResult,
    OrderStatus,
    OrderType,
    Position,
    sign,
)
from src.clock import Clock, SystemClock


@dataclass
class _PaperPos:
    qty: float
    entry: float
    opened_at: datetime


class PaperExecutionAdapter(ExecutionAdapter):
    name = "paper"

    def __init__(
        self,
        market_data: MarketDataAdapter,
        clock: Clock | None = None,
        starting_equity: float = 100_000.0,
        fee_bps: float = 5.0,
        slippage_bps: float = 2.0,
    ) -> None:
        self.md = market_data
        self.clock = clock or SystemClock()
        self.cash = float(starting_equity)
        self.fee_bps = fee_bps
        self.slippage_bps = slippage_bps
        self.positions: dict[str, _PaperPos] = {}
        self._seen_orders: dict[str, OrderResult] = {}
        self._last_funding_ts = self.clock.now()
        self.funding_paid = 0.0

    @property
    def is_paper(self) -> bool:
        return True

    def account(self) -> AccountState:
        now = self.clock.now()
        self._accrue_funding(now)
        positions = []
        upnl = 0.0
        for sym, p in self.positions.items():
            mark = self.md.snapshot(sym).mark
            pos = Position(symbol=sym, qty=p.qty, entry_price=p.entry, mark=mark, opened_at=p.opened_at)
            upnl += pos.unrealized_pnl
            positions.append(pos)
        return AccountState(ts=now, equity=self.cash + upnl, cash=self.cash, positions=tuple(positions))

    def submit_order(self, request: OrderRequest) -> OrderResult:
        if request.client_order_id in self._seen_orders:  # idempotency
            return self._seen_orders[request.client_order_id]
        now = self.clock.now()
        self._accrue_funding(now)
        snap = self.md.snapshot(request.symbol)
        side_sign = request.side.sign
        bid = snap.bid or snap.mark
        ask = snap.ask or snap.mark
        touch = ask if side_sign > 0 else bid
        price = touch * (1.0 + side_sign * self.slippage_bps / 1e4)

        if request.order_type is OrderType.LIMIT:
            assert request.limit_price is not None
            marketable = request.limit_price >= touch if side_sign > 0 else request.limit_price <= touch
            if not marketable:
                return self._done(request, OrderStatus.REJECTED, 0.0, None, 0.0, now,
                                  "paper: resting limit orders not simulated")
            price = min(price, request.limit_price) if side_sign > 0 else max(price, request.limit_price)

        qty = request.qty
        cur = self.positions.get(request.symbol)
        cur_qty = cur.qty if cur else 0.0
        if request.reduce_only:
            if sign(cur_qty) == 0 or sign(cur_qty) == side_sign:
                return self._done(request, OrderStatus.REJECTED, 0.0, None, 0.0, now,
                                  "reduce-only order would increase position")
            qty = min(qty, abs(cur_qty))

        self._apply_fill(request.symbol, side_sign * qty, price, now)
        fee = abs(qty * price) * self.fee_bps / 1e4
        self.cash -= fee
        return self._done(request, OrderStatus.FILLED, qty, price, fee, now, "paper fill")

    def cancel_all(self, symbol: str | None = None) -> None:
        return None  # no resting orders in the paper simulator

    # -- internals --------------------------------------------------------
    def _done(self, req: OrderRequest, status: OrderStatus, filled: float, px: float | None,
              fee: float, ts: datetime, msg: str) -> OrderResult:
        res = OrderResult(client_order_id=req.client_order_id, status=status, filled_qty=filled,
                          avg_price=px, fee=fee, ts=ts, venue_order_id=f"paper-{len(self._seen_orders) + 1}",
                          message=msg)
        self._seen_orders[req.client_order_id] = res
        return res

    def _apply_fill(self, symbol: str, signed_qty: float, price: float, now: datetime) -> None:
        cur = self.positions.get(symbol)
        if cur is None or sign(cur.qty) == 0:
            self.positions[symbol] = _PaperPos(qty=signed_qty, entry=price, opened_at=now)
            return
        if sign(cur.qty) == sign(signed_qty):  # add
            new_qty = cur.qty + signed_qty
            cur.entry = (cur.qty * cur.entry + signed_qty * price) / new_qty
            cur.qty = new_qty
            return
        close_qty = min(abs(signed_qty), abs(cur.qty))
        self.cash += close_qty * (price - cur.entry) * sign(cur.qty)  # realized PnL
        remaining = abs(signed_qty) - close_qty
        if abs(signed_qty) < abs(cur.qty) - EPS:
            cur.qty += signed_qty
        elif remaining <= EPS:
            del self.positions[symbol]
        else:  # flip: new position, new hold clock
            self.positions[symbol] = _PaperPos(qty=sign(signed_qty) * remaining, entry=price, opened_at=now)

    def _accrue_funding(self, now: datetime) -> None:
        dt_h = (now - self._last_funding_ts).total_seconds() / 3600.0
        if dt_h <= 0:
            return
        for sym, p in self.positions.items():
            snap = self.md.snapshot(sym)
            interval = snap.funding_interval_hours or 1.0
            payment = -p.qty * snap.mark * snap.funding_rate * (dt_h / interval)
            self.cash += payment
            self.funding_paid -= payment
        self._last_funding_ts = now
