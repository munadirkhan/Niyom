"""Sentiment agent: X + Reddit + Yahoo posts -> VADER -> 1-7 day bias, components, crowded_score."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta

from src.adapters.types import Instrument
from src.agents.base import Agent
from src.agents.sentiment.features import FeatureParams, compute_features
from src.agents.sentiment.scorer import HeadlineScorer, VaderScorer
from src.agents.sentiment.sources import HeadlineSource, Post
from src.bus.bus import MessageBus
from src.bus.messages import SentimentSignal
from src.clock import Clock
from src.config import SentimentConfig


class SentimentAgent(Agent):
    name = "sentiment"

    def __init__(self, bus: MessageBus, clock: Clock, sources: list[HeadlineSource],
                 instruments: Mapping[str, Instrument], config: SentimentConfig,
                 scorer: HeadlineScorer | None = None) -> None:
        super().__init__(bus, clock)
        self.sources = sources
        self.instruments = instruments
        self.cfg = config
        self.scorer = scorer or VaderScorer()
        self.params = FeatureParams(lookback_hours=config.lookback_hours, half_life_hours=config.half_life_hours)
        self._last_run: datetime | None = None

    def due(self, now: datetime) -> bool:
        return self._last_run is None or (now - self._last_run).total_seconds() >= self.cfg.interval_sec

    def maybe_run(self) -> list[SentimentSignal]:
        return self.run() if self.due(self.clock.now()) else []

    def run(self) -> list[SentimentSignal]:
        now = self.clock.now()
        self._last_run = now
        since = now - timedelta(hours=self.cfg.lookback_hours)
        out = []
        for symbol, inst in self.instruments.items():
            posts: list[Post] = []
            ok: list[str] = []
            missing: list[str] = []
            for src in self.sources:
                try:
                    got = src.fetch(inst.underlying, since)
                except Exception as exc:  # mark missing; never substitute data
                    missing.append(src.name)
                    self.event("warning", "sentiment_source_missing", source=src.name, ticker=inst.underlying,
                               error=repr(exc)[:300])
                    continue
                ok.append(src.name)
                posts.extend(p for p in got if since <= p.published_at <= now)
            sig = self.aggregate(symbol, posts, now, ok=ok, missing=missing)
            self.emit(sig)
            out.append(sig)
        return out

    def aggregate(self, symbol: str, posts: list[Post], now: datetime, *, ok: list[str] | None = None,
                  missing: list[str] | None = None) -> SentimentSignal:
        seen: set[tuple[str, str]] = set()
        scored: list[tuple[Post, float]] = []
        for p in sorted(posts, key=lambda x: x.published_at, reverse=True):
            key = (p.source, p.post_id) if p.post_id else (p.source, p.text.lower().strip())
            if key in seen:
                continue
            seen.add(key)
            s = self.scorer.score(p.text)
            if s is not None:
                scored.append((p, max(-1.0, min(1.0, s))))

        f = compute_features(scored, now, self.params)
        top = [p.text[:160] for p, _ in sorted(scored, key=lambda t: -abs(t[1]))[:3]]
        return SentimentSignal(
            symbol=symbol, bias=f.bias, horizon_days=f.horizon_days, confidence=f.confidence, n_items=f.n_posts,
            as_of=now.isoformat(), expires_at=(now + timedelta(days=f.horizon_days)).isoformat(),
            crowded_score=f.crowded_score, components=f.components,
            sources=sorted({p.source for p, _ in scored}), sources_ok=sorted(ok or []),
            sources_missing=sorted(missing or []), top_headlines=top,
        )
