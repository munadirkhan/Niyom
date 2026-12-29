"""Read-only book assembly from Niyom SQLite schema v1, with mock fallback.

The dashboard never writes trading tables. Kill-switch file writes are the only
side effect, matching ``src/killswitch.py`` (create/remove ``data/KILL``).
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dashboard.activity import pack_activity
from dashboard.chart import (
    LEVEL_TYPES,
    candles_from_marks,
    extract_levels,
    normalize_bars,
    pack_chart,
)
from dashboard.mock_book import mock_snapshot
from dashboard.tape import fuse_row

ROOT = Path(__file__).resolve().parents[1]
TRUTHY = {"1", "true", "yes", "on", "kill", "halt"}

# In-process mock latch so the SIM desk can demonstrate kill without a runner.
_MOCK_KILL = False


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    raw = value.replace("Z", "+00:00")
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def db_path() -> Path:
    env = os.environ.get("NIYOM_DB") or os.environ.get("DB_PATH") or "data/niyom.db"
    path = Path(env)
    return path if path.is_absolute() else (ROOT / path)


def kill_file() -> Path:
    env = os.environ.get("KILL_SWITCH_FILE") or "data/KILL"
    path = Path(env)
    return path if path.is_absolute() else (ROOT / path)


def risk_limits() -> dict[str, float]:
    def num(key: str, default: float) -> float:
        raw = os.environ.get(key)
        if raw is None or raw.strip() == "":
            return default
        try:
            return float(raw)
        except ValueError:
            return default

    return {
        "max_position_pct": num("RISK_MAX_POSITION_PCT", 0.60),
        "min_conviction": num("RISK_MIN_CONVICTION", 0.35),
        "size_floor_pct": num("RISK_SIZE_FLOOR_PCT", 0.20),
        "size_ceiling_pct": num("RISK_SIZE_CEILING_PCT", 0.60),
        "max_leverage": num("RISK_MAX_LEVERAGE", 2.0),
        "max_hold_days": num("RISK_MAX_HOLD_DAYS", 5.0),
        "daily_loss_stop_pct": num("RISK_DAILY_LOSS_STOP_PCT", 0.03),
    }


def kill_status(*, source: str) -> dict[str, Any]:
    if source == "mock":
        return {
            "engaged": _MOCK_KILL,
            "reason": "dashboard mock latch" if _MOCK_KILL else "",
        }
    env_var = os.environ.get("KILL_SWITCH_ENV", "KILL_SWITCH")
    env_val = os.environ.get(env_var, "").strip().lower()
    if env_val in TRUTHY:
        return {"engaged": True, "reason": f"env {env_var}={env_val}"}
    path = kill_file()
    try:
        if path.exists():
            note = path.read_text(encoding="utf-8", errors="replace").strip()[:200]
            reason = f"kill file {path}" + (f": {note}" if note else "")
            return {"engaged": True, "reason": reason}
    except OSError as exc:
        return {"engaged": True, "reason": f"kill file check failed: {exc!r}"}
    return {"engaged": False, "reason": ""}


def set_kill(engage: bool, *, source: str, reason: str = "dashboard") -> dict[str, Any]:
    global _MOCK_KILL
    if source == "mock":
        _MOCK_KILL = bool(engage)
        return kill_status(source="mock")
    path = kill_file()
    if engage:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(reason, encoding="utf-8")
    else:
        path.unlink(missing_ok=True)
    return kill_status(source="live")


def _connect(path: Path) -> sqlite3.Connection:
    uri = path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=2.0)
    conn.row_factory = sqlite3.Row
    return conn


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _rows(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def _loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


def db_ready(path: Path | None = None) -> bool:
    path = path or db_path()
    if not path.is_file():
        return False
    try:
        conn = _connect(path)
    except sqlite3.Error:
        return False
    try:
        if not _table_exists(conn, "account_snapshots"):
            return False
        n = conn.execute("SELECT COUNT(*) FROM account_snapshots").fetchone()[0]
        return int(n) > 0
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def resolve_source(requested: str | None = None) -> str:
    force = (os.environ.get("NIYOM_DASHBOARD_SOURCE") or "").strip().lower()
    choice = (requested or force or "auto").strip().lower()
    if choice == "mock":
        return "mock"
    if choice == "live":
        return "live" if db_ready() else "mock"
    return "live" if db_ready() else "mock"


def load_snapshot(requested: str | None = None) -> dict[str, Any]:
    source = resolve_source(requested)
    if source == "mock":
        snap = mock_snapshot(utcnow(), kill_engaged=_MOCK_KILL)
        snap["kill"] = kill_status(source="mock")
        snap["db_path"] = str(db_path())
        snap["db_ready"] = db_ready()
        snap["activity"] = pack_activity(utcnow(), snap)
        return snap
    try:
        snap = _live_snapshot()
        snap["activity"] = pack_activity(utcnow(), snap)
        return snap
    except Exception as exc:
        snap = mock_snapshot(utcnow(), kill_engaged=_MOCK_KILL)
        snap["source"] = "mock"
        snap["fallback_reason"] = f"live read failed: {exc}"
        snap["kill"] = kill_status(source="mock")
        snap["db_path"] = str(db_path())
        snap["db_ready"] = False
        snap["activity"] = pack_activity(utcnow(), snap)
        return snap


def _live_snapshot() -> dict[str, Any]:
    path = db_path()
    now = utcnow()
    limits = risk_limits()
    conn = _connect(path)
    try:
        run = None
        if _table_exists(conn, "runs"):
            runs = _rows(conn, "SELECT * FROM runs ORDER BY started_at DESC LIMIT 1")
            run = runs[0] if runs else None

        snaps = _rows(conn, "SELECT ts, equity, cash, gross_notional, positions FROM account_snapshots ORDER BY ts ASC")
        if not snaps:
            raise RuntimeError("account_snapshots is empty")
        latest = snaps[-1]
        equity = float(latest["equity"])
        cash = float(latest["cash"])
        gross = float(latest["gross_notional"])
        raw_positions = _loads(latest["positions"], [])

        curve = [{"ts": r["ts"], "equity": round(float(r["equity"]), 2)} for r in snaps]
        if len(curve) > 720:
            step = max(1, len(curve) // 720)
            curve = curve[::step]
            if curve[-1]["ts"] != snaps[-1]["ts"]:
                curve.append({"ts": snaps[-1]["ts"], "equity": round(float(snaps[-1]["equity"]), 2)})

        day = now.strftime("%Y-%m-%d")
        day_start_equity = None
        daily_stop_triggered = False
        if _table_exists(conn, "daily_state"):
            day_rows = _rows(conn, "SELECT * FROM daily_state WHERE day=?", (day,))
            if day_rows:
                day_start_equity = float(day_rows[0]["start_equity"])
                daily_stop_triggered = bool(day_rows[0]["loss_stop_triggered_at"])
        if day_start_equity is None:
            day_open = datetime(now.year, now.month, now.day, tzinfo=timezone.utc).isoformat()
            for r in snaps:
                if r["ts"] >= day_open:
                    day_start_equity = float(r["equity"])
                    break
            if day_start_equity is None:
                day_start_equity = float(snaps[0]["equity"])

        states: dict[str, dict[str, Any]] = {}
        if _table_exists(conn, "position_state"):
            for r in _rows(conn, "SELECT * FROM position_state"):
                states[r["symbol"]] = r

        market = _latest_market(conn)
        positions = []
        holds = []
        unreal = 0.0
        max_hold_sec = limits["max_hold_days"] * 86400.0
        for p in raw_positions:
            qty = float(p.get("qty") or 0.0)
            if abs(qty) < 1e-12:
                continue
            symbol = str(p["symbol"])
            mark = float(p.get("mark") or 0.0)
            entry = float(p.get("entry_price") or 0.0)
            opened = None
            st = states.get(symbol)
            if st and st.get("opened_at"):
                opened = parse_dt(st["opened_at"])
            elif p.get("opened_at"):
                opened = parse_dt(p["opened_at"])
            age = (now - opened).total_seconds() if opened else None
            remaining = (max_hold_sec - age) if age is not None else None
            notional = abs(qty * mark)
            upnl = qty * (mark - entry)
            unreal += upnl
            mkt = market.get(symbol, {})
            side = "LONG" if qty > 0 else "SHORT"
            positions.append(
                {
                    "symbol": symbol,
                    "qty": qty,
                    "entry_price": entry,
                    "mark": mark,
                    "opened_at": opened.isoformat() if opened else None,
                    "funding_apr": mkt.get("funding_apr"),
                    "side": side,
                    "notional": round(notional, 2),
                    "upnl": round(upnl, 2),
                    "upnl_pct": round(upnl / (abs(qty) * entry), 6) if entry else 0.0,
                    "weight": round(notional / equity, 6) if equity else 0.0,
                    "hold_age_sec": None if age is None else round(age, 1),
                    "hold_remaining_sec": None if remaining is None else round(remaining, 1),
                }
            )
            holds.append(
                {
                    "symbol": symbol,
                    "side": side,
                    "opened_at": opened.isoformat() if opened else None,
                    "age_sec": None if age is None else round(age, 1),
                    "remaining_sec": None if remaining is None else round(remaining, 1),
                    "max_hold_sec": max_hold_sec,
                }
            )

        daily_pnl = equity - day_start_equity
        daily_pnl_pct = (equity / day_start_equity - 1.0) if day_start_equity else 0.0
        stop = limits["daily_loss_stop_pct"]
        used = 0.0 if daily_pnl >= 0 else min(1.0, abs(daily_pnl_pct) / stop if stop else 0.0)

        heartbeat_age = None
        if run and run.get("last_heartbeat"):
            hb = parse_dt(run["last_heartbeat"])
            if hb:
                heartbeat_age = max(0.0, (now - hb).total_seconds())

        funding_paid, funding_note = _estimate_funding(conn, snaps)

        return {
            "source": "live",
            "as_of": now.isoformat(),
            "db_path": str(path),
            "db_ready": True,
            "book": {
                "mode": (run or {}).get("mode") or "paper",
                "run_id": (run or {}).get("run_id") or "n/a",
                "status": (run or {}).get("status") or "unknown",
                "started_at": (run or {}).get("started_at"),
                "heartbeat_age_sec": heartbeat_age,
                "market_data": (run or {}).get("market_data") or "n/a",
                "execution": (run or {}).get("execution") or "n/a",
                "symbols": _universe(run, positions),
            },
            "kill": kill_status(source="live"),
            "account": {
                "equity": round(equity, 2),
                "cash": round(cash, 2),
                "gross_notional": round(gross, 2),
                "leverage": round(gross / equity, 4) if equity else 0.0,
                "day_start_equity": round(day_start_equity, 2),
                "daily_pnl": round(daily_pnl, 2),
                "daily_pnl_pct": round(daily_pnl_pct, 6),
                "funding_paid": None if funding_paid is None else round(funding_paid, 2),
                "funding_note": funding_note,
                "unrealized_pnl": round(unreal, 2),
            },
            "risk": {
                **limits,
                "daily_stop_triggered": daily_stop_triggered,
                "daily_loss_used": round(used, 4),
                "holds": holds,
            },
            "equity_curve": curve,
            "positions": positions,
            "charts": _live_charts(conn, _universe(run, positions), positions),
            "signal_tape": _signal_tape(conn, run, positions, limits),
            "signals": _recent_signals(conn),
            "decisions": _recent_decisions(conn),
            "events": _recent_events(conn),
            "fills": _recent_fills(conn),
            "limits_source": "environment / defaults",
        }
    finally:
        conn.close()


def _latest_market(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    if not _table_exists(conn, "messages"):
        return {}
    rows = _rows(
        conn,
        "SELECT payload FROM messages WHERE type='market.snapshot' ORDER BY ts DESC LIMIT 60",
    )
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        payload = _loads(r["payload"], {})
        symbol = payload.get("symbol")
        if not symbol or symbol in out:
            continue
        rate = float(payload.get("funding_rate") or 0.0)
        interval = float(payload.get("funding_interval_hours") or 1.0) or 1.0
        out[symbol] = {
            "mark": payload.get("mark"),
            "funding_rate": rate,
            "funding_interval_hours": interval,
            "funding_apr": rate * (24.0 * 365.0 / interval),
        }
    return out


def _estimate_funding(conn: sqlite3.Connection, snaps: list[dict[str, Any]]) -> tuple[float | None, str]:
    """Reconstruct funding cash impact from positions and market snapshots.

    Schema v1 does not persist paper ``funding_paid``. Positive result = net paid.
    """
    if not _table_exists(conn, "messages") or len(snaps) < 2:
        return None, "no funding series in schema v1"
    mrows = _rows(
        conn,
        "SELECT ts, payload FROM messages WHERE type='market.snapshot' ORDER BY ts ASC",
    )
    if not mrows:
        return None, "no market snapshots to reconstruct funding"
    markets: list[tuple[datetime, dict[str, Any]]] = []
    for r in mrows:
        ts = parse_dt(r["ts"])
        payload = _loads(r["payload"], {})
        if ts:
            markets.append((ts, payload))

    paid = 0.0
    used = 0
    for prev, cur in zip(snaps, snaps[1:]):
        t0 = parse_dt(prev["ts"])
        t1 = parse_dt(cur["ts"])
        if not t0 or not t1:
            continue
        dt_h = (t1 - t0).total_seconds() / 3600.0
        if dt_h <= 0:
            continue
        positions = _loads(prev["positions"], [])
        for p in positions:
            qty = float(p.get("qty") or 0.0)
            if abs(qty) < 1e-12:
                continue
            symbol = p.get("symbol")
            mark = float(p.get("mark") or 0.0)
            snap = _nearest_market(markets, symbol, t0)
            if not snap:
                continue
            rate = float(snap.get("funding_rate") or 0.0)
            interval = float(snap.get("funding_interval_hours") or 1.0) or 1.0
            payment = -qty * mark * rate * (dt_h / interval)
            paid -= payment
            used += 1
    if used == 0:
        return None, "could not reconstruct funding"
    return paid, "estimated from positions × funding rate"


def _nearest_market(
    markets: list[tuple[datetime, dict[str, Any]]], symbol: str, ts: datetime
) -> dict[str, Any] | None:
    best = None
    best_dt = None
    for mts, payload in markets:
        if payload.get("symbol") != symbol:
            continue
        delta = abs((mts - ts).total_seconds())
        if best_dt is None or delta < best_dt:
            best_dt = delta
            best = payload
        if mts > ts and best is not None:
            break
    return best


def _universe(run: dict[str, Any] | None, positions: list[dict[str, Any]]) -> list[str]:
    symbols: list[str] = []
    cfg = _loads((run or {}).get("config_json"), {})
    if isinstance(cfg, dict):
        raw = cfg.get("symbols") or []
        if isinstance(raw, str):
            raw = [s.strip() for s in raw.split(",") if s.strip()]
        if isinstance(raw, (list, tuple)):
            symbols.extend(str(s) for s in raw if s)
    for p in positions:
        if p.get("symbol") and p["symbol"] not in symbols:
            symbols.append(p["symbol"])
    if not symbols:
        symbols = ["AAPL-PERP", "NVDA-PERP", "TSLA-PERP"]
    return symbols


def _latest_by_symbol(conn: sqlite3.Connection, msg_type: str) -> dict[str, dict[str, Any]]:
    if not _table_exists(conn, "messages"):
        return {}
    rows = _rows(
        conn,
        "SELECT ts, payload FROM messages WHERE type=? ORDER BY ts DESC LIMIT 240",
        (msg_type,),
    )
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        payload = _loads(r["payload"], {})
        symbol = payload.get("symbol")
        if not symbol or symbol in out:
            continue
        payload = dict(payload)
        payload["ts"] = r["ts"]
        out[str(symbol)] = payload
    return out


def _live_charts(
    conn: sqlite3.Connection,
    symbols: list[str],
    positions: list[dict[str, Any]],
) -> dict[str, Any]:
    by_pos = {p["symbol"]: p for p in positions}
    bars_by_symbol = _latest_bars(conn)
    marks_by_symbol = _mark_series(conn)
    agent_levels = _agent_levels(conn)
    charts: dict[str, Any] = {}
    for symbol in symbols:
        marks = marks_by_symbol.get(symbol) or []
        candles = candles_from_marks(marks, bucket_sec=300)
        interval = "5m"
        if len(candles) < 12:
            daily = bars_by_symbol.get(symbol) or []
            if daily:
                candles = daily
                interval = "1d"
        charts[symbol] = pack_chart(
            symbol=symbol,
            candles=candles,
            position=by_pos.get(symbol),
            agent_levels=agent_levels.get(symbol, []),
            interval=interval,
        )
    return charts


def _latest_bars(conn: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
    if not _table_exists(conn, "messages"):
        return {}
    rows = _rows(
        conn,
        "SELECT payload FROM messages WHERE type='market.bars' ORDER BY ts DESC LIMIT 60",
    )
    out: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        payload = _loads(r["payload"], {})
        symbol = payload.get("symbol")
        if not symbol or symbol in out:
            continue
        out[str(symbol)] = normalize_bars(payload.get("bars") or [])
    return out


def _mark_series(conn: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
    if not _table_exists(conn, "messages"):
        return {}
    rows = _rows(
        conn,
        "SELECT ts, payload FROM messages WHERE type='market.snapshot' ORDER BY ts ASC",
    )
    out: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        payload = _loads(r["payload"], {})
        symbol = payload.get("symbol")
        if not symbol:
            continue
        rate = float(payload.get("funding_rate") or 0.0)
        interval = float(payload.get("funding_interval_hours") or 1.0) or 1.0
        out.setdefault(str(symbol), []).append(
            {
                "ts": payload.get("ts") or r["ts"],
                "mark": payload.get("mark"),
                "funding_apr": rate * (24.0 * 365.0 / interval),
                "volume": 0.0,
            }
        )
    return out


def _agent_levels(conn: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
    if not _table_exists(conn, "messages"):
        return {}
    placeholders = ",".join("?" for _ in LEVEL_TYPES)
    rows = _rows(
        conn,
        f"SELECT ts, type, source, payload FROM messages WHERE type IN ({placeholders}) ORDER BY ts DESC LIMIT 200",
        LEVEL_TYPES,
    )
    out: dict[str, list[dict[str, Any]]] = {}
    seen: set[tuple[str, str, float]] = set()
    for r in rows:
        payload = _loads(r["payload"], {})
        for lv in extract_levels(payload, ts=r["ts"], source=r["source"] or r["type"]):
            symbol = str(lv["symbol"])
            key = (symbol, str(lv["label"]), round(float(lv["price"]), 4))
            if key in seen:
                continue
            seen.add(key)
            out.setdefault(symbol, []).append(lv)
    return out


def _signal_tape(
    conn: sqlite3.Connection,
    run: dict[str, Any] | None,
    positions: list[dict[str, Any]],
    limits: dict[str, float],
) -> list[dict[str, Any]]:
    sentiment = _latest_by_symbol(conn, "signal.sentiment")
    flow = _latest_by_symbol(conn, "signal.flow")
    symbols = _universe(run, positions)
    for symbol in list(sentiment) + list(flow):
        if symbol not in symbols:
            symbols.append(symbol)
    return [
        fuse_row(symbol=symbol, sentiment=sentiment.get(symbol), flow=flow.get(symbol), limits=limits)
        for symbol in symbols
    ]


def _recent_signals(conn: sqlite3.Connection, limit: int = 16) -> list[dict[str, Any]]:
    if not _table_exists(conn, "messages"):
        return []
    rows = _rows(
        conn,
        "SELECT ts, type, source, payload FROM messages "
        "WHERE type IN ('signal.sentiment','signal.flow') ORDER BY ts DESC LIMIT ?",
        (limit,),
    )
    out = []
    for r in rows:
        payload = _loads(r["payload"], {})
        kind = "sentiment" if r["type"] == "signal.sentiment" else "flow"
        bias = payload.get("bias")
        if kind == "sentiment":
            summary = (
                f"bias {float(bias):+.2f}  conf {float(payload.get('confidence') or 0):.2f}  "
                f"n={payload.get('n_items', 'n/a')}  horizon {payload.get('horizon_days', 'n/a')}d"
            )
            confidence = payload.get("confidence")
            crowded = payload.get("crowded_score")
        else:
            apr = float(payload.get("funding_apr") or 0.0)
            summary = (
                f"funding {apr:.1%} APR  basis {float(payload.get('basis_bps') or 0):+.1f} bp  "
                f"OI {float(payload.get('oi_change_pct') or 0):+.1%}"
            )
            confidence = None
            crowded = None
        out.append(
            {
                "ts": r["ts"],
                "kind": kind,
                "symbol": payload.get("symbol") or "n/a",
                "source": r["source"],
                "bias": bias,
                "confidence": confidence,
                "crowded_score": crowded,
                "summary": summary,
            }
        )
    return out


def _recent_decisions(conn: sqlite3.Connection, limit: int = 12) -> list[dict[str, Any]]:
    if not _table_exists(conn, "decisions"):
        return []
    rows = _rows(conn, "SELECT * FROM decisions ORDER BY ts DESC LIMIT ?", (limit,))
    out = []
    for r in rows:
        out.append(
            {
                "ts": r["ts"],
                "symbol": r["symbol"],
                "kind": r["kind"],
                "verdict": r["verdict"],
                "requested_qty": r["requested_qty"],
                "approved_qty": r["approved_qty"],
                "mark": r["mark"],
                "reasons": _loads(r["reasons"], []),
            }
        )
    return out


def _recent_fills(conn: sqlite3.Connection, limit: int = 12) -> list[dict[str, Any]]:
    if not _table_exists(conn, "fills"):
        return []
    rows = _rows(conn, "SELECT ts, symbol, side, qty, price FROM fills ORDER BY ts DESC LIMIT ?", (limit,))
    return [
        {
            "ts": r["ts"],
            "symbol": r["symbol"],
            "side": r["side"],
            "qty": r["qty"],
            "price": r["price"],
        }
        for r in rows
    ]


def _recent_events(conn: sqlite3.Connection, limit: int = 12) -> list[dict[str, Any]]:
    if not _table_exists(conn, "events"):
        return []
    rows = _rows(conn, "SELECT ts, level, event, detail FROM events ORDER BY ts DESC LIMIT ?", (limit,))
    out = []
    for r in rows:
        detail = _loads(r["detail"], {})
        if isinstance(detail, dict):
            text = ", ".join(f"{k}={v}" for k, v in detail.items()) if detail else r["event"]
        else:
            text = str(detail)
        out.append({"ts": r["ts"], "level": r["level"], "event": r["event"], "detail": text})
    return out
