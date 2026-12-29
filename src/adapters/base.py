"""Abstract adapter interfaces.

The public tree contains ONLY these interfaces plus simulation implementations
(mock market data, paper execution). Concrete venue integrations live outside the
public tree (e.g. in the git-ignored ``private/`` package) and are loaded by dotted
path at runtime (see ``src.adapters.registry``).

Contract for implementers
-------------------------
* Never place an order from anywhere except ``ExecutionAdapter.submit_order``.
  The system calls it only from the Execution agent, after the risk kernel and
  kill-switch checks.
* ``submit_order`` must be idempotent on ``client_order_id``. If the venue
  supports client IDs, pass it through; otherwise dedupe locally.
* Return timezone-aware UTC datetimes and signed quantities (see ``types.py``).
* Raise exceptions for transport failures. Return ``OrderStatus.REJECTED`` for
  venue rejections.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable

from src.adapters.types import AccountState, Bar, Instrument, MarketSnapshot, OrderRequest, OrderResult


class MarketDataAdapter(ABC):
    """Read-only market data: marks, oracle/index prices, funding, open interest."""

    name: str = "market_data"

    @abstractmethod
    def instruments(self, symbols: Iterable[str]) -> dict[str, Instrument]:
        """Return instrument metadata for the requested symbols."""

    @abstractmethod
    def snapshot(self, symbol: str) -> MarketSnapshot:
        """Return the latest snapshot for one symbol."""

    def snapshots(self, symbols: Iterable[str]) -> dict[str, MarketSnapshot]:
        """Batch fetch. Override if the venue supports a bulk endpoint."""
        return {s: self.snapshot(s) for s in symbols}

    def close(self) -> None:  # pragma: no cover - optional hook
        """Release network resources."""


class BarsProvider(ABC):
    """Daily OHLCV history used by the Flow agent (momentum, volume, anomaly rules).

    The source can be the venue's perp bars or the underlying equity's bars. The
    underlying's volume is the better attention proxy, so an underlying feed is a
    reasonable choice. A market-data adapter may implement this too.
    """

    name: str = "bars"

    @abstractmethod
    def daily_bars(self, instrument: Instrument, lookback_days: int) -> list[Bar]:
        """Return up to ``lookback_days`` completed-or-current daily bars, oldest first."""


class ExecutionAdapter(ABC):
    """Account state and order placement for one venue/account."""

    name: str = "execution"

    @property
    @abstractmethod
    def is_paper(self) -> bool:
        """True if orders are simulated. Live adapters MUST return False."""

    @abstractmethod
    def account(self) -> AccountState:
        """Return equity, cash and open positions."""

    @abstractmethod
    def submit_order(self, request: OrderRequest) -> OrderResult:
        """Submit one order. Must be idempotent on ``request.client_order_id``."""

    @abstractmethod
    def cancel_all(self, symbol: str | None = None) -> None:
        """Cancel resting orders (all symbols if ``symbol`` is None)."""

    def close(self) -> None:  # pragma: no cover - optional hook
        """Release network resources."""
