"""Local copies of the core combine and size rules.

The desk must not import ``src/``. Formulas match ``src/agents/combine.py`` and
``src/risk/sizing.py`` so the signal tape can reconstruct conviction and size
from logged sentiment and flow payloads.
"""

from __future__ import annotations

import math
from typing import Any

W_SENTIMENT = 0.45
W_FLOW = 0.55
CROWDED_PENALTY = 0.5
EXTREME_FUNDING_APR = 1.0
FUNDING_SOFT_FRAC = 0.5
ANOMALY_PENALTY = 1.0

HARD_MAX_POSITION_PCT = 0.60
DEFAULT_MIN_CONVICTION = 0.35
DEFAULT_SIZE_FLOOR = 0.20
DEFAULT_SIZE_CEILING = 0.60


def _sign(x: float) -> int:
    return 1 if x > 0 else (-1 if x < 0 else 0)


def _finite(value: Any) -> float | None:
    if value is None:
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(n):
        return None
    return n


def funding_factor(direction: int, funding_apr: float, extreme_apr: float, soft_frac: float) -> float:
    paying = funding_apr * direction
    soft = soft_frac * extreme_apr
    if paying <= soft:
        return 1.0
    return max(0.0, 1.0 - (paying - soft) / (extreme_apr - soft))


def combine(
    sentiment_bias: float | None,
    crowded_score: float,
    flow_bias: float | None,
    funding_apr: float,
    anomaly_severity: float,
) -> dict[str, Any]:
    sent = _finite(sentiment_bias)
    flow = _finite(flow_bias)
    crowd = max(0.0, min(1.0, _finite(crowded_score) or 0.0))
    fund = _finite(funding_apr) or 0.0
    anom = max(0.0, min(1.0, _finite(anomaly_severity) or 0.0))

    if sent is None or flow is None:
        return {
            "direction": 0,
            "conviction": 0.0,
            "combined": 0.0,
            "agreement": 0.0,
            "reason": "missing_signal",
        }

    ss, sf = _sign(sent), _sign(flow)
    combined = W_SENTIMENT * sent + W_FLOW * flow
    if ss == 0 or sf == 0 or ss != sf:
        return {
            "direction": 0,
            "conviction": 0.0,
            "combined": round(combined, 6),
            "agreement": 0.0,
            "reason": "signals_disagree" if ss and sf else "neutral_signal",
        }

    direction = _sign(combined)
    agreement = min(1.0, abs(combined))
    crowd_f = 1.0 - CROWDED_PENALTY * crowd
    fund_f = funding_factor(direction, fund, EXTREME_FUNDING_APR, FUNDING_SOFT_FRAC)
    anom_f = max(0.0, 1.0 - ANOMALY_PENALTY * anom)
    conviction = max(0.0, min(1.0, agreement * crowd_f * fund_f * anom_f))
    return {
        "direction": direction,
        "conviction": round(conviction, 6),
        "combined": round(combined, 6),
        "agreement": round(agreement, 6),
        "reason": "agree",
    }


def size_pct(
    conviction: float | None,
    *,
    min_conviction: float = DEFAULT_MIN_CONVICTION,
    floor: float = DEFAULT_SIZE_FLOOR,
    ceiling: float = DEFAULT_SIZE_CEILING,
    max_position_pct: float = HARD_MAX_POSITION_PCT,
) -> float:
    if conviction is None or not math.isfinite(conviction) or conviction < min_conviction:
        return 0.0
    t = min(1.0, conviction)
    raw = floor + (ceiling - floor) * t
    return min(raw, ceiling, HARD_MAX_POSITION_PCT, max_position_pct)


def fuse_row(
    *,
    symbol: str,
    sentiment: dict[str, Any] | None,
    flow: dict[str, Any] | None,
    limits: dict[str, float] | None = None,
) -> dict[str, Any]:
    limits = limits or {}
    sent_bias = None if not sentiment else _finite(sentiment.get("bias"))
    flow_bias = None if not flow else _finite(flow.get("bias"))
    crowded = 0.0 if not sentiment else (_finite(sentiment.get("crowded_score")) or 0.0)
    funding_apr = None if not flow else _finite(flow.get("funding_apr"))
    anomaly = 0.0 if not flow else (_finite(flow.get("anomaly_severity")) or 0.0)
    fused = combine(sent_bias, crowded, flow_bias, funding_apr or 0.0, anomaly)
    conviction = fused["conviction"]
    target = size_pct(
        conviction,
        min_conviction=limits.get("min_conviction", DEFAULT_MIN_CONVICTION),
        floor=limits.get("size_floor_pct", DEFAULT_SIZE_FLOOR),
        ceiling=limits.get("size_ceiling_pct", DEFAULT_SIZE_CEILING),
        max_position_pct=limits.get("max_position_pct", HARD_MAX_POSITION_PCT),
    )
    ts = None
    if sentiment and sentiment.get("ts"):
        ts = sentiment["ts"]
    if flow and flow.get("ts") and (ts is None or str(flow["ts"]) > str(ts)):
        ts = flow["ts"]
    return {
        "ts": ts,
        "symbol": symbol,
        "sentiment_bias": sent_bias,
        "flow_bias": flow_bias,
        "crowded_score": None if not sentiment else round(crowded, 4),
        "conviction": conviction,
        "size_pct": round(target, 6),
        "direction": fused["direction"],
        "reason": fused["reason"],
        "funding_apr": funding_apr,
        "anomaly_severity": None if not flow else round(anomaly, 4),
        "sentiment_confidence": None if not sentiment else _finite(sentiment.get("confidence")),
    }
