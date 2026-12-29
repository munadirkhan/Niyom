"""Desk Bot: plain-language operator commands -> structured, logged, risk-checked actions.

Safety model
------------
* The bot holds NO adapter and places NO orders. It writes only to the DB:
  ``symbol_controls`` (pause / per-name limits) and ``desk_commands`` (audit log).
* Controls are tighten-only. Requests that would loosen past the global
  ``RiskLimits`` are rejected here, and the kernel independently takes the
  stricter value anyway (defense in depth).
* Flatten is *queued*. The runner's ``DeskProcessor`` turns it into reduce-only
  ``force_flatten`` proposals that go through RiskGate -> RiskKernel ->
  ExecutionAgent, so the kill switch is still checked before every order and
  nothing can be opened.
* Kill switch, max hold, leverage: no command can change them (``REFUSED``).
* Every command is logged with its result, including rejected and unparsed ones.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any

from src.clock import Clock, SystemClock, parse_dt
from src.config import Settings
from src.db.store import Store
from src.desk.parser import HELP_TEXT, Intent, ParsedCommand, parse
from src.killswitch import KillSwitch
from src.risk.controls import ALL_SYMBOLS, SymbolControl, effective
from src.risk.limits import HARD_MAX_HOLD_DAYS
from src.risk.sizing import HARD_MAX_POSITION_PCT

CONFIRM_TTL = timedelta(minutes=5)
QUEUE_TTL = timedelta(minutes=10)


@dataclass(frozen=True)
class DeskResult:
    command_id: int
    status: str  # done | queued | needs_confirmation | rejected | error
    intent: str
    message: str
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class DeskBot:
    def __init__(self, store: Store, settings: Settings, clock: Clock | None = None) -> None:
        self.store = store
        self.settings = settings
        self.limits = settings.risk
        self.clock = clock or SystemClock()
        self.kill_switch = KillSwitch(settings.kill_switch_file, settings.kill_switch_env)

    # ------------------------------------------------------------------ public
    def handle(self, text: str, *, user: str = "desk", confirm: bool = False) -> DeskResult:
        """Parse and act on one command. ``confirm=True`` skips the confirmation step for flatten."""
        try:
            cmd = parse(text, self.settings.symbols)
            return self._dispatch(text, cmd, user, confirm)
        except Exception as exc:  # never lose a command: log the failure too
            cid = self.store.log_desk_command(ts=self.clock.now(), user=user, text=text, intent=None, params={},
                                              status="error", message=f"internal error: {exc!r}"[:500])
            return DeskResult(cid, "error", "unknown", f"internal error: {exc!r}")

    def confirm(self, command_id: int, *, user: str = "desk") -> DeskResult:
        row = self.store.desk_command(command_id)
        now = self.clock.now()
        if row is None or row["status"] != "needs_confirmation":
            return self._log(f"confirm {command_id}", None, {}, user, "rejected",
                             f"command {command_id} is not awaiting confirmation")
        if now - parse_dt(row["ts"]) > CONFIRM_TTL:
            self.store.update_desk_command(command_id, status="expired", message="confirmation window passed", ts=now)
            return DeskResult(command_id, "rejected", row["intent"], "confirmation expired: send the command again")
        msg = self._queued_message(row["params"]["symbols"])
        self.store.update_desk_command(command_id, status="queued", message=f"confirmed by {user}. {msg}", ts=now)
        return DeskResult(command_id, "queued", row["intent"], msg, {"symbols": row["params"]["symbols"]})

    # --------------------------------------------------------------- dispatch
    def _dispatch(self, text: str, cmd: ParsedCommand, user: str, confirm: bool) -> DeskResult:
        params = cmd.params()
        if cmd.intent is Intent.UNKNOWN:
            return self._log(text, cmd, params, user, "rejected", cmd.reason)
        if cmd.intent is Intent.REFUSED:
            return self._log(text, cmd, params, user, "rejected", f"refused: {cmd.reason}")
        if cmd.intent is Intent.HELP:
            return self._log(text, cmd, params, user, "done", HELP_TEXT)
        if cmd.intent is Intent.STATUS:
            data = self.status()
            return self._log(text, cmd, params, user, "done", self._status_text(data), data)
        if cmd.intent is Intent.EXPLAIN:
            data = {s: self.explain(s) for s in cmd.symbols}
            return self._log(text, cmd, params, user, "done", "\n\n".join(d["text"] for d in data.values()), data)
        if cmd.intent in (Intent.PAUSE, Intent.RESUME, Intent.SET_MAX_SIZE, Intent.SET_MIN_CONVICTION,
                          Intent.RESET_LIMITS):
            return self._apply_control(text, cmd, params, user)
        if cmd.intent is Intent.FLATTEN:
            if not confirm:
                msg = (f"Flatten {self._names(cmd.symbols)}: reduce-only exit through the risk kernel. "
                       f"Confirm within {int(CONFIRM_TTL.total_seconds() // 60)} min.")
                return self._log(text, cmd, params, user, "needs_confirmation", msg)
            return self._log(text, cmd, params, user, "queued", self._queued_message(list(cmd.symbols)))
        return self._log(text, cmd, params, user, "rejected", f"unsupported intent {cmd.intent.value}")

    # --------------------------------------------------------------- controls
    def _apply_control(self, text: str, cmd: ParsedCommand, params: dict, user: str) -> DeskResult:
        L = self.limits
        v = cmd.value
        if cmd.intent is Intent.SET_MAX_SIZE:
            assert v is not None
            if not 0 < v <= L.max_position_pct:
                return self._log(text, cmd, params, user, "rejected",
                                 f"max size must be in (0, {L.max_position_pct:.0%}]. The desk can only tighten "
                                 f"(global cap {L.max_position_pct:.0%}, hard cap {HARD_MAX_POSITION_PCT:.0%}). "
                                 f"Use 'pause' to stop entries entirely.")
        if cmd.intent is Intent.SET_MIN_CONVICTION:
            assert v is not None
            if not L.min_conviction <= v <= 1.0:
                return self._log(text, cmd, params, user, "rejected",
                                 f"conviction threshold must be in [{L.min_conviction}, 1]. The desk can only "
                                 f"raise it above the global {L.min_conviction}.")

        now = self.clock.now()
        cid = self.store.log_desk_command(ts=now, user=user, text=text, intent=cmd.intent.value, params=params,
                                          status="pending", message="")
        current = self.store.symbol_controls()
        changed = {}
        for sym in cmd.symbols:
            c = current.get(sym, SymbolControl())
            if cmd.intent is Intent.PAUSE:
                new = SymbolControl(True, c.max_position_pct, c.min_conviction)
            elif cmd.intent is Intent.RESUME:
                new = SymbolControl(False, c.max_position_pct, c.min_conviction)
            elif cmd.intent is Intent.SET_MAX_SIZE:
                new = SymbolControl(c.paused, v, c.min_conviction)
            elif cmd.intent is Intent.SET_MIN_CONVICTION:
                new = SymbolControl(c.paused, c.max_position_pct, v)
            else:
                new = SymbolControl()
            self.store.set_symbol_control(sym, new, ts=now, user=user, command_id=cid)
            changed[sym] = asdict(new)

        notes = []
        if cmd.intent is Intent.RESUME and not cmd.all_symbols and current.get(ALL_SYMBOLS, SymbolControl()).paused:
            notes.append("note: 'all' is still paused; send 'resume all' to lift it")
        if cmd.intent is Intent.RESUME and cmd.all_symbols:
            still = [s for s, c in current.items() if s != ALL_SYMBOLS and c.paused]
            if still:
                notes.append(f"note: individually paused names stay paused: {', '.join(still)}")
        verb = {Intent.PAUSE: "paused (no new entries; exits still allowed)", Intent.RESUME: "resumed",
                Intent.SET_MAX_SIZE: f"max size set to {v:.0%}" if v is not None else "",
                Intent.SET_MIN_CONVICTION: f"conviction threshold set to {v}" if v is not None else "",
                Intent.RESET_LIMITS: "desk controls cleared"}[cmd.intent]
        msg = f"{self._names(cmd.symbols)}: {verb}. Takes effect on the next risk decision."
        if notes:
            msg += " " + "; ".join(notes)
        self.store.update_desk_command(cid, status="done", message=msg, result={"controls": changed}, ts=now)
        return DeskResult(cid, "done", cmd.intent.value, msg, {"controls": changed})

    # --------------------------------------------------------------- read-only
    def explain(self, symbol: str) -> dict[str, Any]:
        q = self.store.query
        dec = q("SELECT * FROM decisions WHERE symbol=? ORDER BY id DESC LIMIT 1", (symbol,))
        if not dec:
            return {"symbol": symbol, "text": f"{symbol}: no risk decisions yet."}
        d = dec[0]
        reasons = json.loads(d["reasons"])
        metrics = json.loads(d["metrics"])
        prop_rows = q("SELECT payload FROM messages WHERE type='trade.proposal' AND"
                      " json_extract(payload,'$.proposal_id')=?", (d["proposal_id"],))
        prop = json.loads(prop_rows[0]["payload"]) if prop_rows else {}
        order = q("SELECT status, side, qty, filled_qty, avg_price, message FROM orders WHERE proposal_id=?",
                  (d["proposal_id"],))
        sent = self._latest_signal("signal.sentiment", symbol)
        flow = self._latest_signal("signal.flow", symbol)

        lines = [f"{symbol}: last decision {d['ts']}: {d['verdict'].upper()} ({d['kind']}), "
                 f"requested {d['requested_qty']:+.4f}, approved {d['approved_qty']:+.4f}."]
        if prop:
            lines.append(f"  Proposal: {prop.get('reason', '')}")
        if metrics.get("conviction") is not None:
            lines.append(f"  Conviction {metrics['conviction']:.3f} -> size cap {metrics.get('size_pct', 0):.0%} "
                         f"of equity.")
        if metrics.get("control"):
            lines.append(f"  Desk controls in force: {metrics['control']}")
        lines.append("  Reasons: " + ("; ".join(reasons) if reasons else "none (within all limits)"))
        if sent:
            lines.append(f"  Sentiment: bias {sent['bias']:+.3f}, crowded {sent.get('crowded_score', 0):.2f}, "
                         f"{sent['n_items']} posts" + (f", missing: {', '.join(sent['sources_missing'])}"
                                                       if sent.get("sources_missing") else ""))
        if flow:
            lines.append(f"  Flow: bias {flow['bias']:+.3f}, funding {flow['funding_apr']:+.0%} APR, "
                         f"anomaly {flow.get('anomaly_severity', 0):.2f} {flow.get('components', {})}")
        if order:
            o = order[0]
            lines.append(f"  Order: {o['status']} {o['side']} {o['qty']:.4f}, filled {o['filled_qty']:.4f}"
                         + (f" @ {o['avg_price']:.2f}" if o["avg_price"] else "") + (f" ({o['message']})"
                                                                                    if o["message"] else ""))
        return {"symbol": symbol, "decision": d | {"reasons": reasons, "metrics": metrics}, "proposal": prop,
                "order": order[0] if order else None, "text": "\n".join(lines)}

    def status(self) -> dict[str, Any]:
        q = self.store.query
        killed, why = self.kill_switch.status()
        run = q("SELECT run_id, mode, status, last_heartbeat FROM runs ORDER BY started_at DESC LIMIT 1")
        acct = q("SELECT ts, equity, cash, gross_notional, positions FROM account_snapshots ORDER BY id DESC LIMIT 1")
        day = q("SELECT * FROM daily_state ORDER BY day DESC LIMIT 1")
        states = {r["symbol"]: r for r in q("SELECT * FROM position_state")}
        controls = self.store.symbol_controls()
        L = self.limits
        out: dict[str, Any] = {
            "kill_switch": {"engaged": killed, "reason": why},
            "run": run[0] if run else None,
            "limits": {"max_position_pct": L.max_position_pct, "min_conviction": L.min_conviction,
                       "max_leverage": L.max_leverage, "max_hold_days": L.max_hold_days,
                       "hard_max_hold_days": HARD_MAX_HOLD_DAYS, "daily_loss_stop_pct": L.daily_loss_stop_pct,
                       "extreme_funding_apr": L.extreme_funding_apr, "min_notional": L.min_notional},
            "controls": {s: asdict(c) for s, c in controls.items()},
            "pending_desk_commands": len(self.store.desk_commands_with_status("queued")),
            "positions": [],
        }
        if acct:
            a = acct[0]
            eq = a["equity"]
            out["account"] = {"ts": a["ts"], "equity": eq, "cash": a["cash"], "gross_notional": a["gross_notional"],
                              "gross_leverage": a["gross_notional"] / eq if eq else None}
            as_of = parse_dt(a["ts"])
            for p in json.loads(a["positions"]):
                st = states.get(p["symbol"])
                opened = parse_dt(st["opened_at"]) if st and st["opened_at"] else None
                age = (as_of - opened).total_seconds() / 86400 if opened else None
                ctl = effective(controls, p["symbol"])
                out["positions"].append({
                    "symbol": p["symbol"], "qty": p["qty"], "notional": abs(p["qty"] * p["mark"]),
                    "pct_equity": abs(p["qty"] * p["mark"]) / eq if eq else None,
                    "hold_days": age, "days_to_force_flatten": None if age is None else L.max_hold_days - age,
                    "paused": ctl.paused, "size_cap_pct": L.size_pct(1.0, ctl),
                })
            if day:
                d = day[0]
                pnl = eq / d["start_equity"] - 1 if d["start_equity"] else None
                out["daily"] = {"day": d["day"], "start_equity": d["start_equity"], "pnl_pct": pnl,
                                "stop_pct": -L.daily_loss_stop_pct, "stop_triggered_at": d["loss_stop_triggered_at"]}
        return out

    # ---------------------------------------------------------------- helpers
    def _latest_signal(self, msg_type: str, symbol: str) -> dict[str, Any] | None:
        rows = self.store.query("SELECT payload FROM messages WHERE type=? AND json_extract(payload,'$.symbol')=?"
                                " ORDER BY ts DESC LIMIT 1", (msg_type, symbol))
        return json.loads(rows[0]["payload"]) if rows else None

    def _queued_message(self, symbols: list[str]) -> str:
        msg = (f"Flatten {self._names(tuple(symbols))} queued for the runner (reduce-only, via the risk kernel; "
               f"expires in {int(QUEUE_TTL.total_seconds() // 60)} min if the runner is not running).")
        killed, why = self.kill_switch.status()
        if killed:
            msg += f" WARNING: kill switch is engaged ({why}): the order will be blocked."
        return msg

    @staticmethod
    def _names(symbols: tuple[str, ...] | list[str]) -> str:
        return "all symbols" if list(symbols) == [ALL_SYMBOLS] else ", ".join(symbols)

    def _status_text(self, s: dict[str, Any]) -> str:
        lines = [f"Kill switch: {'ENGAGED (' + s['kill_switch']['reason'] + ')' if s['kill_switch']['engaged'] else 'released'}"]
        if s.get("run"):
            lines.append(f"Run {s['run']['run_id']} ({s['run']['mode']}, {s['run']['status']}), "
                         f"heartbeat {s['run']['last_heartbeat']}")
        if s.get("account"):
            a = s["account"]
            lev = a["gross_leverage"]
            lines.append(f"Equity {a['equity']:,.2f}; gross leverage "
                         f"{'n/a' if lev is None else f'{lev:.2f}x'} (max {s['limits']['max_leverage']}x)")
        if s.get("daily") and s["daily"]["pnl_pct"] is not None:
            d = s["daily"]
            lines.append(f"Day PnL {d['pnl_pct']:+.2%} (stop {d['stop_pct']:.1%})"
                         + (f": STOP TRIGGERED {d['stop_triggered_at']}" if d["stop_triggered_at"] else ""))
        for p in s["positions"]:
            hold = "n/a" if p["hold_days"] is None else f"{p['hold_days']:.2f}d"
            lines.append(f"  {p['symbol']}: qty {p['qty']:+.4f}, {p['pct_equity']:.0%} of equity, held {hold} "
                         f"(max {s['limits']['max_hold_days']}d), "
                         + ("PAUSED (exits only)" if p["paused"] else f"cap {p['size_cap_pct']:.0%}"))
        if not s["positions"]:
            lines.append("  Flat.")
        if s["controls"]:
            lines.append("Desk controls: " + "; ".join(f"{self._names([k])}: {_describe(v)}"
                                                       for k, v in s["controls"].items()))
        return "\n".join(lines)

    def _log(self, text: str, cmd: ParsedCommand | None, params: dict, user: str, status: str, message: str,
             result: dict[str, Any] | None = None) -> DeskResult:
        intent = cmd.intent.value if cmd else "unknown"
        cid = self.store.log_desk_command(ts=self.clock.now(), user=user, text=text, intent=intent, params=params,
                                          status=status, message=message, result=result)
        return DeskResult(cid, status, intent, message, result or {})


def _describe(c: dict[str, Any]) -> str:
    parts = ["paused"] if c.get("paused") else []
    if c.get("max_position_pct") is not None:
        parts.append(f"max size {c['max_position_pct']:.0%}")
    if c.get("min_conviction") is not None:
        parts.append(f"min conviction {c['min_conviction']}")
    return ", ".join(parts) or "default"


def expired(row: dict[str, Any], now: datetime) -> bool:
    return now - parse_dt(row["updated_at"]) > QUEUE_TTL
