"""Daily bars for the *underlying equity* via yfinance (optional dependency).

    pip install -e ".[yfinance]"
    BARS_PROVIDER=src.adapters.yfinance_bars:YFinanceBarsProvider

This is a public market-data library, not a trading venue. Underlying-equity
volume is the attention proxy the Flow agent wants (abnormal volume, gaps).
"""

from __future__ import annotations

from typing import Any

from src.adapters.base import BarsProvider
from src.adapters.types import Bar, Instrument
from src.clock import Clock, SystemClock, ensure_utc


class YFinanceBarsProvider(BarsProvider):
    name = "yfinance"

    def __init__(self, options: dict[str, Any] | None = None, clock: Clock | None = None, **_: Any) -> None:
        try:
            import yfinance  # noqa: F401
        except ImportError as exc:  # pragma: no cover - depends on environment
            raise RuntimeError("yfinance is not installed: pip install -e \".[yfinance]\"") from exc
        self.clock = clock or SystemClock()
        self.options = options or {}

    def daily_bars(self, instrument: Instrument, lookback_days: int) -> list[Bar]:  # pragma: no cover - network
        import yfinance as yf

        period_days = max(lookback_days + 10, 30)
        df = yf.Ticker(instrument.underlying).history(period=f"{period_days}d", interval="1d", auto_adjust=False)
        bars = []
        for ts, row in df.iterrows():
            bars.append(Bar(ts=ensure_utc(ts.to_pydatetime()), open=float(row["Open"]), high=float(row["High"]),
                            low=float(row["Low"]), close=float(row["Close"]), volume=float(row["Volume"])))
        return bars[-lookback_days:]
