"""Venue-neutral value types shared by adapters, agents and the risk kernel.

Conventions
-----------
* All timestamps are timezone-aware UTC.
* Quantities are signed in base units (contracts / synthetic shares): +long, -short.
* ``funding_rate`` is the rate per funding interval. Positive => longs pay shorts.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any

from src.clock import parse_dt

EPS = 1e-12


def sign(x: float) -> int:
    if x > EPS:
        return 1
    if x < -EPS:
        return -1
    return 0


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"

    @property
    def sign(self) -> int:
        return 1 if self is Side.BUY else -1

    @classmethod
    def from_qty(cls, signed_qty: float) -> "Side":
        if sign(signed_qty) == 0:
            raise ValueError("cannot derive side from zero quantity")
        return cls.BUY if signed_qty > 0 else cls.SELL


class OrderType(str, Enum):
    MARKET = "market"
    LIMIT = "limit"


class OrderStatus(str, Enum):
    PENDING = "pending"
    FILLED = "filled"
    PARTIALLY_FILLED = "partially_filled"
    REJECTED = "rejected"
    CANCELED = "canceled"
    BLOCKED = "blocked"  # stopped locally (kill switch, stale intent, ...)
    ERROR = "error"


@dataclass(frozen=True)
class Instrument:
    symbol: str  # venue symbol, e.g. "AAPL-PERP"
    underlying: str  # equity ticker used for news, e.g. "AAPL"
    qty_step: float = 0.001
    min_qty: float = 0.0
    tick_size: float = 0.01
    funding_interval_hours: float = 1.0

    def round_qty(self, qty: float) -> float:
        """Round toward zero to the venue quantity step."""
        if self.qty_step <= 0:
            return qty
        steps = int(abs(qty) / self.qty_step + 1e-9)
        return round(sign(qty) * steps * self.qty_step, 12)


@dataclass(frozen=True)
class MarketSnapshot:
    symbol: str
    ts: datetime
    mark: float
    oracle: float  # index / oracle price of the underlying equity
    funding_rate: float  # per funding interval; positive => longs pay
    funding_interval_hours: float
    open_interest: float  # base units
    bid: float | None = None
    ask: float | None = None
    # When the oracle last updated. Equity oracles typically hold the last reference
    # price while the underlying market is closed, so a stale oracle means the
    # mark-oracle gap is price discovery, not mispricing.
    oracle_ts: datetime | None = None

    def oracle_age_sec(self) -> float | None:
        return None if self.oracle_ts is None else (self.ts - self.oracle_ts).total_seconds()

    @property
    def funding_apr(self) -> float:
        if self.funding_interval_hours <= 0:
            return 0.0
        return self.funding_rate * (24.0 * 365.0 / self.funding_interval_hours)

    @property
    def basis_bps(self) -> float:
        if self.oracle <= 0:
            return 0.0
        return (self.mark - self.oracle) / self.oracle * 1e4

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "ts": self.ts.isoformat(),
            "mark": self.mark,
            "oracle": self.oracle,
            "funding_rate": self.funding_rate,
            "funding_interval_hours": self.funding_interval_hours,
            "open_interest": self.open_interest,
            "bid": self.bid,
            "ask": self.ask,
            "oracle_ts": self.oracle_ts.isoformat() if self.oracle_ts else None,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "MarketSnapshot":
        return cls(
            symbol=str(d["symbol"]),
            ts=parse_dt(d["ts"]),
            mark=float(d["mark"]),
            oracle=float(d["oracle"]),
            funding_rate=float(d["funding_rate"]),
            funding_interval_hours=float(d["funding_interval_hours"]),
            open_interest=float(d["open_interest"]),
            bid=None if d.get("bid") is None else float(d["bid"]),
            ask=None if d.get("ask") is None else float(d["ask"]),
            oracle_ts=parse_dt(d["oracle_ts"]) if d.get("oracle_ts") else None,
        )


@dataclass(frozen=True)
class Bar:
    """OHLCV bar. ``ts`` is the bar open time (UTC)."""

    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float

    def to_dict(self) -> dict[str, Any]:
        return {"ts": self.ts.isoformat(), "open": self.open, "high": self.high, "low": self.low,
                "close": self.close, "volume": self.volume}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Bar":
        return cls(ts=parse_dt(d["ts"]), open=float(d["open"]), high=float(d["high"]), low=float(d["low"]),
                   close=float(d["close"]), volume=float(d["volume"]))


@dataclass(frozen=True)
class Position:
    symbol: str
    qty: float  # signed
    entry_price: float
    mark: float
    opened_at: datetime | None = None  # venue-reported, if available

    @property
    def notional(self) -> float:
        return abs(self.qty * self.mark)

    @property
    def unrealized_pnl(self) -> float:
        return self.qty * (self.mark - self.entry_price)

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "qty": self.qty,
            "entry_price": self.entry_price,
            "mark": self.mark,
            "opened_at": self.opened_at.isoformat() if self.opened_at else None,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Position":
        return cls(
            symbol=str(d["symbol"]),
            qty=float(d["qty"]),
            entry_price=float(d["entry_price"]),
            mark=float(d["mark"]),
            opened_at=parse_dt(d["opened_at"]) if d.get("opened_at") else None,
        )


@dataclass(frozen=True)
class AccountState:
    ts: datetime
    equity: float  # cash + unrealized PnL
    cash: float
    positions: tuple[Position, ...] = ()

    def position(self, symbol: str) -> Position | None:
        for p in self.positions:
            if p.symbol == symbol and sign(p.qty) != 0:
                return p
        return None

    def qty(self, symbol: str) -> float:
        p = self.position(symbol)
        return p.qty if p else 0.0

    @property
    def gross_notional(self) -> float:
        return sum(p.notional for p in self.positions)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ts": self.ts.isoformat(),
            "equity": self.equity,
            "cash": self.cash,
            "positions": [p.to_dict() for p in self.positions],
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "AccountState":
        return cls(
            ts=parse_dt(d["ts"]),
            equity=float(d["equity"]),
            cash=float(d["cash"]),
            positions=tuple(Position.from_dict(p) for p in d.get("positions", [])),
        )


@dataclass(frozen=True)
class OrderRequest:
    client_order_id: str
    symbol: str
    side: Side
    qty: float  # positive
    order_type: OrderType = OrderType.MARKET
    limit_price: float | None = None
    reduce_only: bool = False

    def __post_init__(self) -> None:
        if self.qty <= 0:
            raise ValueError("order qty must be positive")
        if self.order_type is OrderType.LIMIT and not self.limit_price:
            raise ValueError("limit order requires limit_price")


@dataclass(frozen=True)
class OrderResult:
    client_order_id: str
    status: OrderStatus
    filled_qty: float
    avg_price: float | None
    fee: float
    ts: datetime
    venue_order_id: str | None = None
    message: str = ""
