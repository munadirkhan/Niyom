from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.adapters.types import AccountState, Instrument, MarketSnapshot, Position  # noqa: E402
from src.risk.kernel import RiskContext  # noqa: E402

NOW = datetime(2026, 3, 2, 15, 0, tzinfo=timezone.utc)


def snap(symbol: str = "AAPL-PERP", mark: float = 100.0, oracle: float | None = None, funding_rate: float = 0.0,
         ts: datetime = NOW, interval_h: float = 1.0) -> MarketSnapshot:
    return MarketSnapshot(symbol=symbol, ts=ts, mark=mark, oracle=mark if oracle is None else oracle,
                          funding_rate=funding_rate, funding_interval_hours=interval_h, open_interest=1e5)


def inst(symbol: str = "AAPL-PERP", step: float = 0.001) -> Instrument:
    return Instrument(symbol=symbol, underlying=symbol.split("-")[0], qty_step=step, min_qty=step)


def ctx(*, equity: float = 100_000.0, positions: dict[str, float] | None = None, marks: dict[str, float] | None = None,
        day_start: float | None = None, opened_at: dict[str, datetime] | None = None,
        forced_exit: dict[str, datetime] | None = None, snaps: dict[str, MarketSnapshot] | None = None,
        now: datetime = NOW) -> RiskContext:
    positions = positions or {}
    marks = marks or {}
    symbols = set(positions) | set(marks) | set(snaps or {}) | {"AAPL-PERP"}
    market = {s: snap(s, marks.get(s, 100.0)) for s in symbols}
    market.update(snaps or {})
    pos = tuple(Position(symbol=s, qty=q, entry_price=market[s].mark, mark=market[s].mark)
                for s, q in positions.items() if q)
    if opened_at is None:
        opened_at = {s: now - timedelta(hours=1) for s in positions}
    return RiskContext(
        now=now,
        account=AccountState(ts=now, equity=equity, cash=equity, positions=pos),
        day_start_equity=equity if day_start is None else day_start,
        market=market,
        instruments={s: inst(s) for s in symbols},
        position_opened_at=opened_at,
        last_forced_exit_at=forced_exit or {},
    )


@pytest.fixture
def tmp_db(tmp_path: Path) -> Path:
    return tmp_path / "test.db"
