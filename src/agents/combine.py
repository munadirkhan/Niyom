"""Pure signal combination: sentiment + flow -> (direction, conviction).

    trade only if sign(sentiment_bias) == sign(flow_bias), both non-zero
    combined   = 0.45 * sentiment_bias + 0.55 * flow_bias
    direction  = sign(combined)
    agreement  = |combined|                              (in [0, 1])
    conviction = agreement * (1 - 0.5 * crowded_score)
               * funding_factor(direction, funding_apr)  (1 -> 0 as the paying side nears the extreme)
               * (1 - anomaly_severity)

When they disagree (or either is missing or zero), conviction = 0 and the name is
skipped, i.e. the target is flat. Size is then a risk-kernel decision
(``RiskLimits.size_pct``).
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class CombineParams:
    w_sentiment: float = 0.45
    w_flow: float = 0.55
    crowded_penalty: float = 0.5
    extreme_funding_apr: float = 1.0
    funding_soft_frac: float = 0.5  # penalty starts at 50% of the extreme threshold on the paying side
    anomaly_penalty: float = 1.0


@dataclass(frozen=True)
class Combination:
    direction: int
    conviction: float
    combined: float
    agreement: float
    reason: str
    factors: dict[str, float] = field(default_factory=dict)


def _sign(x: float) -> int:
    return 1 if x > 0 else (-1 if x < 0 else 0)


def funding_factor(direction: int, funding_apr: float, extreme_apr: float, soft_frac: float) -> float:
    paying = funding_apr * direction  # > 0 means this side pays funding
    soft = soft_frac * extreme_apr
    if paying <= soft:
        return 1.0
    return max(0.0, 1.0 - (paying - soft) / (extreme_apr - soft))


def combine(sentiment_bias: float | None, crowded_score: float, flow_bias: float | None, funding_apr: float,
            anomaly_severity: float, p: CombineParams | None = None) -> Combination:
    p = p or CombineParams()
    if sentiment_bias is None or flow_bias is None:
        return Combination(0, 0.0, 0.0, 0.0, "missing_signal")
    ss, sf = _sign(sentiment_bias), _sign(flow_bias)
    combined = p.w_sentiment * sentiment_bias + p.w_flow * flow_bias
    if ss == 0 or sf == 0 or ss != sf:
        return Combination(0, 0.0, round(combined, 6), 0.0, "signals_disagree" if ss and sf else "neutral_signal")

    direction = _sign(combined)
    agreement = min(1.0, abs(combined))
    crowd_f = 1.0 - p.crowded_penalty * max(0.0, min(1.0, crowded_score))
    fund_f = funding_factor(direction, funding_apr, p.extreme_funding_apr, p.funding_soft_frac)
    anom_f = max(0.0, 1.0 - p.anomaly_penalty * max(0.0, min(1.0, anomaly_severity)))
    conviction = max(0.0, min(1.0, agreement * crowd_f * fund_f * anom_f))
    return Combination(direction, round(conviction, 6), round(combined, 6), round(agreement, 6), "agree",
                       {"crowding": round(crowd_f, 6), "funding": round(fund_f, 6), "anomaly": round(anom_f, 6)})
