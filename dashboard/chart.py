"""Chart series, VWAP, and agent/risk levels for the desk.

Live data comes from schema v1 messages (`market.bars`, `market.snapshot`, and
any future `chart.level` / `agent.level` payloads). The desk does not import
``src/``.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any


LEVEL_TYPES = ("chart.level", "agent.level", "signal.level")


def iso(ts: datetime) -> str:
    return ts.astimezone(timezone.utc).isoformat()


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    raw = str(value).replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def vwap(candles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    num = 0.0
    den = 0.0
    out = []
    for c in candles:
        typical = (float(c["high"]) + float(c["low"]) + float(c["close"])) / 3.0
        vol = max(0.0, float(c.get("volume") or 0.0))
        num += typical * vol
        den += vol
        out.append({"ts": c["ts"], "value": None if den <= 0 else round(num / den, 4)})
    return out


def candles_from_marks(points: list[dict[str, Any]], *, bucket_sec: int = 300) -> list[dict[str, Any]]:
    buckets: dict[int, dict[str, Any]] = {}
    order: list[int] = []
    for p in points:
        ts = parse_ts(p.get("ts"))
        mark = p.get("mark")
        if ts is None or mark is None:
            continue
        key = int(ts.timestamp()) // bucket_sec * bucket_sec
        px = float(mark)
        vol = float(p.get("volume") or 0.0)
        fund = p.get("funding_apr")
        if key not in buckets:
            buckets[key] = {
                "ts": iso(datetime.fromtimestamp(key, tz=timezone.utc)),
                "open": px,
                "high": px,
                "low": px,
                "close": px,
                "volume": vol,
                "funding_apr": fund,
            }
            order.append(key)
        else:
            bar = buckets[key]
            bar["high"] = max(bar["high"], px)
            bar["low"] = min(bar["low"], px)
            bar["close"] = px
            bar["volume"] = float(bar["volume"]) + vol
            if fund is not None:
                bar["funding_apr"] = fund
    return [buckets[k] for k in order]


def normalize_bars(raw_bars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for b in raw_bars:
        ts = b.get("ts")
        if not ts:
            continue
        try:
            out.append(
                {
                    "ts": ts,
                    "open": float(b["open"]),
                    "high": float(b["high"]),
                    "low": float(b["low"]),
                    "close": float(b["close"]),
                    "volume": float(b.get("volume") or 0.0),
                    "funding_apr": b.get("funding_apr"),
                }
            )
        except (KeyError, TypeError, ValueError):
            continue
    return out


def extract_levels(payload: dict[str, Any], *, ts: str | None, source: str) -> list[dict[str, Any]]:
    symbol = payload.get("symbol")
    rows: list[dict[str, Any]] = []
    raw_levels = payload.get("levels")
    if isinstance(raw_levels, list):
        for item in raw_levels:
            if isinstance(item, dict) and item.get("price") is not None:
                rows.append(_level_row(symbol or item.get("symbol"), item, ts=ts, source=source))
    elif payload.get("price") is not None:
        rows.append(_level_row(symbol, payload, ts=ts, source=source))
    return [r for r in rows if r.get("symbol") and r.get("price") is not None]


def _level_row(symbol: Any, item: dict[str, Any], *, ts: str | None, source: str) -> dict[str, Any]:
    try:
        price = float(item["price"])
    except (KeyError, TypeError, ValueError):
        price = None
    return {
        "symbol": None if symbol is None else str(symbol),
        "price": price,
        "label": str(item.get("label") or item.get("name") or "LEVEL"),
        "kind": str(item.get("kind") or "agent"),
        "source": str(item.get("source") or source),
        "ts": item.get("ts") or ts,
    }


def derived_levels(
    *,
    symbol: str,
    position: dict[str, Any] | None,
    candles: list[dict[str, Any]],
    vwap_series: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    levels: list[dict[str, Any]] = []
    if position and position.get("entry_price"):
        levels.append(
            {
                "symbol": symbol,
                "price": float(position["entry_price"]),
                "label": "ENTRY",
                "kind": "risk",
                "source": "position",
                "ts": position.get("opened_at"),
            }
        )
    if position and position.get("mark"):
        levels.append(
            {
                "symbol": symbol,
                "price": float(position["mark"]),
                "label": "MARK",
                "kind": "risk",
                "source": "position",
                "ts": None,
            }
        )
    if vwap_series and vwap_series[-1].get("value") is not None:
        levels.append(
            {
                "symbol": symbol,
                "price": float(vwap_series[-1]["value"]),
                "label": "VWAP",
                "kind": "indicator",
                "source": "chart",
                "ts": vwap_series[-1].get("ts"),
            }
        )
    if candles:
        hi = max(float(c["high"]) for c in candles)
        lo = min(float(c["low"]) for c in candles)
        levels.append({"symbol": symbol, "price": hi, "label": "SESS H", "kind": "session", "source": "chart", "ts": None})
        levels.append({"symbol": symbol, "price": lo, "label": "SESS L", "kind": "session", "source": "chart", "ts": None})
    return levels


def pack_chart(
    *,
    symbol: str,
    candles: list[dict[str, Any]],
    position: dict[str, Any] | None,
    agent_levels: list[dict[str, Any]],
    interval: str,
) -> dict[str, Any]:
    series = vwap(candles)
    funding = [{"ts": c["ts"], "value": c.get("funding_apr")} for c in candles]
    levels = derived_levels(symbol=symbol, position=position, candles=candles, vwap_series=series)
    seen = {(round(float(lv["price"]), 4), lv["label"]) for lv in levels}
    for lv in agent_levels:
        if lv.get("symbol") != symbol or lv.get("price") is None:
            continue
        key = (round(float(lv["price"]), 4), lv["label"])
        if key in seen:
            continue
        levels.append(lv)
        seen.add(key)
    last = candles[-1] if candles else None
    return {
        "symbol": symbol,
        "interval": interval,
        "candles": candles,
        "vwap": series,
        "funding": funding,
        "levels": levels,
        "last": None if last is None else last["close"],
        "change": None
        if not candles
        else round(float(candles[-1]["close"]) / float(candles[0]["open"]) - 1.0, 6),
    }


def mock_candles(
    now: datetime,
    *,
    end_price: float,
    seed: float,
    funding_apr: float,
    points: int = 156,
) -> list[dict[str, Any]]:
    """Stable 5-minute candles ending at ``end_price``."""
    span = timedelta(minutes=5)
    t0 = now - span * (points - 1)
    price = end_price * (0.972 + 0.01 * ((seed * 17) % 7) / 7.0)
    out: list[dict[str, Any]] = []
    for i in range(points):
        x = i / (points - 1)
        drift = (end_price - price) * 0.045
        wave = end_price * 0.0018 * (
            ((i * 13 + int(seed * 10)) % 9) - 4
        )
        shock = end_price * 0.006 * (1 if (i + int(seed * 3)) % 29 == 0 else 0) * (1 if seed > 200 else -1)
        open_px = price
        close_px = price + drift + wave + shock
        high = max(open_px, close_px) + end_price * (0.0012 + 0.0004 * ((i + int(seed)) % 5))
        low = min(open_px, close_px) - end_price * (0.0011 + 0.0003 * ((i * 3 + int(seed)) % 4))
        if i == points - 1:
            close_px = end_price
            high = max(high, close_px)
            low = min(low, close_px)
        vol = 18000 + 9000 * abs(((i * 7 + int(seed)) % 11) - 5) + (24000 if i > points - 18 else 0)
        fund = funding_apr + 0.012 * (((i * 5 + int(seed)) % 7) - 3) / 10.0
        ts = t0 + span * i
        out.append(
            {
                "ts": iso(ts),
                "open": round(open_px, 2),
                "high": round(high, 2),
                "low": round(low, 2),
                "close": round(close_px, 2),
                "volume": round(vol, 1),
                "funding_apr": round(fund, 6),
            }
        )
        price = close_px
    return out
