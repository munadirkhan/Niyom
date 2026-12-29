"""Risk gate: the bus-facing wrapper around the pure RiskKernel.

* Every TradeProposal gets exactly one RiskDecision, persisted to ``decisions``.
* Only approved or resized decisions produce an OrderIntent. The Execution agent
  accepts intents from this agent only.
* ``enforce()`` turns max-hold and daily-stop violations into force-flatten
  proposals, which go through the same kernel path (reduce-only).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping

from src.adapters.types import AccountState, Instrument, MarketSnapshot, Side, sign
from src.agents.base import Agent
from src.bus.bus import MessageBus
from src.bus.messages import Message, MsgType, OrderIntent, RiskDecisionMsg, TradeProposal
from src.clock import Clock
from src.db.store import Store
from src.risk.kernel import RiskContext, RiskKernel, RiskResult, Verdict


class RiskGateAgent(Agent):
    name = "risk"

    def __init__(self, bus: MessageBus, clock: Clock, kernel: RiskKernel, store: Store,
                 instruments: Mapping[str, Instrument]) -> None:
        super().__init__(bus, clock)
        self.kernel = kernel
        self.store = store
        self.instruments = instruments
        self.account: AccountState | None = None
        self.market: dict[str, MarketSnapshot] = {}
        self.day_start_equity: float | None = None
        self._day: str | None = None
        bus.subscribe(MsgType.ACCOUNT_SNAPSHOT, self._on_account)
        bus.subscribe(MsgType.MARKET_SNAPSHOT, lambda m: self.market.__setitem__(m.payload["symbol"], m.parse()))
        bus.subscribe(MsgType.TRADE_PROPOSAL, self.on_proposal)

    # -- state ------------------------------------------------------------
    def _on_account(self, msg: Message) -> None:
        acct: AccountState = msg.parse()
        self.account = acct
        day = acct.ts.date().isoformat()  # UTC day
        if day != self._day or self.day_start_equity is None:
            self._day = day
            self.day_start_equity = self.store.get_or_create_day_start_equity(day, acct.equity)

    def context(self) -> RiskContext | None:
        if self.account is None or self.day_start_equity is None:
            return None
        states = self.store.all_position_states()
        return RiskContext(
            now=self.clock.now(),
            account=self.account,
            day_start_equity=self.day_start_equity,
            market=dict(self.market),
            instruments=self.instruments,
            position_opened_at={s: st.opened_at for s, st in states.items() if st.side != 0 and st.opened_at},
            last_forced_exit_at={s: st.last_forced_exit_at for s, st in states.items() if st.last_forced_exit_at},
            symbol_controls=self.store.symbol_controls(),  # desk pause / tighten-only limits
        )

    # -- proposals --------------------------------------------------------
    def on_proposal(self, msg: Message) -> None:
        prop: TradeProposal = msg.parse()
        ctx = self.context()
        if ctx is None:
            res = RiskResult(Verdict.VETO, prop.symbol, prop.delta_qty, 0.0, ("no_account_state",), {})
        else:
            res = self.kernel.evaluate(prop.symbol, prop.delta_qty, ctx, reduce_only=prop.reduce_only,
                                       conviction=prop.conviction)

        decision = Message.of(
            RiskDecisionMsg(proposal_id=prop.proposal_id, symbol=prop.symbol, verdict=res.verdict.value,
                            requested_qty=res.requested_qty, approved_qty=res.approved_qty,
                            reasons=list(res.reasons), metrics=res.metrics),
            source=self.name, ts=self.clock.now(), correlation_id=prop.proposal_id,
        )
        self.store.log_decision(
            decision_id=decision.id, ts=self.clock.now(), proposal_id=prop.proposal_id, symbol=prop.symbol,
            kind=prop.kind, verdict=res.verdict.value, requested_qty=res.requested_qty,
            approved_qty=res.approved_qty, mark=res.metrics.get("mark"), reasons=list(res.reasons),
            metrics=res.metrics,
        )
        self.bus.publish(decision)
        if not res.approved:
            return

        cur = self.account.qty(prop.symbol) if self.account else 0.0
        pure_close = sign(cur) != 0 and sign(res.approved_qty) == -sign(cur) and abs(res.approved_qty) <= abs(cur)
        self.emit(
            OrderIntent(intent_id=uuid.uuid4().hex, proposal_id=prop.proposal_id, decision_id=decision.id,
                        symbol=prop.symbol, side=Side.from_qty(res.approved_qty).value, qty=abs(res.approved_qty),
                        reduce_only=prop.reduce_only or pure_close, kind=prop.kind,
                        created_at=self.clock.now().isoformat()),
            correlation_id=prop.proposal_id,
        )

    # -- hard exits -------------------------------------------------------
    def enforce(self) -> int:
        """Emit force-flatten proposals for max-hold / daily-stop violations."""
        ctx = self.context()
        if ctx is None:
            return 0
        if self.kernel.daily_loss_breached(ctx) and self._day and self.store.mark_daily_stop(self._day, ctx.now):
            self.event("critical", "daily_loss_stop_triggered", day=self._day,
                       pnl_pct=round(self.kernel.daily_pnl_pct(ctx), 6), start_equity=ctx.day_start_equity,
                       equity=ctx.account.equity)
        flattens = self.kernel.required_flattens(ctx)
        for req in flattens:
            self.emit(TradeProposal(
                proposal_id=uuid.uuid4().hex, symbol=req.symbol, delta_qty=req.qty,
                current_qty=ctx.account.qty(req.symbol), target_qty=0.0,
                mark=(ctx.market[req.symbol].mark if req.symbol in ctx.market else 0.0),
                kind="force_flatten", reason=req.reason, reduce_only=True,
            ))
        return len(flattens)
