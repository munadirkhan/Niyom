"""Load adapters by dotted path so concrete venue code never has to live in this repo.

Factory convention
------------------
``MARKET_DATA_ADAPTER=package.module:Factory`` is called as::

    Factory(options=<dict>, clock=<Clock>)

``EXECUTION_ADAPTER=package.module:Factory`` is called as::

    Factory(options=<dict>, clock=<Clock>, market_data=<MarketDataAdapter>)

``options`` holds every env var with prefix ``MARKET_DATA_OPT_`` / ``EXECUTION_OPT_``,
with the prefix removed and the rest lowercased. For example,
``EXECUTION_OPT_API_KEY=...`` becomes ``options["api_key"]``. Private adapters
can therefore define any settings they need without the public code knowing them.
"""

from __future__ import annotations

import importlib
from typing import Any

from src.adapters.base import BarsProvider, ExecutionAdapter, MarketDataAdapter
from src.adapters.paper import PaperExecutionAdapter
from src.clock import Clock


class AdapterConfigError(RuntimeError):
    pass


def load_object(path: str) -> Any:
    if ":" not in path:
        raise AdapterConfigError(f"adapter path must look like 'package.module:Name', got {path!r}")
    module_name, attr = path.split(":", 1)
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        raise AdapterConfigError(f"cannot import adapter module {module_name!r}: {exc}") from exc
    try:
        return getattr(module, attr)
    except AttributeError as exc:
        raise AdapterConfigError(f"module {module_name!r} has no attribute {attr!r}") from exc


def build_market_data(path: str, options: dict[str, Any], clock: Clock) -> MarketDataAdapter:
    adapter = load_object(path)(options=options, clock=clock)
    if not isinstance(adapter, MarketDataAdapter):
        raise AdapterConfigError(f"{path} did not produce a MarketDataAdapter")
    return adapter


def build_bars_provider(path: str | None, options: dict[str, Any], clock: Clock,
                        market_data: MarketDataAdapter) -> BarsProvider | None:
    """BARS_PROVIDER if set, else the market-data adapter itself if it provides bars, else None."""
    if not path:
        return market_data if isinstance(market_data, BarsProvider) else None
    provider = load_object(path)(options=options, clock=clock)
    if not isinstance(provider, BarsProvider):
        raise AdapterConfigError(f"{path} did not produce a BarsProvider")
    return provider


def build_execution(
    *,
    mode: str,
    path: str | None,
    options: dict[str, Any],
    clock: Clock,
    market_data: MarketDataAdapter,
    paper_starting_equity: float,
    paper_fee_bps: float,
    paper_slippage_bps: float,
) -> ExecutionAdapter:
    if mode == "paper":
        # Paper mode never loads a live execution adapter, whatever the config says.
        return PaperExecutionAdapter(
            market_data,
            clock=clock,
            starting_equity=paper_starting_equity,
            fee_bps=paper_fee_bps,
            slippage_bps=paper_slippage_bps,
        )
    if mode != "live":
        raise AdapterConfigError(f"unknown TRADING_MODE {mode!r}")
    if not path:
        raise AdapterConfigError("TRADING_MODE=live requires EXECUTION_ADAPTER")
    adapter = load_object(path)(options=options, clock=clock, market_data=market_data)
    if not isinstance(adapter, ExecutionAdapter):
        raise AdapterConfigError(f"{path} did not produce an ExecutionAdapter")
    if adapter.is_paper:
        raise AdapterConfigError("TRADING_MODE=live but the execution adapter reports is_paper=True")
    return adapter
