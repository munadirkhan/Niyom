from __future__ import annotations

import pytest

from src.adapters.mock import MockMarketDataAdapter
from src.adapters.paper import PaperExecutionAdapter
from src.adapters.types import OrderRequest, OrderStatus, Side
from src.clock import SimClock

SYM = "AAPL-PERP"


def setup(funding: float = 0.0):
    clock = SimClock()
    md = MockMarketDataAdapter(clock=clock)
    md.set_funding_override(SYM, funding)
    return clock, md, PaperExecutionAdapter(md, clock=clock, starting_equity=10_000, fee_bps=0, slippage_bps=0)


def order(side: Side, qty: float, reduce_only: bool = False, cid: str | None = None) -> OrderRequest:
    order.n = getattr(order, "n", 0) + 1
    return OrderRequest(client_order_id=cid or f"t{order.n}", symbol=SYM, side=side, qty=qty, reduce_only=reduce_only)


def test_open_close_round_trip_conserves_equity_without_costs():
    clock, md, ex = setup()
    assert ex.submit_order(order(Side.BUY, 10)).status is OrderStatus.FILLED
    assert ex.account().qty(SYM) == 10
    ex.submit_order(order(Side.SELL, 10))
    acct = ex.account()
    assert acct.positions == ()
    # bid/ask spread is the only cost here
    assert acct.equity == pytest.approx(10_000, abs=1.0)


def test_idempotent_on_client_order_id():
    _, _, ex = setup()
    ex.submit_order(order(Side.BUY, 1, cid="same"))
    ex.submit_order(order(Side.BUY, 1, cid="same"))
    assert ex.account().qty(SYM) == 1


def test_reduce_only_cannot_increase_or_flip():
    _, _, ex = setup()
    assert ex.submit_order(order(Side.SELL, 1, reduce_only=True)).status is OrderStatus.REJECTED
    ex.submit_order(order(Side.BUY, 2))
    r = ex.submit_order(order(Side.SELL, 5, reduce_only=True))
    assert r.filled_qty == 2 and ex.account().positions == ()


def test_flip_resets_open_time():
    clock, _, ex = setup()
    ex.submit_order(order(Side.BUY, 2))
    t0 = ex.account().position(SYM).opened_at
    clock.advance(3600)
    ex.submit_order(order(Side.BUY, 1))
    assert ex.account().position(SYM).opened_at == t0  # adding keeps the clock
    clock.advance(3600)
    ex.submit_order(order(Side.SELL, 5))
    p = ex.account().position(SYM)
    assert p.qty == pytest.approx(-2) and p.opened_at > t0


def test_long_pays_positive_funding():
    clock, md, ex = setup(funding=0.0001)  # per hour
    ex.submit_order(order(Side.BUY, 10))
    cash0 = ex.account().cash
    clock.advance(3600 * 10)
    assert ex.account().cash < cash0
    assert ex.funding_paid > 0
