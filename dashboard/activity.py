"""Quiet agent activity for the desk: heartbeats and a short decision log.

Built from existing snapshot fields and schema v1 tables. Does not change
trading logic or invent a new store.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


AGENTS = ("sentiment", "flow", "risk", "execution")


def _short_symbol(symbol: str | None) -> str:
    if not symbol:
        return ""
    return str(symbol).replace("-PERP", "")


def _parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _age(now: datetime, ts: str | None) -> float | None:
    dt = _parse(ts)
    if dt is None:
        return None
    return max(0.0, (now - dt).total_seconds())


def _latest(rows: list[dict[str, Any]], pred) -> str | None:
    best_ts = None
    best_dt = None
    for row in rows:
        if not pred(row) or not row.get("ts"):
            continue
        dt = _parse(row.get("ts"))
        if dt is None:
            continue
        if best_dt is None or dt > best_dt:
            best_dt = dt
            best_ts = row.get("ts")
    return best_ts


def agent_status(now: datetime, snap: dict[str, Any]) -> dict[str, dict[str, Any]]:
    signals = snap.get("signals") or []
    decisions = snap.get("decisions") or []
    events = snap.get("events") or []
    fills = snap.get("fills") or []
    stamps = {
        "sentiment": _latest(signals, lambda r: r.get("kind") == "sentiment"),
        "flow": _latest(signals, lambda r: r.get("kind") == "flow"),
        "risk": _latest(decisions, lambda r: True),
        "execution": _latest(fills, lambda r: True)
        or _latest(events, lambda r: str(r.get("event") or "") == "fill"),
    }
    out = {}
    for name in AGENTS:
        ts = stamps.get(name)
        out[name] = {"ts": ts, "age_sec": None if ts is None else round(_age(now, ts) or 0.0, 1)}
    return out


def _decision_action(row: dict[str, Any], equity: float | None) -> str:
    symbol = _short_symbol(row.get("symbol"))
    verdict = str(row.get("verdict") or "")
    reasons = row.get("reasons") or []
    reason = reasons[0] if reasons else ""
    qty = row.get("approved_qty")
    mark = row.get("mark")
    if verdict == "veto":
        extra = f" — {reason.replace('_', ' ')}" if reason else ""
        return f"vetoed {symbol}{extra}".strip()
    if verdict == "resize" and qty is not None and mark and equity:
        pct = abs(float(qty) * float(mark)) / equity * 100.0
        return f"sized {symbol} to {pct:.0f}%"
    if verdict == "approve":
        return f"approved {symbol}".strip()
    return f"{verdict} {symbol}".strip()


def decision_log(snap: dict[str, Any], limit: int = 8) -> list[dict[str, Any]]:
    equity = (snap.get("account") or {}).get("equity")
    tape = {row.get("symbol"): row for row in snap.get("signal_tape") or []}
    rows: list[dict[str, Any]] = []

    for d in snap.get("decisions") or []:
        rows.append(
            {
                "ts": d.get("ts"),
                "agent": "Risk",
                "action": _decision_action(d, equity),
            }
        )

    for s in snap.get("signals") or []:
        agent = "Sentiment" if s.get("kind") == "sentiment" else "Flow"
        symbol = _short_symbol(s.get("symbol"))
        bias = s.get("bias")
        crowd = s.get("crowded_score")
        if crowd is None:
            crowd = (tape.get(s.get("symbol")) or {}).get("crowded_score")
        if crowd is None:
            summary = str(s.get("summary") or "")
            if "crowd " in summary:
                try:
                    crowd = float(summary.split("crowd ", 1)[1].split()[0])
                except (IndexError, ValueError):
                    crowd = None
        try:
            crowd = None if crowd is None else float(crowd)
        except (TypeError, ValueError):
            crowd = None
        if agent == "Flow" and crowd is not None and crowd >= 0.60:
            action = f"vetoed — crowded {crowd:.2f}"
        elif bias is None:
            action = f"printed {symbol}".strip()
        else:
            action = f"printed {symbol} {float(bias):+.2f}".strip()
        rows.append({"ts": s.get("ts"), "agent": agent, "action": action})

    for f in snap.get("fills") or []:
        symbol = _short_symbol(f.get("symbol"))
        rows.append({"ts": f.get("ts"), "agent": "Execution", "action": f"filled {symbol}".strip()})

    if not (snap.get("fills") or []):
        for e in snap.get("events") or []:
            if str(e.get("event") or "") != "fill":
                continue
            detail = str(e.get("detail") or "")
            symbol = _short_symbol(detail.split()[0] if detail else "")
            rows.append({"ts": e.get("ts"), "agent": "Execution", "action": f"filled {symbol}".strip()})

    rows = [r for r in rows if r.get("ts") and r.get("action")]
    rows.sort(key=lambda r: _parse(r["ts"]) or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    seen = set()
    out = []
    for r in rows:
        key = (r["ts"], r["agent"], r["action"])
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
        if len(out) >= limit:
            break
    return out


def pack_activity(now: datetime, snap: dict[str, Any]) -> dict[str, Any]:
    return {
        "agents": agent_status(now, snap),
        "log": decision_log(snap, 8),
    }
