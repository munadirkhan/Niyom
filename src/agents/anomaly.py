"""Bar anomaly detection, used as a RISK INPUT only (it lowers conviction, never opens a trade).

Rules, evaluated on the last two daily bars:
  * |close-to-close return| > 10%
  * volume > 3x the trailing 20-bar average
  * |open gap vs previous close| > 5%
  A rule at its threshold gives severity 0.5, rising linearly to 1.0 at 2x threshold.

Isolation Forest (optional, needs scikit-learn): fit on the recent window of bar
features [log return, gap, log volume ratio, range/close]. The latest bar's
anomaly rank above the 90th percentile maps to [0, 1] and is weighted by
``iforest_weight``. Without scikit-learn, the rules still run and the result is
flagged ``iforest_unavailable``.

severity = max(rule severities, iforest_weight * iforest severity)
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from src.adapters.types import Bar


@dataclass(frozen=True)
class AnomalyParams:
    return_threshold: float = 0.10
    volume_multiple: float = 3.0
    gap_threshold: float = 0.05
    volume_lookback: int = 20
    iforest_window: int = 60
    iforest_min_bars: int = 30
    iforest_weight: float = 0.6
    iforest_seed: int = 0
    use_iforest: bool = True


@dataclass(frozen=True)
class AnomalyResult:
    severity: float
    flags: list[str] = field(default_factory=list)
    details: dict[str, float] = field(default_factory=dict)


def _rule(x: float, threshold: float) -> float:
    if x < threshold:
        return 0.0
    return min(1.0, 0.5 + 0.5 * (x / threshold - 1.0))


def volume_ratio(bars: list[Bar], idx: int, lookback: int) -> float | None:
    prior = [b.volume for b in bars[max(0, idx - lookback):idx] if b.volume > 0]
    if len(prior) < max(5, lookback // 2) or bars[idx].volume <= 0:
        return None
    return bars[idx].volume / (sum(prior) / len(prior))


def bar_features(bars: list[Bar], lookback: int) -> list[list[float]]:
    rows = []
    for i in range(1, len(bars)):
        prev, b = bars[i - 1], bars[i]
        if prev.close <= 0 or b.close <= 0:
            continue
        vr = volume_ratio(bars, i, lookback) or 1.0
        rows.append([math.log(b.close / prev.close), b.open / prev.close - 1.0, math.log(max(vr, 1e-6)),
                     (b.high - b.low) / b.close])
    return rows


def detect(bars: list[Bar], params: AnomalyParams | None = None) -> AnomalyResult:
    p = params or AnomalyParams()
    if len(bars) < 2:
        return AnomalyResult(0.0, ["insufficient_bars"])
    flags: list[str] = []
    details: dict[str, float] = {}
    rule_sev = 0.0
    for idx in (len(bars) - 1, len(bars) - 2):
        if idx < 1:
            continue
        prev, b = bars[idx - 1], bars[idx]
        if prev.close <= 0:
            continue
        ret = abs(b.close / prev.close - 1.0)
        gap = abs(b.open / prev.close - 1.0)
        vr = volume_ratio(bars, idx, p.volume_lookback)
        checks = [("abs_return", ret, p.return_threshold), ("gap", gap, p.gap_threshold)]
        if vr is not None:
            checks.append(("volume_spike", vr, p.volume_multiple))
        for name, x, thr in checks:
            s = _rule(x, thr)
            if s > 0:
                flags.append(f"{name}>{thr:g}")
                rule_sev = max(rule_sev, s)
                details[name] = max(details.get(name, 0.0), round(x, 6))

    if_sev = 0.0
    if p.use_iforest:
        rows = bar_features(bars[-(p.iforest_window + 1):], p.volume_lookback)
        if len(rows) >= p.iforest_min_bars:
            try:
                from sklearn.ensemble import IsolationForest
            except ImportError:
                flags.append("iforest_unavailable")
            else:
                model = IsolationForest(n_estimators=100, random_state=p.iforest_seed).fit(rows)
                scores = model.score_samples(rows)  # lower = more anomalous
                latest = scores[-1]
                rank = sum(1 for s in scores if s > latest) / len(scores)  # share of bars less anomalous
                if_sev = max(0.0, min(1.0, (rank - 0.90) / 0.10))
                details["iforest_rank"] = round(rank, 4)
                if if_sev > 0:
                    flags.append("iforest")
        else:
            flags.append("iforest_insufficient_bars")

    severity = max(rule_sev, p.iforest_weight * if_sev)
    return AnomalyResult(round(severity, 4), sorted(set(flags)), details)
