"""Pure sentiment aggregation: scored posts -> bias, components, crowded_score.

Every component is normalized to [0, 1], or None when its inputs don't exist
(news headlines have no author or engagement). Nothing is imputed.

Hype is not a buy signal. Retail-attention studies find attention-driven price
pressure that later reverses (Da, Engelberg & Gao 2011; WSB/meme-stock studies,
see README "Research notes"). So ``crowded_score`` rises when posts are bunched
in time AND tone is extreme, and it is used only to *lower* conviction.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from src.agents.sentiment.sources import Post

VADER_NEUTRAL = 0.05  # conventional |compound| < 0.05 => neutral


@dataclass(frozen=True)
class FeatureParams:
    lookback_hours: float = 48.0
    half_life_hours: float = 12.0
    prior_weight: float = 3.0  # shrink bias toward 0 by this many "fresh neutral posts"
    post_count_ref: int = 100  # log-normalize post count against this many posts per lookback
    engagement_ref: float = 1000.0  # log-normalize mean engagement per post against this
    burst_hours: float = 3.0  # window for time concentration
    min_posts_for_concentration: int = 10  # shrink concentration on tiny samples
    extreme_compound: float = 0.5  # |mean compound| at which tone counts as fully extreme
    coverage_half: int = 10  # n at which coverage = 0.5


@dataclass(frozen=True)
class SentimentFeatures:
    n_posts: int
    bias: float
    mean_compound: float
    confidence: float
    crowded_score: float
    horizon_days: int
    components: dict[str, float | None]


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def time_concentration(times: list[datetime], window_hours: float, burst_hours: float, min_posts: int) -> float:
    """Excess share of posts in the busiest ``burst_hours`` window vs a uniform spread, in [0, 1]."""
    n = len(times)
    if n < 2 or window_hours <= burst_hours:
        return 0.0
    ts = sorted(times)
    span = timedelta(hours=burst_hours)
    best, j = 0, 0
    for i in range(n):  # two-pointer rolling window
        while ts[i] - ts[j] > span:
            j += 1
        best = max(best, i - j + 1)
    uniform = burst_hours / window_hours
    excess = _clamp((best / n - uniform) / (1 - uniform))
    return excess * min(1.0, n / min_posts)


def compute_features(scored: list[tuple[Post, float]], now: datetime, p: FeatureParams | None = None
                     ) -> SentimentFeatures:
    p = p or FeatureParams()
    n = len(scored)
    if n == 0:
        return SentimentFeatures(0, 0.0, 0.0, 0.0, 0.0, 1, {
            "post_count": 0.0, "mean_sentiment": None, "engagement": None, "author_diversity": None,
            "time_concentration": 0.0})

    compounds = [c for _, c in scored]
    mean_c = sum(compounds) / n

    num = den = 0.0
    for post, c in scored:
        age_h = max(0.0, (now - post.published_at).total_seconds() / 3600.0)
        w = 0.5 ** (age_h / p.half_life_hours)
        num += w * c
        den += w
    bias = _clamp(num / (den + p.prior_weight), -1.0, 1.0)

    polar = [c for c in compounds if abs(c) >= VADER_NEUTRAL]
    agree = (sum(1 for c in polar if (c > 0) == (bias > 0)) / len(polar)) if polar and bias else 0.0
    confidence = _clamp(n / (n + p.coverage_half) * agree)

    eng = [post.engagement for post, _ in scored if post.engagement is not None]
    authors = [post.author for post, _ in scored if post.author]
    tc = time_concentration([post.published_at for post, _ in scored], p.lookback_hours, p.burst_hours,
                            p.min_posts_for_concentration)
    components: dict[str, float | None] = {
        "post_count": _clamp(math.log1p(n) / math.log1p(p.post_count_ref)),
        "mean_sentiment": _clamp((mean_c + 1.0) / 2.0),
        "engagement": (_clamp(sum(math.log1p(max(0.0, e)) for e in eng) / len(eng) / math.log1p(p.engagement_ref))
                       if eng else None),
        "author_diversity": (len(set(authors)) / len(authors)) if authors else None,
        "time_concentration": tc,
    }

    extremity = _clamp(abs(mean_c) / p.extreme_compound)
    crowded = math.sqrt(tc * extremity)  # needs BOTH bunching and extreme tone

    horizon = 1 + round(abs(bias) * confidence * 6)
    horizon = int(_clamp(round(horizon * (1 - 0.5 * crowded)), 1, 7))  # hype fades fast
    return SentimentFeatures(n, round(bias, 4), round(mean_c, 4), round(confidence, 4), round(crowded, 4),
                             horizon, {k: (None if v is None else round(v, 4)) for k, v in components.items()})
