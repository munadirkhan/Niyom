from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from src.adapters.types import Instrument
from src.agents.sentiment import (
    FeatureParams,
    LexiconScorer,
    MockHeadlineSource,
    Post,
    RedditSearchSource,
    SentimentAgent,
    SourceUnavailable,
    VaderScorer,
    XRecentSearchSource,
    YahooFinanceRSSSource,
    compute_features,
    time_concentration,
)
from src.bus.bus import MessageBus
from src.bus.messages import Message
from src.clock import SimClock
from src.config import SentimentConfig

NOW = datetime(2026, 3, 2, 15, tzinfo=timezone.utc)
INST = {"AAPL-PERP": Instrument("AAPL-PERP", "AAPL")}


def post(text: str, hours_ago: float = 1.0, author: str | None = "a", eng: float | None = 10.0, i: int = 0,
         source: str = "x") -> Post:
    return Post(source, "AAPL", text, NOW - timedelta(hours=hours_ago), author=author, engagement=eng,
                post_id=f"{source}-{i}-{text}")


def agent(sources=(), bus=None) -> SentimentAgent:
    return SentimentAgent(bus or MessageBus(), SimClock(NOW), list(sources), INST, SentimentConfig())


# --- VADER ------------------------------------------------------------------

def test_vader_compound_range_and_polarity():
    v = VaderScorer()
    pos = v.score("AAPL beats estimates, shares surge!")
    neg = v.score("AAPL misses estimates, shares plunge after downgrade")
    assert -1 <= neg < 0 < pos <= 1
    assert abs(v.score("AAPL schedules a conference call")) < 0.05


def test_finance_terms_strengthen_vader():
    assert VaderScorer(finance_terms=True).score("AAPL downgraded") < VaderScorer(finance_terms=False).score(
        "AAPL downgraded")


def test_lexicon_fallback_negation():
    assert LexiconScorer().score("Apple did not beat estimates") == -1.0


# --- components -------------------------------------------------------------

def test_components_are_normalized_and_none_when_unknown():
    scored = [(post(f"t{i}", i, author=f"u{i % 5}", eng=100), 0.5) for i in range(20)]
    f = compute_features(scored, NOW)
    for k, v in f.components.items():
        assert v is None or 0.0 <= v <= 1.0, k
    assert f.components["author_diversity"] == pytest.approx(5 / 20)
    headlines = [(post(f"h{i}", i, author=None, eng=None, source="yahoo"), 0.3) for i in range(5)]
    g = compute_features(headlines, NOW)
    assert g.components["author_diversity"] is None and g.components["engagement"] is None


def test_bias_shrinks_with_few_posts():
    one = compute_features([(post("x", 0.1), 0.9)], NOW)
    many = compute_features([(post(f"x{i}", 0.1), 0.9) for i in range(40)], NOW)
    assert 0 < one.bias < many.bias <= 0.9
    assert one.confidence < many.confidence


def test_time_concentration():
    even = [NOW - timedelta(hours=h) for h in range(0, 48, 2)]
    burst = [NOW - timedelta(minutes=m) for m in range(0, 120, 5)]
    assert time_concentration(even, 48, 3, 10) < 0.1
    assert time_concentration(burst, 48, 3, 10) > 0.9
    assert time_concentration(burst[:3], 48, 3, 10) <= 0.3  # tiny samples are shrunk


def test_crowded_needs_bunching_and_extreme_tone():
    burst_extreme = [(post(f"b{i}", i * 0.05), 0.95) for i in range(30)]
    burst_mild = [(post(f"m{i}", i * 0.05), 0.05) for i in range(30)]
    spread_extreme = [(post(f"s{i}", i * 1.6), 0.95) for i in range(30)]
    assert compute_features(burst_extreme, NOW).crowded_score > 0.8
    assert compute_features(burst_mild, NOW).crowded_score < 0.35
    assert compute_features(spread_extreme, NOW).crowded_score < 0.35


def test_horizon_is_1_to_7_days():
    for n, c in [(0, 0), (3, 0.2), (50, 0.95)]:
        f = compute_features([(post(f"p{i}", i * 0.5), c) for i in range(n)], NOW)
        assert 1 <= f.horizon_days <= 7


def test_mock_burst_is_flagged_crowded():
    clock = SimClock(NOW)
    calm = agent([MockHeadlineSource(clock, bias_by_ticker={"AAPL": 0.6})]).run()[0]
    hype = agent([MockHeadlineSource(clock, bias_by_ticker={"AAPL": 0.6}, burst_tickers=["AAPL"])]).run()[0]
    assert hype.crowded_score > calm.crowded_score + 0.3
    assert hype.components["author_diversity"] < calm.components["author_diversity"]


# --- sources ----------------------------------------------------------------

def test_failing_source_marked_missing_and_no_posts_invented():
    class Broken:
        name = "x"

        def fetch(self, ticker, since):
            raise SourceUnavailable("network down")

    bus = MessageBus()
    got: list[Message] = []
    bus.subscribe("*", got.append)
    clock = SimClock(NOW)
    sig = SentimentAgent(bus, clock, [Broken(), MockHeadlineSource(clock)], INST, SentimentConfig()).run()[0]
    assert sig.sources_missing == ["x"] and sig.sources_ok == ["mock"]
    assert sig.sources == ["mock"]  # every scored post came from a source that actually returned it
    assert any(m.payload.get("event") == "sentiment_source_missing" for m in got)

    only_broken = SentimentAgent(MessageBus(), clock, [Broken()], INST, SentimentConfig()).run()[0]
    assert only_broken.n_items == 0 and only_broken.bias == 0 and only_broken.sources == []


def test_sources_without_credentials_raise_unavailable():
    since = NOW - timedelta(days=1)
    with pytest.raises(SourceUnavailable):
        XRecentSearchSource("").fetch("AAPL", since)
    with pytest.raises(SourceUnavailable):
        RedditSearchSource("", "", ["stocks"]).fetch("AAPL", since)


def test_yahoo_rss_parse():
    raw = b"""<?xml version="1.0"?><rss><channel>
      <item><title>Apple beats estimates</title><link>https://example.com/a</link>
        <pubDate>Mon, 02 Mar 2026 14:00:00 +0000</pubDate></item>
      <item><title></title><pubDate>Mon, 02 Mar 2026 14:00:00 +0000</pubDate></item>
    </channel></rss>"""
    items = YahooFinanceRSSSource.parse(raw, "AAPL")
    assert len(items) == 1 and items[0].author is None and items[0].engagement is None


def test_x_parse_engagement_and_author():
    raw = json.dumps({"data": [{"id": "1", "text": "$AAPL surges", "created_at": "2026-03-02T14:00:00.000Z",
                                "author_id": "42", "public_metrics": {"like_count": 5, "retweet_count": 2,
                                                                      "reply_count": 1, "quote_count": 0}}]})
    p = XRecentSearchSource.parse(raw.encode(), "AAPL")[0]
    assert p.author == "42" and p.engagement == 8 and p.published_at.tzinfo is not None


def test_x_query_with_accounts():
    q = XRecentSearchSource("t", accounts=["@unusual_whales", "StockMKTNewz"]).query("AAPL")
    assert q.startswith("$AAPL") and "from:unusual_whales OR from:StockMKTNewz" in q


def test_reddit_parse_filters_unrelated_and_deleted_authors():
    raw = json.dumps({"data": {"children": [
        {"data": {"id": "a", "title": "AAPL to the moon", "selftext": "", "author": "bob", "score": 10,
                  "num_comments": 5, "created_utc": NOW.timestamp(), "permalink": "/r/x/a"}},
        {"data": {"id": "b", "title": "I love apples", "selftext": "", "author": "eve", "score": 1,
                  "num_comments": 0, "created_utc": NOW.timestamp(), "permalink": "/r/x/b"}},
        {"data": {"id": "c", "title": "$AAPL earnings", "selftext": "thoughts?", "author": "[deleted]",
                  "score": 0, "num_comments": 2, "created_utc": NOW.timestamp(), "permalink": "/r/x/c"}},
    ]}})
    posts = RedditSearchSource.parse(raw.encode(), "AAPL")
    assert [p.post_id for p in posts] == ["a", "c"]
    assert posts[0].engagement == 15 and posts[1].author is None


def test_duplicate_posts_counted_once():
    p = post("AAPL surges", 0.5)
    assert agent().aggregate("AAPL-PERP", [p, p, p], NOW).n_items == 1


def test_signal_message_validates():
    sig = agent([MockHeadlineSource(SimClock(NOW))]).run()[0]
    assert Message.of(sig, source="sentiment", ts=NOW).parse() == sig


def test_feature_params_lookback_used():
    p = FeatureParams(lookback_hours=24)
    assert compute_features([(post("x", 1), 0.5)], NOW, p).n_posts == 1
