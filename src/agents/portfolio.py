"""Portfolio agent: combines Sentiment + Flow (``combine.py``) into a direction and
conviction per symbol, then proposes the position delta toward the kernel's
conviction-based size. The kernel re-derives and enforces that size independently,
so this agent cannot oversize even if it is wrong.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta

from src.adapters.types import AccountState, Instrument, MarketSnapshot, sign
from src.agents.base import Agent
from src.agents.combine import CombineParams, Combination, combine
from src.bus.bus import MessageBus
from src.bus.messages import FlowSignal, Message, MsgType, RiskDecisionMsg, SentimentSignal, TradeProposal
from src.clock import Clock, parse_dt
from src.config import PortfolioConfig
from src.risk.controls import SymbolControl, effective
from src.risk.limits import RiskLimits


class PortfolioAgent(Agent):
    name = "portfolio"

    def __init__(self, bus: MessageBus, clock: Clock, instruments: Mapping[str, Instrument],
                 config: PortfolioConfig, limits: RiskLimits, flow_max_age: timedelta = timedelta(minutes=10),
                 controls_provider: Callable[[], Mapping[str, SymbolControl]] | None = None) -> None:
        super().__init__(bus, clock)
        self.instruments = instruments
        self.cfg = config
        self.limits = limits
        self.combine_params = CombineParams(w_sentiment=config.w_sentiment, w_flow=config.w_flow,
                                            extreme_funding_apr=limits.extreme_funding_apr)
        self.flow_max_age = flow_max_age
        self.controls_provider = controls_provider
        self.sentiment: dict[str, SentimentSignal] = {}
        self.flow: dict[str, FlowSignal] = {}
        self.marks: dict[str, MarketSnapshot] = {}
        self.account: AccountState | None = None
        self.last: dict[str, Combination] = {}
        self._pending: dict[str, tuple[str, int]] = {}
        self._backoff: dict[tuple[str, int], datetime] = {}
        bus.subscribe(MsgType.SENTIMENT_SIGNAL, lambda m: self.sentiment.__setitem__(m.payload["symbol"], m.parse()))
        bus.subscribe(MsgType.FLOW_SIGNAL, lambda m: self.flow.__setitem__(m.payload["symbol"], m.parse()))
        bus.subscribe(MsgType.MARKET_SNAPSHOT, lambda m: self.marks.__setitem__(m.payload["symbol"], m.parse()))
        bus.subscribe(MsgType.ACCOUNT_SNAPSHOT, self._on_account)
        bus.subscribe(MsgType.RISK_DECISION, self._on_decision)

    def _on_account(self, msg: Message) -> None:
        self.account = msg.parse()

    def _on_decision(self, msg: Message) -> None:
        d: RiskDecisionMsg = msg.parse()
        key = self._pending.pop(d.proposal_id, None)
        if key and d.verdict == "veto":
            self._backoff[key] = self.clock.now() + timedelta(seconds=self.cfg.veto_backoff_sec)

    def evaluate(self, symbol: str, now: datetime) -> tuple[Combination, int]:
        s = self.sentiment.get(symbol)
        if s and parse_dt(s.expires_at) <= now:
            s = None
        f = self.flow.get(symbol)
        if f and now - parse_dt(f.as_of) > self.flow_max_age:
            f = None
        c = combine(s.bias if s else None, s.crowded_score if s else 0.0, f.bias if f else None,
                    f.funding_apr if f else 0.0, f.anomaly_severity if f else 0.0, self.combine_params)
        horizon = min(s.horizon_days if s else 7, f.horizon_days if f else 7)
        self.last[symbol] = c
        return c, horizon

    def rebalance(self) -> list[TradeProposal]:
        now = self.clock.now()
        acct = self.account
        if acct is None or acct.equity <= 0:
            return []
        out = []
        controls = self.controls_provider() if self.controls_provider else {}
        for symbol in self.instruments:
            snap = self.marks.get(symbol)
            if snap is None or snap.mark <= 0:
                continue
            cur = acct.qty(symbol)
            c, horizon = self.evaluate(symbol, now)
            control = effective(controls, symbol)

            holding_band = (sign(cur) != 0 and c.direction == sign(cur)
                            and self.cfg.exit_conviction <= c.conviction < self.limits.min_conviction)
            if holding_band:
                continue  # optional hysteresis (off by default: exit_conviction == min_conviction)
            target_qty = c.direction * self.limits.size_pct(c.conviction, control) * acct.equity / snap.mark
            if control.paused:  # desk pause: never open or add; reductions/exits still flow (kernel agrees)
                if sign(cur) == 0 or (sign(target_qty) == sign(cur) and abs(target_qty) >= abs(cur)):
                    continue
                if sign(target_qty) == -sign(cur):
                    target_qty = 0.0  # no flip while paused: exit only
            delta = target_qty - cur
            if sign(delta) == 0:
                continue
            full_exit = sign(target_qty) == 0 and sign(cur) != 0
            if not full_exit and abs(delta) * snap.mark < self.cfg.rebalance_band_pct * acct.equity:
                continue
            key = (symbol, sign(delta))
            until = self._backoff.get(key)
            if until and now < until and not full_exit:
                continue

            reducing = sign(cur) != 0 and sign(delta) == -sign(cur) and abs(delta) <= abs(cur)
            prop = TradeProposal(
                proposal_id=uuid.uuid4().hex, symbol=symbol, delta_qty=round(delta, 12), current_qty=cur,
                target_qty=round(target_qty, 12), mark=snap.mark, kind="rebalance",
                reason=f"{c.reason} dir={c.direction:+d} conv={c.conviction:.3f} combined={c.combined:+.3f}",
                score=c.combined, horizon_days=horizon, reduce_only=reducing, direction=c.direction,
                conviction=c.conviction, details={"agreement": c.agreement, **c.factors},
            )
            self._pending[prop.proposal_id] = key
            self.emit(prop)
            out.append(prop)
        return out
