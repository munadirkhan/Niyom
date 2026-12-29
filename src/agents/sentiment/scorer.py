"""Per-post scoring.

``VaderScorer`` (default) returns the VADER compound score in [-1, +1]
(Hutto & Gilbert, ICWSM 2014). VADER's lexicon is general social-media English,
so finance words like "beats", "downgraded" or "misses" are weak or missing.
``FINANCE_LEXICON`` adds a small set of market terms on VADER's own valence scale
(-4..+4). Pass ``finance_terms=False`` for stock VADER.

``LexiconScorer`` is a dependency-free fallback, used only if configured explicitly.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod

# Additions/overrides to VADER's lexicon (valence on VADER's -4..+4 scale).
FINANCE_LEXICON: dict[str, float] = {
    "beat": 1.5, "beats": 1.5, "surge": 2.0, "surges": 2.0, "soar": 2.2, "soars": 2.2, "rally": 1.8,
    "rallies": 1.8, "upgrade": 1.8, "upgraded": 1.8, "outperform": 1.6, "bullish": 2.0, "breakout": 1.4,
    "buyback": 1.2, "record": 1.0, "raises": 1.0, "tops": 1.2, "rebound": 1.4, "rebounds": 1.4, "moon": 1.5,
    "miss": -1.5, "misses": -1.5, "missed": -1.5, "plunge": -2.2, "plunges": -2.2, "slump": -1.8,
    "slumps": -1.8, "downgrade": -1.8, "downgraded": -1.8, "underperform": -1.6, "bearish": -2.0,
    "probe": -1.2, "lawsuit": -1.5, "recall": -1.2, "layoffs": -1.5, "tumble": -1.8, "tumbles": -1.8,
    "sinks": -1.6, "dump": -1.5, "dumping": -1.5, "bagholder": -1.5, "bagholders": -1.5, "halted": -1.2,
    "bankruptcy": -3.0, "dilution": -1.4, "warns": -1.3,
}


class HeadlineScorer(ABC):
    @abstractmethod
    def score(self, text: str) -> float | None:
        """Return a polarity in [-1, 1], or None if the text carries no signal."""


class VaderScorer(HeadlineScorer):
    def __init__(self, finance_terms: bool = True) -> None:
        try:
            from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer
        except ImportError as exc:  # pragma: no cover - dependency declared in pyproject
            raise RuntimeError("vaderSentiment is required: pip install vaderSentiment") from exc
        self._sia = SentimentIntensityAnalyzer()
        if finance_terms:
            self._sia.lexicon.update(FINANCE_LEXICON)

    def score(self, text: str) -> float:
        return float(self._sia.polarity_scores(text)["compound"])


POSITIVE = {w for w, v in FINANCE_LEXICON.items() if v > 0} | {"gain", "gains", "jump", "jumps", "strong", "growth"}
NEGATIVE = {w for w, v in FINANCE_LEXICON.items() if v < 0} | {"fall", "falls", "drop", "drops", "weak", "loss"}
NEGATORS = {"not", "no", "never", "without", "fails", "failed"}
_WORD = re.compile(r"[a-z']+")


class LexiconScorer(HeadlineScorer):
    """Tiny count-based polarity. Fallback only: VADER is the default."""

    def score(self, text: str) -> float | None:
        words = _WORD.findall(text.lower())
        pos = neg = 0
        for i, w in enumerate(words):
            polarity = 1 if w in POSITIVE else (-1 if w in NEGATIVE else 0)
            if polarity == 0:
                continue
            if any(p in NEGATORS for p in words[max(0, i - 2):i]):
                polarity = -polarity
            pos, neg = (pos + 1, neg) if polarity > 0 else (pos, neg + 1)
        if pos + neg == 0:
            return None
        return (pos - neg) / (pos + neg)
