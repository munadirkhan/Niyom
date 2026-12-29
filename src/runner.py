"""Persistent runner: wires adapters, bus, agents and the risk kernel, then ticks.

Usage:
    python -m src.runner                 # run forever (Ctrl+C to stop)
    python -m src.runner --ticks 5       # run 5 ticks then exit
    python -m src.runner --once          # single tick
    python -m src.runner --sim-ticks 500 --sim-step 3600   # fast offline simulation (SimClock)

Tick order (deterministic):
    1. Execution.sync          -> ACCOUNT_SNAPSHOT  (risk gate / portfolio state)
    2. daily bars (if due)     -> MARKET_BARS       -> Flow (momentum, volume, anomaly)
       market data snapshots   -> MARKET_SNAPSHOT   -> Flow -> FLOW_SIGNAL
    3. Sentiment (if due)      -> SENTIMENT_SIGNAL
    4. RiskGate.enforce        -> force-flatten proposals (max hold / daily stop)
       DeskProcessor.process   -> queued desk flattens as reduce-only proposals
    5. Portfolio.rebalance     -> TRADE_PROPOSAL -> RISK_DECISION -> ORDER_INTENT -> Execution
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import time
from datetime import timedelta
from typing import Any

from src.adapters.base import BarsProvider, ExecutionAdapter, MarketDataAdapter
from src.adapters.registry import build_bars_provider, build_execution, build_market_data
from src.agents.anomaly import AnomalyParams
from src.agents.execution import ExecutionAgent
from src.agents.flow import FlowAgent, FlowParams
from src.agents.portfolio import PortfolioAgent
from src.agents.risk_gate import RiskGateAgent
from src.agents.sentiment import (
    HeadlineScorer,
    HeadlineSource,
    LexiconScorer,
    MockHeadlineSource,
    RedditSearchSource,
    SentimentAgent,
    VaderScorer,
    XRecentSearchSource,
    YahooFinanceRSSSource,
)
from src.bus.bus import MessageBus
from src.bus.messages import MarketBars, Message, MsgType, SystemEvent
from src.clock import Clock, SimClock, SystemClock
from src.config import ConfigError, Settings
from src.db.store import Store
from src.desk.processor import DeskProcessor
from src.killswitch import KillSwitch
from src.risk.kernel import RiskKernel

log = logging.getLogger("runner")


def build_headline_sources(settings: Settings, clock: Clock) -> list[HeadlineSource]:
    """Sources with missing credentials are still built: they report themselves *missing*
    on every run (logged + listed in each SentimentSignal) instead of silently vanishing."""
    sc = settings.sentiment
    out: list[HeadlineSource] = []
    for name in sc.sources:
        if name == "mock":
            out.append(MockHeadlineSource(clock))
        elif name == "yahoo":
            out.append(YahooFinanceRSSSource(timeout=sc.http_timeout_sec))
        elif name == "x":
            if not sc.x_bearer_token:
                log.warning("sentiment source 'x' has no X_BEARER_TOKEN: it will be reported missing")
            out.append(XRecentSearchSource(sc.x_bearer_token, timeout=sc.http_timeout_sec, accounts=sc.x_accounts))
        elif name == "reddit":
            if not (sc.reddit_client_id and sc.reddit_client_secret):
                log.warning("sentiment source 'reddit' has no credentials: it will be reported missing")
            out.append(RedditSearchSource(sc.reddit_client_id, sc.reddit_client_secret, sc.reddit_subreddits,
                                          user_agent=sc.reddit_user_agent, timeout=sc.http_timeout_sec))
        else:
            raise ConfigError(f"unknown sentiment source {name!r} (expected mock, yahoo, x, reddit)")
    if settings.mode == "live" and any(isinstance(s, MockHeadlineSource) for s in out):
        raise ConfigError("SENTIMENT_SOURCES=mock is not allowed in live mode")
    return out


def build_scorer(settings: Settings) -> HeadlineScorer:
    if settings.sentiment.scorer == "lexicon":
        return LexiconScorer()
    return VaderScorer(finance_terms=settings.sentiment.vader_finance_terms)


class TradingSystem:
    def __init__(
        self,
        settings: Settings,
        *,
        clock: Clock | None = None,
        store: Store | None = None,
        market_data: MarketDataAdapter | None = None,
        execution: ExecutionAdapter | None = None,
        headline_sources: list[HeadlineSource] | None = None,
        bars_provider: BarsProvider | None = None,
    ) -> None:
        self.settings = settings
        self.clock = clock or SystemClock()
        self.store = store or Store(settings.db_path)
        self.market_data = market_data or build_market_data(
            settings.market_data_adapter, settings.market_data_options, self.clock)
        self.execution_adapter = execution or build_execution(
            mode=settings.mode, path=settings.execution_adapter or None, options=settings.execution_options,
            clock=self.clock, market_data=self.market_data, paper_starting_equity=settings.paper_starting_equity,
            paper_fee_bps=settings.paper_fee_bps, paper_slippage_bps=settings.paper_slippage_bps)
        if settings.mode == "paper" and not self.execution_adapter.is_paper:
            raise ConfigError("paper mode requires a paper execution adapter")
        self.bars_provider = bars_provider or build_bars_provider(
            settings.bars.provider or None, settings.market_data_options, self.clock, self.market_data)
        if self.bars_provider is None:
            log.warning("no BarsProvider: Flow agent runs without momentum/volume/anomaly inputs")
        self._bars_fetched_at: dict[str, Any] = {}

        self.instruments = self.market_data.instruments(settings.symbols)
        missing = set(settings.symbols) - set(self.instruments)
        if missing:
            raise ConfigError(f"market data adapter has no instrument metadata for {sorted(missing)}")

        self.bus = MessageBus(store=self.store)
        self.kill_switch = KillSwitch(settings.kill_switch_file, settings.kill_switch_env)
        self.kernel = RiskKernel(settings.risk)

        # Execution first so it is subscribed before anything can emit intents.
        self.execution = ExecutionAgent(self.bus, self.clock, self.execution_adapter, self.store, self.kill_switch,
                                        settings.mode, settings.max_intent_age_sec)
        self.risk_gate = RiskGateAgent(self.bus, self.clock, self.kernel, self.store, self.instruments)
        self.flow = FlowAgent(self.bus, self.clock, FlowParams(extreme_funding_apr=settings.risk.extreme_funding_apr),
                              AnomalyParams(use_iforest=settings.bars.use_iforest))
        self.portfolio = PortfolioAgent(self.bus, self.clock, self.instruments, settings.portfolio, settings.risk,
                                        flow_max_age=timedelta(seconds=max(600.0, 3 * settings.tick_interval_sec)),
                                        controls_provider=self.store.symbol_controls)
        # Desk Bot commands (queued flattens) enter here as reduce-only proposals -> risk gate -> kernel.
        self.desk = DeskProcessor(self.bus, self.clock, self.store, self.risk_gate)
        sources = headline_sources if headline_sources is not None else build_headline_sources(settings, self.clock)
        self.sentiment = SentimentAgent(self.bus, self.clock, sources, self.instruments, settings.sentiment,
                                        scorer=build_scorer(settings))

        self.run_id = self.store.start_run(
            mode=settings.mode, market_data=type(self.market_data).__name__,
            execution=type(self.execution_adapter).__name__, config=settings.redacted(), ts=self.clock.now())
        self.ticks = 0
        self.consecutive_errors = 0
        self._stop = False

    def _system_event(self, level: str, event: str, **detail: Any) -> None:
        self.bus.publish(Message.of(SystemEvent(level=level, event=event, detail=detail), source="runner",
                                    ts=self.clock.now()))

    def refresh_bars(self) -> None:
        if self.bars_provider is None:
            return
        now = self.clock.now()
        for symbol, inst in self.instruments.items():
            last = self._bars_fetched_at.get(symbol)
            if last is not None and (now - last).total_seconds() < self.settings.bars.refresh_sec:
                continue
            try:
                bars = self.bars_provider.daily_bars(inst, self.settings.bars.lookback_days)
            except Exception as exc:
                self._system_event("warning", "bars_failed", symbol=symbol, error=repr(exc)[:300])
                continue
            self._bars_fetched_at[symbol] = now
            self.bus.publish(Message.of(MarketBars(symbol=symbol, interval="1d", source=self.bars_provider.name,
                                                   bars=[b.to_dict() for b in bars]),
                                        source="market_data", ts=now))

    def tick(self) -> None:
        self.ticks += 1
        self.execution.sync()
        self.refresh_bars()
        for symbol in self.settings.symbols:
            try:
                snap = self.market_data.snapshot(symbol)
            except Exception as exc:
                self._system_event("warning", "market_data_failed", symbol=symbol, error=repr(exc)[:300])
                continue
            self.bus.publish(Message.create(MsgType.MARKET_SNAPSHOT, snap.to_dict(), source="market_data",
                                            ts=self.clock.now()))
        self.sentiment.maybe_run()
        self.risk_gate.enforce()
        self.desk.process()
        self.portfolio.rebalance()
        self.store.heartbeat(self.run_id, self.clock.now())

    def safe_tick(self) -> bool:
        try:
            self.tick()
            self.consecutive_errors = 0
            return True
        except Exception as exc:
            self.consecutive_errors += 1
            log.exception("tick %d failed (%d consecutive)", self.ticks, self.consecutive_errors)
            self.store.log_event("error", "tick_failed", {"error": repr(exc)[:500], "tick": self.ticks},
                                 ts=self.clock.now())
            return False

    def stop(self, *_: Any) -> None:
        self._stop = True

    def run(self, max_ticks: int | None = None, interval_sec: float | None = None,
            sim_step_sec: float | None = None) -> int:
        """Run until stopped. With ``sim_step_sec`` the SimClock is advanced instead of sleeping."""
        interval = self.settings.tick_interval_sec if interval_sec is None else interval_sec
        status, code = "stopped", 0
        try:
            while not self._stop and (max_ticks is None or self.ticks < max_ticks):
                started = time.monotonic()
                self.safe_tick()
                if self.consecutive_errors >= self.settings.max_consecutive_errors:
                    log.critical("too many consecutive errors; halting")
                    status, code = "halted_errors", 2
                    break
                if sim_step_sec is not None and isinstance(self.clock, SimClock):
                    self.clock.advance(sim_step_sec)
                elif max_ticks is None or self.ticks < max_ticks:
                    self._sleep(max(0.0, interval - (time.monotonic() - started)))
        finally:
            self.store.end_run(self.run_id, status, self.clock.now())
        return code

    def _sleep(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while not self._stop and time.monotonic() < end:
            time.sleep(min(0.5, end - time.monotonic()))

    def close(self) -> None:
        for obj in (self.market_data, self.execution_adapter):
            try:
                obj.close()
            except Exception:  # pragma: no cover
                log.exception("close failed")
        self.store.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Niyom trading runner")
    ap.add_argument("--ticks", type=int, default=None, help="stop after N ticks")
    ap.add_argument("--once", action="store_true", help="run a single tick")
    ap.add_argument("--interval", type=float, default=None, help="override TICK_INTERVAL_SEC")
    ap.add_argument("--sim-ticks", type=int, default=None, help="offline simulation: N ticks on a SimClock")
    ap.add_argument("--sim-step", type=float, default=3600.0, help="simulated seconds per tick (with --sim-ticks)")
    ap.add_argument("--env-file", default=".env")
    args = ap.parse_args(argv)

    try:
        settings = Settings.from_env(dotenv_path=args.env_file)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")

    clock: Clock = SystemClock()
    if args.sim_ticks is not None:
        if settings.mode != "paper":
            print("--sim-ticks is only allowed in paper mode", file=sys.stderr)
            return 2
        clock = SimClock()

    try:
        system = TradingSystem(settings, clock=clock)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2

    signal.signal(signal.SIGINT, system.stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, system.stop)
    log.info("run %s started: mode=%s symbols=%s md=%s exec=%s", system.run_id, settings.mode,
             ",".join(settings.symbols), type(system.market_data).__name__, type(system.execution_adapter).__name__)
    try:
        if args.sim_ticks is not None:
            code = system.run(max_ticks=args.sim_ticks, sim_step_sec=args.sim_step)
        else:
            code = system.run(max_ticks=1 if args.once else args.ticks, interval_sec=args.interval)
    finally:
        acct = system.execution_adapter.account()
        log.info("run %s finished after %d ticks: equity=%.2f positions=%d", system.run_id, system.ticks,
                 acct.equity, len(acct.positions))
        system.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
