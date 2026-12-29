"""SQLite persistence for messages, decisions, orders, fills, account and system state."""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.adapters.types import AccountState, OrderRequest, OrderResult
from src.clock import parse_dt, utcnow
from src.risk.controls import SymbolControl

if TYPE_CHECKING:
    from src.bus.messages import Message

SCHEMA_VERSION = 2  # v2 adds symbol_controls + desk_commands (additive)
SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def _ts(ts: datetime | str | None) -> str:
    if ts is None:
        return utcnow().isoformat()
    return ts if isinstance(ts, str) else ts.isoformat()


def _json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, default=str)


@dataclass(frozen=True)
class PositionState:
    symbol: str
    side: int
    opened_at: datetime | None
    last_forced_exit_at: datetime | None


class Store:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        if self.path != ":memory:":
            self.conn.execute("PRAGMA journal_mode = WAL")  # dashboard can read while we write
        self.conn.execute("PRAGMA synchronous = NORMAL")
        self._migrate()

    def _migrate(self) -> None:
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError(f"database schema v{version} is newer than code v{SCHEMA_VERSION}")
        self.conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        self.conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def close(self) -> None:
        self.conn.close()

    # -- runs -------------------------------------------------------------
    def start_run(self, *, mode: str, market_data: str, execution: str, config: dict[str, Any],
                  ts: datetime | None = None) -> str:
        run_id = uuid.uuid4().hex[:12]
        self.conn.execute(
            "INSERT INTO runs(run_id, started_at, mode, market_data, execution, last_heartbeat, config_json)"
            " VALUES (?,?,?,?,?,?,?)",
            (run_id, _ts(ts), mode, market_data, execution, _ts(ts), _json(config)),
        )
        return run_id

    def heartbeat(self, run_id: str, ts: datetime | None = None) -> None:
        self.conn.execute("UPDATE runs SET last_heartbeat=? WHERE run_id=?", (_ts(ts), run_id))

    def end_run(self, run_id: str, status: str, ts: datetime | None = None) -> None:
        self.conn.execute("UPDATE runs SET ended_at=?, status=? WHERE run_id=?", (_ts(ts), status, run_id))

    # -- messages / events -----------------------------------------------
    def log_message(self, msg: "Message", wire: str | None = None) -> None:
        payload = json.dumps(msg.payload, sort_keys=True)
        self.conn.execute(
            "INSERT OR IGNORE INTO messages(id, ts, type, source, correlation_id, payload) VALUES (?,?,?,?,?,?)",
            (msg.id, msg.ts, msg.type.value, msg.source, msg.correlation_id, payload),
        )
        if msg.type.value == "system.event":
            p = msg.payload
            self.log_event(p.get("level", "info"), p.get("event", "unknown"),
                           {**p.get("detail", {}), "source": msg.source}, ts=msg.ts)

    def log_event(self, level: str, event: str, detail: dict[str, Any] | None = None,
                  ts: datetime | str | None = None) -> None:
        self.conn.execute("INSERT INTO events(ts, level, event, detail) VALUES (?,?,?,?)",
                          (_ts(ts), level, event, _json(detail or {})))

    # -- decisions --------------------------------------------------------
    def log_decision(self, *, decision_id: str, ts: datetime, proposal_id: str, symbol: str, kind: str,
                     verdict: str, requested_qty: float, approved_qty: float, mark: float | None,
                     reasons: list[str], metrics: dict[str, Any]) -> None:
        self.conn.execute(
            "INSERT INTO decisions(decision_id, ts, proposal_id, symbol, kind, verdict, requested_qty,"
            " approved_qty, mark, reasons, metrics) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (decision_id, _ts(ts), proposal_id, symbol, kind, verdict, requested_qty, approved_qty, mark,
             _json(reasons), _json(metrics)),
        )

    # -- orders -----------------------------------------------------------
    def order_exists(self, client_order_id: str) -> bool:
        row = self.conn.execute("SELECT 1 FROM orders WHERE client_order_id=?", (client_order_id,)).fetchone()
        return row is not None

    def log_order(self, req: OrderRequest, *, intent_id: str, proposal_id: str, decision_id: str, kind: str,
                  mode: str, status: str, ts: datetime, message: str = "") -> None:
        self.conn.execute(
            "INSERT INTO orders(client_order_id, ts, intent_id, proposal_id, decision_id, symbol, side, qty,"
            " order_type, reduce_only, kind, mode, status, message, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (req.client_order_id, _ts(ts), intent_id, proposal_id, decision_id, req.symbol, req.side.value,
             req.qty, req.order_type.value, int(req.reduce_only), kind, mode, status, message, _ts(ts)),
        )

    def update_order(self, result: OrderResult) -> None:
        self.conn.execute(
            "UPDATE orders SET status=?, venue_order_id=?, filled_qty=?, avg_price=?, fee=?, message=?,"
            " updated_at=? WHERE client_order_id=?",
            (result.status.value, result.venue_order_id, result.filled_qty, result.avg_price, result.fee,
             result.message, _ts(result.ts), result.client_order_id),
        )

    def set_order_status(self, client_order_id: str, status: str, message: str, ts: datetime) -> None:
        self.conn.execute("UPDATE orders SET status=?, message=?, updated_at=? WHERE client_order_id=?",
                          (status, message, _ts(ts), client_order_id))

    def log_fill(self, *, client_order_id: str, symbol: str, side: str, qty: float, price: float, fee: float,
                 ts: datetime) -> None:
        self.conn.execute(
            "INSERT INTO fills(ts, client_order_id, symbol, side, qty, price, fee) VALUES (?,?,?,?,?,?,?)",
            (_ts(ts), client_order_id, symbol, side, qty, price, fee),
        )

    # -- account ----------------------------------------------------------
    def log_account(self, acct: AccountState) -> None:
        self.conn.execute(
            "INSERT INTO account_snapshots(ts, equity, cash, gross_notional, positions) VALUES (?,?,?,?,?)",
            (_ts(acct.ts), acct.equity, acct.cash, acct.gross_notional,
             _json([p.to_dict() for p in acct.positions])),
        )

    # -- hold clock -------------------------------------------------------
    def get_position_state(self, symbol: str) -> PositionState | None:
        row = self.conn.execute("SELECT * FROM position_state WHERE symbol=?", (symbol,)).fetchone()
        return self._row_to_state(row) if row else None

    def all_position_states(self) -> dict[str, PositionState]:
        rows = self.conn.execute("SELECT * FROM position_state").fetchall()
        return {r["symbol"]: self._row_to_state(r) for r in rows}

    def set_position_open(self, symbol: str, side: int, opened_at: datetime, ts: datetime) -> None:
        self.conn.execute(
            "INSERT INTO position_state(symbol, side, opened_at, updated_at) VALUES (?,?,?,?)"
            " ON CONFLICT(symbol) DO UPDATE SET side=excluded.side, opened_at=excluded.opened_at,"
            " updated_at=excluded.updated_at",
            (symbol, side, _ts(opened_at), _ts(ts)),
        )

    def set_position_flat(self, symbol: str, ts: datetime) -> None:
        self.conn.execute(
            "INSERT INTO position_state(symbol, side, opened_at, updated_at) VALUES (?,0,NULL,?)"
            " ON CONFLICT(symbol) DO UPDATE SET side=0, opened_at=NULL, updated_at=excluded.updated_at",
            (symbol, _ts(ts)),
        )

    def record_forced_exit(self, symbol: str, ts: datetime) -> None:
        self.conn.execute(
            "INSERT INTO position_state(symbol, side, last_forced_exit_at, updated_at) VALUES (?,0,?,?)"
            " ON CONFLICT(symbol) DO UPDATE SET last_forced_exit_at=excluded.last_forced_exit_at,"
            " updated_at=excluded.updated_at",
            (symbol, _ts(ts), _ts(ts)),
        )

    @staticmethod
    def _row_to_state(row: sqlite3.Row) -> PositionState:
        return PositionState(
            symbol=row["symbol"],
            side=int(row["side"]),
            opened_at=parse_dt(row["opened_at"]) if row["opened_at"] else None,
            last_forced_exit_at=parse_dt(row["last_forced_exit_at"]) if row["last_forced_exit_at"] else None,
        )

    # -- daily baseline ---------------------------------------------------
    def get_or_create_day_start_equity(self, day: str, equity: float) -> float:
        self.conn.execute("INSERT OR IGNORE INTO daily_state(day, start_equity) VALUES (?,?)", (day, equity))
        row = self.conn.execute("SELECT start_equity FROM daily_state WHERE day=?", (day,)).fetchone()
        return float(row["start_equity"])

    def mark_daily_stop(self, day: str, ts: datetime) -> bool:
        """Record the first daily-stop trigger of the day. Returns True if newly triggered."""
        cur = self.conn.execute(
            "UPDATE daily_state SET loss_stop_triggered_at=? WHERE day=? AND loss_stop_triggered_at IS NULL",
            (_ts(ts), day),
        )
        return cur.rowcount > 0

    # -- desk: symbol controls --------------------------------------------
    def symbol_controls(self) -> dict[str, SymbolControl]:
        rows = self.conn.execute("SELECT * FROM symbol_controls").fetchall()
        return {r["symbol"]: SymbolControl(bool(r["paused"]), r["max_position_pct"], r["min_conviction"])
                for r in rows}

    def set_symbol_control(self, symbol: str, control: SymbolControl, *, ts: datetime, user: str,
                           command_id: int | None) -> None:
        if control.is_default:
            self.conn.execute("DELETE FROM symbol_controls WHERE symbol=?", (symbol,))
            return
        self.conn.execute(
            "INSERT INTO symbol_controls(symbol, paused, max_position_pct, min_conviction, updated_at, updated_by,"
            " command_id) VALUES (?,?,?,?,?,?,?) ON CONFLICT(symbol) DO UPDATE SET paused=excluded.paused,"
            " max_position_pct=excluded.max_position_pct, min_conviction=excluded.min_conviction,"
            " updated_at=excluded.updated_at, updated_by=excluded.updated_by, command_id=excluded.command_id",
            (symbol, int(control.paused), control.max_position_pct, control.min_conviction, _ts(ts), user,
             command_id),
        )

    # -- desk: command log -------------------------------------------------
    def log_desk_command(self, *, ts: datetime, user: str, text: str, intent: str | None,
                         params: dict[str, Any], status: str, message: str,
                         result: dict[str, Any] | None = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO desk_commands(ts, user, text, intent, params, status, message, result, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (_ts(ts), user, text, intent, _json(params), status, message, _json(result or {}), _ts(ts)),
        )
        return int(cur.lastrowid)

    def update_desk_command(self, command_id: int, *, status: str, message: str | None = None,
                            result: dict[str, Any] | None = None, ts: datetime | None = None) -> None:
        sets, vals = ["status=?", "updated_at=?"], [status, _ts(ts)]
        if message is not None:
            sets.append("message=?")
            vals.append(message)
        if result is not None:
            sets.append("result=?")
            vals.append(_json(result))
        self.conn.execute(f"UPDATE desk_commands SET {', '.join(sets)} WHERE id=?", (*vals, command_id))

    def desk_command(self, command_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM desk_commands WHERE id=?", (command_id,)).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["params"] = json.loads(d["params"] or "{}")
        d["result"] = json.loads(d["result"] or "{}")
        return d

    def desk_commands_with_status(self, status: str) -> list[dict[str, Any]]:
        ids = [r["id"] for r in self.conn.execute(
            "SELECT id FROM desk_commands WHERE status=? ORDER BY id", (status,)).fetchall()]
        return [self.desk_command(i) for i in ids]  # type: ignore[misc]

    # -- generic read helper (tests / dashboard) ---------------------------
    def query(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        return [dict(r) for r in self.conn.execute(sql, params).fetchall()]
