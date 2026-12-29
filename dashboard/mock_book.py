"""Deterministic mock book for the desk when SQLite is missing or empty.

Numbers are synthetic. The UI marks this source as SIM.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

from dashboard.chart import mock_candles, pack_chart
from dashboard.tape import fuse_row, size_pct

_MOCK_ANCHOR: datetime | None = None


def _anchor(now: datetime) -> datetime:
    """Keep mock agent clocks still between activity ticks so heartbeats do not jitter."""
    global _MOCK_ANCHOR
    if _MOCK_ANCHOR is None:
        _MOCK_ANCHOR = now.replace(microsecond=0)
    return _MOCK_ANCHOR

LIMITS = {
    "max_position_pct": 0.60,
    "min_conviction": 0.35,
    "size_floor_pct": 0.20,
    "size_ceiling_pct": 0.60,
    "max_leverage": 2.0,
    "max_hold_days": 5.0,
    "daily_loss_stop_pct": 0.03,
}


def _iso(ts: datetime) -> str:
    return ts.astimezone(timezone.utc).isoformat()


def _curve(now: datetime, start_equity: float, end_equity: float, points: int = 186) -> list[dict[str, Any]]:
    """Two-session equity path ending at ``end_equity``. Shape is stable across polls."""
    out: list[dict[str, Any]] = []
    span = timedelta(minutes=5)
    t0 = now - span * (points - 1)
    for i in range(points):
        x = i / (points - 1)
        wave = (
            0.55 * math.sin(x * math.pi * 1.15)
            + 0.22 * math.sin(x * math.pi * 4.2 + 0.4)
            + 0.08 * math.sin(x * math.pi * 11.0)
        )
        dip = -0.018 * math.exp(-((x - 0.37) ** 2) / 0.012) - 0.011 * math.exp(-((x - 0.71) ** 2) / 0.008)
        level = start_equity + (end_equity - start_equity) * x + (end_equity - start_equity) * 0.35 * wave + start_equity * dip
        if i == points - 1:
            level = end_equity
        ts = t0 + span * i
        out.append({"ts": _iso(ts), "equity": round(level, 2)})
    return out


def _signal_inputs(now: datetime) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    clock = _anchor(now)
    sentiment = {
        "AAPL-PERP": {
            "ts": _iso(clock - timedelta(minutes=4, seconds=51)),
            "symbol": "AAPL-PERP",
            "bias": 0.52,
            "confidence": 0.71,
            "crowded_score": 0.12,
            "n_items": 14,
            "horizon_days": 3,
        },
        "NVDA-PERP": {
            "ts": _iso(clock - timedelta(minutes=2, seconds=14)),
            "symbol": "NVDA-PERP",
            "bias": 0.61,
            "confidence": 0.76,
            "crowded_score": 0.22,
            "n_items": 21,
            "horizon_days": 2,
        },
        "TSLA-PERP": {
            "ts": _iso(clock - timedelta(minutes=7, seconds=3)),
            "symbol": "TSLA-PERP",
            "bias": -0.47,
            "confidence": 0.63,
            "crowded_score": 0.08,
            "n_items": 19,
            "horizon_days": 1,
        },
    }
    flow = {
        "AAPL-PERP": {
            "ts": _iso(clock - timedelta(minutes=4, seconds=48)),
            "symbol": "AAPL-PERP",
            "bias": 0.48,
            "funding_apr": 0.084,
            "basis_bps": 4.8,
            "oi_change_pct": -0.006,
            "anomaly_severity": 0.04,
        },
        "NVDA-PERP": {
            "ts": _iso(clock - timedelta(minutes=2, seconds=11)),
            "symbol": "NVDA-PERP",
            "bias": 0.44,
            "funding_apr": 0.162,
            "basis_bps": 11.4,
            "oi_change_pct": 0.021,
            "anomaly_severity": 0.08,
        },
        "TSLA-PERP": {
            "ts": _iso(clock - timedelta(minutes=6, seconds=58)),
            "symbol": "TSLA-PERP",
            "bias": -0.39,
            "funding_apr": -0.071,
            "basis_bps": -9.2,
            "oi_change_pct": 0.014,
            "anomaly_severity": 0.05,
        },
    }
    return sentiment, flow


def _mock_charts(
    now: datetime,
    positions: list[dict[str, Any]],
    flow: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    clock = _anchor(now)
    agent_levels = {
        "AAPL-PERP": [
            {"symbol": "AAPL-PERP", "price": 224.80, "label": "SENT SUP", "kind": "agent", "source": "sentiment", "ts": _iso(clock - timedelta(minutes=4, seconds=51))},
            {"symbol": "AAPL-PERP", "price": 232.10, "label": "FLOW RES", "kind": "agent", "source": "flow", "ts": _iso(clock - timedelta(minutes=4, seconds=48))},
        ],
        "NVDA-PERP": [
            {"symbol": "NVDA-PERP", "price": 136.40, "label": "SENT SUP", "kind": "agent", "source": "sentiment", "ts": _iso(clock - timedelta(minutes=2, seconds=14))},
            {"symbol": "NVDA-PERP", "price": 143.25, "label": "FLOW RES", "kind": "agent", "source": "flow", "ts": _iso(clock - timedelta(minutes=2, seconds=11))},
        ],
        "TSLA-PERP": [
            {"symbol": "TSLA-PERP", "price": 418.60, "label": "SENT RES", "kind": "agent", "source": "sentiment", "ts": _iso(clock - timedelta(minutes=7, seconds=3))},
            {"symbol": "TSLA-PERP", "price": 404.20, "label": "FLOW SUP", "kind": "agent", "source": "flow", "ts": _iso(clock - timedelta(minutes=6, seconds=58))},
        ],
    }
    by_pos = {p["symbol"]: p for p in positions}
    charts = {}
    for symbol, pos in by_pos.items():
        candles = mock_candles(
            now,
            end_price=float(pos["mark"]),
            seed=float(pos["mark"]),
            funding_apr=float(flow[symbol]["funding_apr"]),
        )
        charts[symbol] = pack_chart(
            symbol=symbol,
            candles=candles,
            position=pos,
            agent_levels=agent_levels.get(symbol, []),
            interval="5m",
        )
    return charts


def _tick_mock_activity(now: datetime, snap: dict[str, Any]) -> None:
    """Advance mock agent prints on a 12s clock so the desk can show quiet activity."""
    bucket = int(now.timestamp()) // 12
    phase = bucket % 4
    agents = ("sentiment", "flow", "risk", "execution")
    agent = agents[phase]
    tick_ts = datetime.fromtimestamp(bucket * 12, tz=timezone.utc)
    iso = tick_ts.isoformat()
    symbols = ["AAPL-PERP", "NVDA-PERP", "TSLA-PERP"]
    symbol = symbols[bucket % 3]
    tape = {row["symbol"]: row for row in snap.get("signal_tape") or []}
    row = tape.get(symbol) or {}

    if agent == "sentiment":
        snap.setdefault("signals", []).insert(
            0,
            {
                "ts": iso,
                "kind": "sentiment",
                "symbol": symbol,
                "source": "sentiment",
                "bias": row.get("sentiment_bias"),
                "confidence": row.get("sentiment_confidence"),
                "crowded_score": row.get("crowded_score"),
                "summary": f"bias {float(row.get('sentiment_bias') or 0):+.2f}  crowd {float(row.get('crowded_score') or 0):.2f}",
            },
        )
    elif agent == "flow":
        crowd = float(row.get("crowded_score") or 0)
        snap.setdefault("signals", []).insert(
            0,
            {
                "ts": iso,
                "kind": "flow",
                "symbol": symbol,
                "source": "flow",
                "bias": row.get("flow_bias"),
                "confidence": None,
                "crowded_score": crowd,
                "summary": f"crowd {crowd:.2f}  funding {float(row.get('funding_apr') or 0):.1%} APR",
            },
        )
    elif agent == "risk":
        weight = 0.0
        for p in snap.get("positions") or []:
            if p.get("symbol") == symbol:
                weight = float(p.get("weight") or 0)
        snap.setdefault("decisions", []).insert(
            0,
            {
                "ts": iso,
                "symbol": symbol,
                "kind": "rebalance",
                "verdict": "resize" if weight else "approve",
                "requested_qty": 1.0,
                "approved_qty": 1.0,
                "mark": next((p.get("mark") for p in snap.get("positions") or [] if p.get("symbol") == symbol), None),
                "reasons": ["within_limits"],
            },
        )
        if weight and snap["decisions"][0]["mark"]:
            equity = float((snap.get("account") or {}).get("equity") or 1)
            snap["decisions"][0]["approved_qty"] = weight * equity / float(snap["decisions"][0]["mark"])
    else:
        mark = next((p.get("mark") for p in snap.get("positions") or [] if p.get("symbol") == symbol), None)
        snap.setdefault("fills", []).insert(
            0,
            {"ts": iso, "symbol": symbol, "side": "buy", "qty": 1.0, "price": mark},
        )

    charts = snap.get("charts") or {}
    chart = charts.get(symbol)
    if chart:
        nudge = ((bucket % 5) - 2) * 0.04
        for lv in chart.get("levels") or []:
            if lv.get("label") in {"SENT SUP", "SENT RES", "FLOW SUP", "FLOW RES"}:
                lv["price"] = round(float(lv["price"]) + nudge, 2)
                lv["ts"] = iso


def mock_snapshot(now: datetime | None = None, *, kill_engaged: bool = False) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    day_start = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
    start_equity = 100_000.00
    day_start_equity = 100_612.44
    equity = 101_847.32
    cash = 78_406.18
    funding_paid = 61.40

    sentiment, flow = _signal_inputs(now)
    tape = [
        fuse_row(symbol=symbol, sentiment=sentiment[symbol], flow=flow[symbol], limits=LIMITS)
        for symbol in ("AAPL-PERP", "NVDA-PERP", "TSLA-PERP")
    ]
    tape_by_symbol = {row["symbol"]: row for row in tape}

    marks = {
        "AAPL-PERP": {"entry": 227.15, "mark": 229.42, "opened": now - timedelta(days=1, hours=14, minutes=22), "fill": 0.972},
        "NVDA-PERP": {"entry": 138.20, "mark": 141.05, "opened": now - timedelta(hours=19, minutes=8), "fill": 0.981},
        "TSLA-PERP": {"entry": 412.80, "mark": 408.15, "opened": now - timedelta(days=4, hours=8, minutes=41), "fill": 0.964},
    }

    max_hold_days = LIMITS["max_hold_days"]
    holds = []
    enriched = []
    gross = 0.0
    for symbol, meta in marks.items():
        row = tape_by_symbol[symbol]
        target = size_pct(row["conviction"], min_conviction=LIMITS["min_conviction"],
                          floor=LIMITS["size_floor_pct"], ceiling=LIMITS["size_ceiling_pct"],
                          max_position_pct=LIMITS["max_position_pct"])
        weight = target * float(meta["fill"])
        mark = float(meta["mark"])
        entry = float(meta["entry"])
        qty = row["direction"] * weight * equity / mark
        notional = abs(qty * mark)
        upnl = qty * (mark - entry)
        opened = meta["opened"]
        age = (now - opened).total_seconds()
        remaining = max_hold_days * 86400.0 - age
        gross += notional
        side = "LONG" if qty > 0 else "SHORT"
        funding_apr = flow[symbol]["funding_apr"]
        enriched.append(
            {
                "symbol": symbol,
                "qty": round(qty, 3),
                "entry_price": entry,
                "mark": mark,
                "opened_at": _iso(opened),
                "funding_apr": funding_apr,
                "side": side,
                "notional": round(notional, 2),
                "upnl": round(upnl, 2),
                "upnl_pct": round(upnl / (abs(qty) * entry), 6) if entry and qty else 0.0,
                "weight": round(notional / equity, 6),
                "hold_age_sec": round(age, 1),
                "hold_remaining_sec": round(remaining, 1),
            }
        )
        holds.append(
            {
                "symbol": symbol,
                "side": side,
                "opened_at": _iso(opened),
                "age_sec": round(age, 1),
                "remaining_sec": round(remaining, 1),
                "max_hold_sec": max_hold_days * 86400.0,
            }
        )

    daily_pnl = equity - day_start_equity
    daily_pnl_pct = equity / day_start_equity - 1.0
    leverage = gross / equity

    signals = []
    for symbol in ("NVDA-PERP", "AAPL-PERP", "TSLA-PERP"):
        s = sentiment[symbol]
        f = flow[symbol]
        signals.append(
            {
                "ts": s["ts"],
                "kind": "sentiment",
                "symbol": symbol,
                "source": "sentiment",
                "bias": s["bias"],
                "confidence": s["confidence"],
                "crowded_score": s["crowded_score"],
                "summary": (
                    f"bias {s['bias']:+.2f}  conf {s['confidence']:.2f}  "
                    f"crowd {s['crowded_score']:.2f}  n={s['n_items']}"
                ),
            }
        )
        signals.append(
            {
                "ts": f["ts"],
                "kind": "flow",
                "symbol": symbol,
                "source": "flow",
                "bias": f["bias"],
                "confidence": None,
                "crowded_score": s["crowded_score"],
                "summary": (
                    f"funding {f['funding_apr']:.1%} APR  basis {f['basis_bps']:+.1f} bp  "
                    f"OI {f['oi_change_pct']:+.1%}  anom {f['anomaly_severity']:.2f}"
                ),
            }
        )

    clock = _anchor(now)
    decisions = [
        {
            "ts": _iso(clock - timedelta(minutes=3, seconds=2)),
            "symbol": "NVDA-PERP",
            "kind": "rebalance",
            "verdict": "approve",
            "requested_qty": 4.200,
            "approved_qty": 4.200,
            "mark": 141.02,
            "reasons": ["within_limits"],
        },
        {
            "ts": _iso(clock - timedelta(minutes=18, seconds=27)),
            "symbol": "AAPL-PERP",
            "kind": "rebalance",
            "verdict": "resize",
            "requested_qty": 6.800,
            "approved_qty": 3.150,
            "mark": 229.18,
            "reasons": ["max_leverage"],
        },
        {
            "ts": _iso(clock - timedelta(minutes=41, seconds=55)),
            "symbol": "TSLA-PERP",
            "kind": "rebalance",
            "verdict": "veto",
            "requested_qty": -3.000,
            "approved_qty": 0.0,
            "mark": 408.44,
            "reasons": ["reentry_cooldown"],
        },
        {
            "ts": _iso(clock - timedelta(hours=1, minutes=12)),
            "symbol": "AAPL-PERP",
            "kind": "rebalance",
            "verdict": "approve",
            "requested_qty": 2.050,
            "approved_qty": 2.050,
            "mark": 228.61,
            "reasons": ["within_limits"],
        },
        {
            "ts": _iso(clock - timedelta(hours=2, minutes=6)),
            "symbol": "NVDA-PERP",
            "kind": "rebalance",
            "verdict": "approve",
            "requested_qty": -1.400,
            "approved_qty": -1.400,
            "mark": 139.77,
            "reasons": ["reduce_only_close_leg"],
        },
    ]

    events = [
        {"ts": _iso(clock - timedelta(seconds=18)), "level": "info", "event": "heartbeat", "detail": "tick ok"},
        {"ts": _iso(clock - timedelta(minutes=3, seconds=1)), "level": "info", "event": "fill", "detail": "NVDA-PERP buy 4.200 @ 141.05"},
        {"ts": _iso(clock - timedelta(minutes=18, seconds=26)), "level": "warning", "event": "risk_resize", "detail": "AAPL-PERP resized 6.800 -> 3.150 (max_leverage)"},
        {"ts": _iso(clock - timedelta(minutes=41, seconds=54)), "level": "warning", "event": "risk_veto", "detail": "TSLA-PERP veto reentry_cooldown"},
        {"ts": _iso(day_start + timedelta(minutes=1)), "level": "info", "event": "day_open", "detail": f"start equity {day_start_equity:.2f}"},
    ]

    snap = {
        "source": "mock",
        "as_of": _iso(now),
        "book": {
            "mode": "paper",
            "run_id": "sim7c2a91e4",
            "status": "running",
            "started_at": _iso(now - timedelta(days=2, hours=3)),
            "heartbeat_age_sec": 14.0,
            "market_data": "MockMarketDataAdapter",
            "execution": "PaperExecutionAdapter",
            "symbols": ["AAPL-PERP", "NVDA-PERP", "TSLA-PERP"],
        },
        "kill": {
            "engaged": kill_engaged,
            "reason": "dashboard mock latch" if kill_engaged else "",
        },
        "account": {
            "equity": equity,
            "cash": cash,
            "gross_notional": round(gross, 2),
            "leverage": round(leverage, 4),
            "day_start_equity": day_start_equity,
            "daily_pnl": round(daily_pnl, 2),
            "daily_pnl_pct": round(daily_pnl_pct, 6),
            "funding_paid": funding_paid,
            "funding_note": "mock session total",
            "unrealized_pnl": round(sum(r["upnl"] for r in enriched), 2),
        },
        "risk": {
            **LIMITS,
            "daily_stop_triggered": False,
            "daily_loss_used": 0.0 if daily_pnl >= 0 else min(1.0, abs(daily_pnl_pct) / 0.03),
            "holds": holds,
        },
        "equity_curve": _curve(now, start_equity, equity),
        "positions": enriched,
        "charts": _mock_charts(now, enriched, flow),
        "signal_tape": tape,
        "signals": signals,
        "decisions": decisions,
        "events": events,
        "fills": [
            {
                "ts": _iso(clock - timedelta(minutes=3, seconds=1)),
                "symbol": "NVDA-PERP",
                "side": "buy",
                "qty": 4.200,
                "price": 141.05,
            }
        ],
        "limits_source": "config defaults",
    }
    _tick_mock_activity(now, snap)
    return snap
