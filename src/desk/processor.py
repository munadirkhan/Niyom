"""Runs inside the runner: turns queued desk flatten commands into reduce-only
``force_flatten`` proposals on the bus.

From there the normal path applies: RiskGate -> RiskKernel (reduce-only, so no
opening leg is possible) -> OrderIntent (from the risk gate) -> ExecutionAgent
(kill switch, idempotency, freshness) -> ExecutionAdapter. This module never sees
an adapter. A filled desk flatten counts as a forced exit, so the re-entry
cooldown stops the agents from re-opening the name on the next tick.
"""

from __future__ import annotations

import uuid
from typing import Any

from src.adapters.types import sign
from src.agents.base import Agent
from src.agents.risk_gate import RiskGateAgent
from src.bus.bus import MessageBus
from src.bus.messages import TradeProposal
from src.clock import Clock
from src.db.store import Store
from src.desk.bot import expired
from src.risk.controls import ALL_SYMBOLS


class DeskProcessor(Agent):
    name = "desk"

    def __init__(self, bus: MessageBus, clock: Clock, store: Store, risk_gate: RiskGateAgent) -> None:
        super().__init__(bus, clock)
        self.store = store
        self.risk_gate = risk_gate

    def process(self) -> int:
        now = self.clock.now()
        done = 0
        for row in self.store.desk_commands_with_status("queued"):
            if row["intent"] != "flatten":
                self.store.update_desk_command(row["id"], status="failed", message="not a queueable intent", ts=now)
                continue
            if expired(row, now):
                self.store.update_desk_command(row["id"], status="expired",
                                               message="runner did not pick it up in time", ts=now)
                continue
            acct = self.risk_gate.account
            if acct is None:
                continue  # wait for the first account snapshot
            wanted = row["params"]["symbols"]
            targets = [p for p in acct.positions if sign(p.qty) != 0
                       and (wanted == [ALL_SYMBOLS] or p.symbol in wanted)]
            result: dict[str, Any] = {}
            for sym in wanted:
                if sym != ALL_SYMBOLS and all(p.symbol != sym for p in targets):
                    result[sym] = {"outcome": "already flat"}
            for pos in targets:
                prop = TradeProposal(
                    proposal_id=uuid.uuid4().hex, symbol=pos.symbol, delta_qty=-pos.qty, current_qty=pos.qty,
                    target_qty=0.0, mark=pos.mark, kind="force_flatten",
                    reason=f"desk #{row['id']} by {row['user']}: {row['text'][:120]}", reduce_only=True,
                    details={"desk_command_id": row["id"]},
                )
                self.emit(prop)  # synchronous: decision + order are done when this returns
                result[pos.symbol] = self._outcome(prop.proposal_id)
            ok = all(r.get("order_status") in (None, "filled") for r in result.values())
            blocked = [s for s, r in result.items() if r.get("order_status") == "blocked"]
            msg = ("applied: " + ", ".join(f"{s} {r.get('order_status') or r.get('outcome')}"
                                           for s, r in result.items())) if result else "applied: nothing to flatten"
            if blocked:
                msg += f" (blocked: {', '.join(blocked)}: kill switch engaged?)"
            self.store.update_desk_command(row["id"], status="applied" if ok else "failed", message=msg,
                                           result=result, ts=now)
            self.event("warning", "desk_flatten_processed", command_id=row["id"], result=result)
            done += 1
        return done

    def _outcome(self, proposal_id: str) -> dict[str, Any]:
        d = self.store.query("SELECT verdict, approved_qty, reasons FROM decisions WHERE proposal_id=?",
                             (proposal_id,))
        o = self.store.query("SELECT status, filled_qty, avg_price, message FROM orders WHERE proposal_id=?",
                             (proposal_id,))
        out: dict[str, Any] = {"proposal_id": proposal_id}
        if d:
            out.update(verdict=d[0]["verdict"], approved_qty=d[0]["approved_qty"], reasons=d[0]["reasons"])
        if o:
            out.update(order_status=o[0]["status"], filled_qty=o[0]["filled_qty"], avg_price=o[0]["avg_price"],
                       order_message=o[0]["message"])
        elif d and d[0]["verdict"] == "veto":
            out["order_status"] = "vetoed"
        return out
