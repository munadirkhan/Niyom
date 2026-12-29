"""Post sources for the Sentiment agent: X, Reddit, Yahoo Finance headlines, and mock.

Contract: a source returns real posts or raises. There is no fallback to
generated data. The agent catches the exception, marks that source *missing*
for the run, and continues with the others. ``MockHeadlineSource`` exists only for
paper/tests, must be configured explicitly (``SENTIMENT_SOURCES=mock``), and labels
its posts ``source="mock"``.
"""

from __future__ import annotations

import base64
import json
import random
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from src.clock import Clock, ensure_utc, parse_dt, utcnow

USER_AGENT = "niyom/0.1"


class SourceUnavailable(RuntimeError):
    """Raised when a source cannot be used this run (missing credentials, HTTP error...)."""


@dataclass(frozen=True)
class Post:
    source: str
    ticker: str
    text: str
    published_at: datetime
    url: str = ""
    author: str | None = None  # None when the source has no author concept (news headlines)
    engagement: float | None = None  # likes+reposts+replies+quotes / upvotes+comments
    post_id: str = ""


Headline = Post  # backwards-compatible name


class HeadlineSource(ABC):
    name: str = "source"

    @abstractmethod
    def fetch(self, ticker: str, since: datetime) -> list[Post]:
        """Return posts about ``ticker`` published at or after ``since``. Raise on failure."""


def _http(url: str, timeout: float, headers: dict[str, str] | None = None, data: bytes | None = None) -> bytes:
    req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - fixed https endpoints
            return resp.read()
    except Exception as exc:  # normalize transport/HTTP errors
        raise SourceUnavailable(f"{type(exc).__name__}: {exc}") from exc


def mentions_ticker(text: str, ticker: str) -> bool:
    """Cashtag anywhere, or the bare ticker as an upper-case whole word."""
    return bool(re.search(rf"(\${re.escape(ticker)}\b)|(\b{re.escape(ticker.upper())}\b)", text))


# --------------------------------------------------------------------------------------
class YahooFinanceRSSSource(HeadlineSource):
    name = "yahoo"
    URL = "https://feeds.finance.yahoo.com/rss/2.0/headline?s={ticker}&region=US&lang=en-US"

    def __init__(self, timeout: float = 10.0) -> None:
        self.timeout = timeout

    def fetch(self, ticker: str, since: datetime) -> list[Post]:
        raw = _http(self.URL.format(ticker=urllib.parse.quote(ticker)), self.timeout)
        try:
            return [p for p in self.parse(raw, ticker) if p.published_at >= since]
        except ET.ParseError as exc:
            raise SourceUnavailable(f"bad RSS: {exc}") from exc

    @classmethod
    def parse(cls, raw: bytes, ticker: str) -> list[Post]:
        out: list[Post] = []
        for item in ET.fromstring(raw).iter("item"):
            title = (item.findtext("title") or "").strip()
            pub = item.findtext("pubDate")
            if not title or not pub:
                continue
            try:
                ts = ensure_utc(parsedate_to_datetime(pub))
            except (TypeError, ValueError):
                continue
            link = (item.findtext("link") or "").strip()
            out.append(Post(cls.name, ticker, title, ts, link, author=None, engagement=None,
                            post_id=(item.findtext("guid") or link or title)[:200]))
        return out


# --------------------------------------------------------------------------------------
class XRecentSearchSource(HeadlineSource):
    """X API v2 recent search. ``accounts`` (optional) restricts results to those handles."""

    name = "x"
    URL = "https://api.x.com/2/tweets/search/recent"

    def __init__(self, bearer_token: str, timeout: float = 10.0, max_results: int = 100,
                 accounts: Sequence[str] = ()) -> None:
        self.token = bearer_token
        self.timeout = timeout
        self.max_results = max(10, min(100, max_results))
        self.accounts = [a.lstrip("@") for a in accounts if a.strip()]

    def query(self, ticker: str) -> str:
        q = f"${ticker} lang:en -is:retweet"
        if self.accounts:
            q += " (" + " OR ".join(f"from:{a}" for a in self.accounts) + ")"
        return q

    def fetch(self, ticker: str, since: datetime) -> list[Post]:
        if not self.token:
            raise SourceUnavailable("X_BEARER_TOKEN not set")
        params = {
            "query": self.query(ticker),
            "max_results": str(self.max_results),
            "tweet.fields": "created_at,public_metrics,author_id",
            # recent search only covers the last 7 days
            "start_time": max(since, utcnow() - timedelta(days=6, hours=23)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        raw = _http(f"{self.URL}?{urllib.parse.urlencode(params)}", self.timeout,
                    {"Authorization": f"Bearer {self.token}"})
        try:
            return self.parse(raw, ticker)
        except (ValueError, KeyError) as exc:
            raise SourceUnavailable(f"bad X response: {exc}") from exc

    @classmethod
    def parse(cls, raw: bytes, ticker: str) -> list[Post]:
        data = json.loads(raw)
        if "errors" in data and not data.get("data"):
            raise SourceUnavailable(f"X API error: {str(data['errors'])[:200]}")
        out = []
        for tw in data.get("data", []) or []:
            text = (tw.get("text") or "").strip()
            created = tw.get("created_at")
            if not text or not created:
                continue
            m = tw.get("public_metrics") or {}
            eng = sum(float(m.get(k, 0) or 0) for k in ("like_count", "retweet_count", "reply_count", "quote_count"))
            out.append(Post(cls.name, ticker, text, parse_dt(created.replace("Z", "+00:00")),
                            f"https://x.com/i/web/status/{tw.get('id', '')}", author=tw.get("author_id"),
                            engagement=eng if m else None, post_id=str(tw.get("id", ""))))
        return out


# --------------------------------------------------------------------------------------
class RedditSearchSource(HeadlineSource):
    """Reddit search across a subreddit list, using app-only OAuth (client credentials)."""

    name = "reddit"
    TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
    SEARCH_URL = "https://oauth.reddit.com/r/{subs}/search"

    def __init__(self, client_id: str, client_secret: str, subreddits: Sequence[str], user_agent: str = USER_AGENT,
                 timeout: float = 10.0, limit: int = 100) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.subreddits = [s.strip().removeprefix("r/") for s in subreddits if s.strip()]
        self.user_agent = user_agent
        self.timeout = timeout
        self.limit = max(1, min(100, limit))
        self._token: tuple[str, float] | None = None

    def _auth(self) -> str:
        if self._token and self._token[1] > time.time() + 60:
            return self._token[0]
        basic = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
        raw = _http(self.TOKEN_URL, self.timeout, {"Authorization": f"Basic {basic}", "User-Agent": self.user_agent},
                    data=b"grant_type=client_credentials")
        try:
            d = json.loads(raw)
            self._token = (d["access_token"], time.time() + float(d.get("expires_in", 3600)))
        except (ValueError, KeyError) as exc:
            raise SourceUnavailable(f"reddit auth failed: {str(raw)[:200]}") from exc
        return self._token[0]

    def fetch(self, ticker: str, since: datetime) -> list[Post]:
        if not (self.client_id and self.client_secret):
            raise SourceUnavailable("REDDIT_CLIENT_ID / REDDIT_CLIENT_SECRET not set")
        if not self.subreddits:
            raise SourceUnavailable("REDDIT_SUBREDDITS is empty")
        params = {"q": f'"{ticker}" OR "${ticker}"', "restrict_sr": "on", "sort": "new", "t": "week",
                  "limit": str(self.limit), "raw_json": "1"}
        url = self.SEARCH_URL.format(subs="+".join(self.subreddits)) + "?" + urllib.parse.urlencode(params)
        raw = _http(url, self.timeout, {"Authorization": f"Bearer {self._auth()}", "User-Agent": self.user_agent})
        try:
            return [p for p in self.parse(raw, ticker) if p.published_at >= since]
        except (ValueError, KeyError) as exc:
            raise SourceUnavailable(f"bad reddit response: {exc}") from exc

    @classmethod
    def parse(cls, raw: bytes, ticker: str) -> list[Post]:
        out = []
        for child in json.loads(raw).get("data", {}).get("children", []):
            d = child.get("data", {})
            title = (d.get("title") or "").strip()
            body = (d.get("selftext") or "").strip()
            text = f"{title}. {body[:400]}" if body else title
            if not title or not mentions_ticker(text, ticker):  # reddit search is fuzzy
                continue
            author = d.get("author")
            out.append(Post(cls.name, ticker, text,
                            datetime.fromtimestamp(float(d["created_utc"]), tz=timezone.utc),
                            "https://www.reddit.com" + d.get("permalink", ""),
                            author=None if author in (None, "[deleted]") else author,
                            engagement=float(d.get("score", 0) or 0) + float(d.get("num_comments", 0) or 0),
                            post_id=str(d.get("id", ""))))
        return out


# --------------------------------------------------------------------------------------
class MockHeadlineSource(HeadlineSource):
    """Deterministic synthetic posts for paper runs and tests (always labelled ``mock``).

    ``bias_by_ticker`` pins a ticker's tone (-1..1). Otherwise tone drifts by
    (ticker, 3-day block). ``burst_tickers`` simulates hype: extra posts bunched
    into a 2h window from a handful of accounts with extreme tone.
    """

    name = "mock"
    POS = ["{t} beats earnings estimates", "{t} upgraded to buy by analysts", "{t} shares surge on strong demand",
           "{t} raises guidance after record quarter", "{t} rallies as outlook improves"]
    NEG = ["{t} misses revenue estimates", "{t} downgraded on weak outlook", "{t} shares plunge after guidance cut",
           "{t} faces probe, stock falls", "{t} slumps amid layoffs and lawsuit"]
    NEU = ["{t} to present at industry conference", "{t} announces date of quarterly report",
           "{t} board meeting scheduled"]
    HYPE = ["${t} TO THE MOON!!! best stock ever, huge gains", "${t} is going to explode, amazing rally, buy buy buy!!",
            "${t} squeeze incoming, incredible, love it!!!"]

    def __init__(self, clock: Clock, seed: int = 11, bias_by_ticker: dict[str, float] | None = None,
                 per_day: int = 12, burst_tickers: Sequence[str] = (), burst_posts: int = 40) -> None:
        self.clock = clock
        self.seed = seed
        self.bias_by_ticker = bias_by_ticker or {}
        self.per_day = per_day
        self.burst_tickers = set(burst_tickers)
        self.burst_posts = burst_posts

    def _tone(self, ticker: str, day: int) -> float:
        if ticker in self.bias_by_ticker:
            return self.bias_by_ticker[ticker]
        rng = random.Random(self.seed ^ zlib.crc32(f"{ticker}:{day // 3}".encode()))
        return rng.uniform(-0.9, 0.9)

    def fetch(self, ticker: str, since: datetime) -> list[Post]:
        now = self.clock.now()
        out: list[Post] = []
        for day in range(int(since.timestamp() // 86400), int(now.timestamp() // 86400) + 1):
            tone = self._tone(ticker, day)
            rng = random.Random(self.seed ^ zlib.crc32(f"{ticker}:{day}".encode()))
            for i in range(self.per_day):
                ts = datetime.fromtimestamp(day * 86400 + (i + 0.5) * 86400 / self.per_day, tz=timezone.utc)
                r = rng.random()
                p_pos = 0.15 + 0.7 * (tone + 1) / 2 * 0.85
                pool = self.POS if r < p_pos else (self.NEU if r < p_pos + 0.15 else self.NEG)
                eng = float(int(rng.lognormvariate(3, 1)))
                if since <= ts <= now:
                    out.append(Post(self.name, ticker, f"{rng.choice(pool).format(t=ticker)} (wire {day}-{i})", ts,
                                    author=f"user{rng.randint(1, 500)}", engagement=eng, post_id=f"{day}-{i}"))
        if ticker in self.burst_tickers:
            rng = random.Random(self.seed ^ zlib.crc32(f"burst:{ticker}".encode()))
            start = now - timedelta(hours=3)
            for i in range(self.burst_posts):
                ts = start + timedelta(minutes=rng.uniform(0, 120))
                if ts >= since:
                    out.append(Post(self.name, ticker, f"{rng.choice(self.HYPE).format(t=ticker)} #{i}", ts,
                                    author=f"pumper{rng.randint(1, 4)}", engagement=float(rng.randint(500, 5000)),
                                    post_id=f"burst-{i}"))
        return out
