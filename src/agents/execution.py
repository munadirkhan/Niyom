"""Execution agent: the ONLY component that calls the ExecutionAdapter.

Pre-trade checks run in order, right before each ``submit_order``:
  1. the intent came from the risk gate (no other component can authorize orders)
  2. idempotency (each intent maps to exactly one client_order_id)
  3. kill switch (file or env flag)
  4. intent freshness (stale approvals are not executed)

It also owns the system hold clock (``position_state``), which the risk kernel
uses for max-hold enforcement.
"""

from __future__ import annotations

from src.adapters.base import ExecutionAdapter
from src.adapters.types import AccountState, OrderRequest, OrderResult, OrderStatus, OrderType, Side, sign
from src.agents.base import Agent
from src.bus.bus import MessageBus
from src.bus.messages import Message, MsgType, OrderIntent, OrderReport
from src.clock import Clock, parse_dt
from src.db.store import Store
from src.killswitch import KillSwitch

AUTHORIZED_INTENT_SOURCE = "risk"


class ExecutionAgent(Agent):
    name = "execution"

    def __init__(self, bus: MessageBus, clock: Clock, adapter: ExecutionAdapter, store: Store,
                 kill_switch: KillSwitch, mode: str, max_intent_age_sec: float = 30.0) -> None:
        super().__init__(bus, clock)
        if mode == "paper" and not adapter.is_paper:
            raise RuntimeError("paper mode with a non-paper execution adapter: refusing to start")
        self.adapter = adapter
        self.store = store
        self.kill_switch = kill_switch
        self.mode = mode
        self.max_intent_age_sec = max_intent_age_sec
        self._expected_change: set[str] = set()
        bus.subscribe(MsgType.ORDER_INTENT, self.on_intent)

    # -- account sync -----------------------------------------------------
    def sync(self) -> AccountState:
        acct = self.adapter.account()
        self._reconcile(acct)
        self.store.log_account(acct)
        self.emit_raw(MsgType.ACCOUNT_SNAPSHOT, acct.to_dict())
        return acct

    def _reconcile(self, acct: AccountState) -> None:
        now = self.clock.now()
        states = self.store.all_position_states()
        held = set()
        for p in acct.positions:
            side = sign(p.qty)
            if side == 0:
                continue
            held.add(p.symbol)
            st = states.get(p.symbol)
            if st is not None and st.side == side and st.opened_at is not None:
                continue  # same-direction position: hold clock keeps running (adds don't reset it)
            opened = p.opened_at or now
            if p.opened_at is None and p.symbol not in self._expected_change:
                self.event("warning", "position_age_unknown", symbol=p.symbol, qty=p.qty,
                           assumed_opened_at=opened.isoformat())
            self.store.set_position_open(p.symbol, side, opened, now)
        for sym, st in states.items():
            if st.side != 0 and sym not in held:
                self.store.set_position_flat(sym, now)
        self._expected_change.clear()

    # -- orders -----------------------------------------------------------
    def on_intent(self, msg: Message) -> None:
        intent: OrderIntent = msg.parse()
        now = self.clock.now()
        if msg.source != AUTHORIZED_INTENT_SOURCE:
            self.event("critical", "unauthorized_order_intent", source=msg.source, intent_id=intent.intent_id)
            return

        req = OrderRequest(client_order_id=f"he-{intent.intent_id[:24]}", symbol=intent.symbol,
                           side=Side(intent.side), qty=intent.qty, order_type=OrderType.MARKET,
                           reduce_only=intent.reduce_only)
        if self.store.order_exists(req.client_order_id):
            self.log.info("duplicate intent %s ignored", intent.intent_id)
            return
        meta = dict(intent_id=intent.intent_id, proposal_id=intent.proposal_id, decision_id=intent.decision_id,
                    kind=intent.kind, mode=self.mode, ts=now)

        killed, why = self.kill_switch.status()  # checked before EVERY order
        if killed:
            self.store.log_order(req, status=OrderStatus.BLOCKED.value, message=f"kill switch: {why}", **meta)
            self.event("critical", "order_blocked_kill_switch", symbol=req.symbol, kind=intent.kind, reason=why)
            self._report(req, intent, OrderStatus.BLOCKED.value, 0.0, None, 0.0, f"kill switch: {why}")
            return

        age = (now - parse_dt(intent.created_at)).total_seconds()
        if age > self.max_intent_age_sec:
            self.store.log_order(req, status=OrderStatus.BLOCKED.value, message=f"stale intent ({age:.0f}s)", **meta)
            self._report(req, intent, OrderStatus.BLOCKED.value, 0.0, None, 0.0, f"stale intent ({age:.0f}s)")
            return

        self.store.log_order(req, status=OrderStatus.PENDING.value, **meta)
        try:
            res: OrderResult = self.adapter.submit_order(req)
        except Exception as exc:
            self.store.set_order_status(req.client_order_id, OrderStatus.ERROR.value, repr(exc)[:500], now)
            self.event("error", "order_submit_failed", symbol=req.symbol, error=repr(exc)[:300])
            self._report(req, intent, OrderStatus.ERROR.value, 0.0, None, 0.0, repr(exc)[:300])
            self.sync()
            return

        self.store.update_order(res)
        if res.filled_qty > 0 and res.avg_price is not None:
            self.store.log_fill(client_order_id=req.client_order_id, symbol=req.symbol, side=req.side.value,
                                qty=res.filled_qty, price=res.avg_price, fee=res.fee, ts=res.ts)
            self._expected_change.add(req.symbol)
            if intent.kind == "force_flatten":
                self.store.record_forced_exit(req.symbol, now)
        self._report(req, intent, res.status.value, res.filled_qty, res.avg_price, res.fee, res.message)
        self.sync()

    def _report(self, req: OrderRequest, intent: OrderIntent, status: str, filled: float, px: float | None,
                fee: float, message: str) -> None:
        self.emit(OrderReport(client_order_id=req.client_order_id, intent_id=intent.intent_id, symbol=req.symbol,
                              side=req.side.value, qty=req.qty, status=status, filled_qty=filled, avg_price=px,
                              fee=fee, mode=self.mode, kind=intent.kind, message=message),
                  correlation_id=intent.proposal_id)
