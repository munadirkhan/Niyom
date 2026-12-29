"""Deterministic synthetic market data for paper runs and tests.

Prices follow a seeded GBM, basis follows a mean-reverting process, and funding
tracks the basis. Daily OHLCV bars are back-filled for ``history_days`` and then
built from the same process. State advances only when the clock advances, so
repeated calls at the same timestamp return identical data.
"""

from __future__ import annotations

import math
import random
import zlib
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from src.adapters.base import BarsProvider, MarketDataAdapter
from src.adapters.types import Bar, Instrument, MarketSnapshot
from src.clock import Clock, SystemClock

DEFAULT_PRICES = {"AAPL": 230.0, "NVDA": 140.0, "TSLA": 350.0, "MSFT": 430.0, "AMZN": 220.0}
BASE_DAILY_VOLUME = 2_000_000.0


def underlying_of(symbol: str) -> str:
    for suffix in ("-PERP", "_PERP", "-USD", "/USD", "PERP"):
        if symbol.upper().endswith(suffix):
            return symbol[: -len(suffix)].upper()
    return symbol.upper()


def _day_start(ts: datetime) -> datetime:
    return datetime(ts.year, ts.month, ts.day, tzinfo=timezone.utc)


@dataclass
class _SymState:
    rng: random.Random
    oracle: float
    basis: float  # fractional premium of mark over oracle
    oi: float
    ts: datetime
    bars: list[Bar] = field(default_factory=list)
    funding_override: float | None = None
    basis_override: float | None = None


class MockMarketDataAdapter(MarketDataAdapter, BarsProvider):
    name = "mock"

    def __init__(self, options: dict[str, Any] | None = None, clock: Clock | None = None) -> None:
        opts = options or {}
        self.clock = clock or SystemClock()
        self.seed = int(opts.get("seed", 7))
        self.annual_vol = float(opts.get("annual_vol", 0.45))
        self.funding_interval_hours = float(opts.get("funding_interval_hours", 1.0))
        self.qty_step = float(opts.get("qty_step", 0.001))
        self.history_days = int(opts.get("history_days", 60))
        self._state: dict[str, _SymState] = {}

    # -- test hooks -------------------------------------------------------
    def set_funding_override(self, symbol: str, rate: float | None) -> None:
        self._get(symbol).funding_override = rate

    def set_basis_override(self, symbol: str, basis: float | None) -> None:
        """Pin mark/oracle - 1 (e.g. -0.002 = mark 20 bps below oracle)."""
        self._get(symbol).basis_override = basis

    def set_oracle(self, symbol: str, price: float) -> None:
        self._get(symbol).oracle = price

    def set_bars(self, symbol: str, bars: list[Bar]) -> None:
        st = self._get(symbol)
        st.bars = list(bars)
        if bars:
            st.oracle = bars[-1].close

    # -- interface --------------------------------------------------------
    def instruments(self, symbols: Iterable[str]) -> dict[str, Instrument]:
        return {
            s: Instrument(symbol=s, underlying=underlying_of(s), qty_step=self.qty_step, min_qty=self.qty_step,
                          funding_interval_hours=self.funding_interval_hours)
            for s in symbols
        }

    def snapshot(self, symbol: str) -> MarketSnapshot:
        st = self._get(symbol)
        self._advance(st, self.clock.now())
        basis = st.basis if st.basis_override is None else st.basis_override
        mark = st.oracle * (1.0 + basis)
        if st.funding_override is not None:
            funding = st.funding_override
        else:
            # Funding per interval roughly tracks the premium, clipped like most venues.
            funding = max(-0.001, min(0.001, basis * 0.05 + st.rng.gauss(0, 0.00002)))
        spread = mark * 0.0002
        return MarketSnapshot(
            symbol=symbol, ts=st.ts, mark=round(mark, 4), oracle=round(st.oracle, 4), funding_rate=funding,
            funding_interval_hours=self.funding_interval_hours, open_interest=round(st.oi, 3),
            bid=round(mark - spread / 2, 4), ask=round(mark + spread / 2, 4), oracle_ts=st.ts,
        )

    def daily_bars(self, instrument: Instrument, lookback_days: int) -> list[Bar]:
        st = self._get(instrument.symbol)
        self._advance(st, self.clock.now())
        return st.bars[-lookback_days:]

    # -- internals --------------------------------------------------------
    def _get(self, symbol: str) -> _SymState:
        if symbol not in self._state:
            rng = random.Random(self.seed ^ zlib.crc32(symbol.encode()))
            base = DEFAULT_PRICES.get(underlying_of(symbol), 100.0)
            now = self.clock.now()
            st = _SymState(rng=rng, oracle=base, basis=0.0, oi=50_000.0, ts=now)
            st.bars = self._backfill(rng, base, now)
            self._state[symbol] = st
        return self._state[symbol]

    def _backfill(self, rng: random.Random, last_close: float, now: datetime) -> list[Bar]:
        """Synthetic history ending at ``last_close``; today's bar opens at last_close."""
        sigma_d = self.annual_vol / math.sqrt(252)
        closes = [last_close]
        for _ in range(self.history_days - 1):
            closes.append(closes[-1] / math.exp(sigma_d * rng.gauss(0, 1)))
        closes.reverse()
        today = _day_start(now)
        bars = []
        prev = closes[0]
        for i, c in enumerate(closes):
            day = today - timedelta(days=self.history_days - 1 - i)
            o = prev * math.exp(0.2 * sigma_d * rng.gauss(0, 1))
            hi = max(o, c) * (1 + abs(rng.gauss(0, sigma_d / 2)))
            lo = min(o, c) * (1 - abs(rng.gauss(0, sigma_d / 2)))
            vol = BASE_DAILY_VOLUME * math.exp(rng.gauss(0, 0.25))
            if i == len(closes) - 1:  # today: just opened
                o = hi = lo = c
                vol = 0.0
            bars.append(Bar(day, o, hi, lo, c, vol))
            prev = c
        return bars

    def _advance(self, st: _SymState, now: datetime) -> None:
        dt_h = (now - st.ts).total_seconds() / 3600.0
        if dt_h <= 0:
            return
        sigma_h = self.annual_vol / math.sqrt(24 * 365)
        z = st.rng.gauss(0, 1)
        st.oracle *= math.exp(-0.5 * sigma_h**2 * dt_h + sigma_h * math.sqrt(dt_h) * z)
        k = math.log(2) / 6.0  # OU basis: ~6h half-life, ~15bps noise per sqrt(hour)
        st.basis += -k * st.basis * dt_h + 0.0015 * math.sqrt(dt_h) * st.rng.gauss(0, 1)
        st.basis = max(-0.05, min(0.05, st.basis))
        st.oi *= math.exp(0.02 * math.sqrt(dt_h) * st.rng.gauss(0, 1))
        self._update_bar(st, now, dt_h)
        st.ts = now

    def _update_bar(self, st: _SymState, now: datetime, dt_h: float) -> None:
        day = _day_start(now)
        px = st.oracle
        add_vol = BASE_DAILY_VOLUME * min(dt_h, 24.0) / 24.0 * math.exp(st.rng.gauss(0, 0.3))
        last = st.bars[-1] if st.bars else None
        if last is None or last.ts < day:
            # new day(s): open a fresh bar at the previous close
            o = last.close if last else px
            st.bars.append(Bar(day, o, max(o, px), min(o, px), px, add_vol))
            del st.bars[: max(0, len(st.bars) - 400)]
        else:
            st.bars[-1] = Bar(last.ts, last.open, max(last.high, px), min(last.low, px), px, last.volume + add_vol)
