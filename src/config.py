"""Settings loaded from environment variables (and an optional ``.env`` file).

Values already set in the process environment take precedence over ``.env``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from src.risk.limits import RiskLimits

MOCK_MARKET_DATA = "src.adapters.mock:MockMarketDataAdapter"
LIVE_ACK_VALUE = "I_UNDERSTAND_THIS_TRADES_REAL_MONEY"


class ConfigError(ValueError):
    pass


def load_dotenv(path: str | Path = ".env", environ: dict[str, str] | None = None) -> None:
    """Minimal .env loader (KEY=VALUE, # comments, optional quotes). Does not override."""
    env = os.environ if environ is None else environ
    p = Path(path)
    if not p.is_file():
        return
    for raw in p.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        env.setdefault(key, value)


def _bool(v: str) -> bool:
    return v.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class PortfolioConfig:
    w_sentiment: float = 0.45
    w_flow: float = 0.55
    rebalance_band_pct: float = 0.05  # ignore size changes smaller than 5% of equity
    exit_conviction: float = 0.35  # < min_conviction adds hysteresis; equal = exit exactly at threshold
    veto_backoff_sec: float = 900.0


DEFAULT_SUBREDDITS = ("wallstreetbets", "stocks", "pennystocks")


@dataclass(frozen=True)
class SentimentConfig:
    sources: tuple[str, ...] = ("mock",)
    interval_sec: float = 900.0
    lookback_hours: float = 48.0
    half_life_hours: float = 12.0
    scorer: str = "vader"  # vader | lexicon
    vader_finance_terms: bool = True
    x_bearer_token: str = ""
    x_accounts: tuple[str, ...] = ()  # empty = broad cashtag search
    reddit_client_id: str = ""
    reddit_client_secret: str = ""
    reddit_user_agent: str = "niyom/0.1"
    reddit_subreddits: tuple[str, ...] = DEFAULT_SUBREDDITS
    http_timeout_sec: float = 10.0


@dataclass(frozen=True)
class BarsConfig:
    provider: str = ""  # dotted path; empty = use the market-data adapter if it provides bars
    refresh_sec: float = 3600.0
    lookback_days: int = 60
    use_iforest: bool = True


@dataclass(frozen=True)
class Settings:
    mode: str = "paper"
    symbols: tuple[str, ...] = ("AAPL-PERP", "NVDA-PERP", "TSLA-PERP")
    db_path: str = "data/niyom.db"
    tick_interval_sec: float = 60.0
    kill_switch_file: str = "data/KILL"
    kill_switch_env: str = "KILL_SWITCH"
    market_data_adapter: str = MOCK_MARKET_DATA
    execution_adapter: str = ""
    market_data_options: dict[str, Any] = field(default_factory=dict)
    execution_options: dict[str, Any] = field(default_factory=dict)
    paper_starting_equity: float = 100_000.0
    paper_fee_bps: float = 5.0
    paper_slippage_bps: float = 2.0
    max_intent_age_sec: float = 30.0
    max_consecutive_errors: int = 10
    log_level: str = "INFO"
    risk: RiskLimits = field(default_factory=RiskLimits)
    portfolio: PortfolioConfig = field(default_factory=PortfolioConfig)
    sentiment: SentimentConfig = field(default_factory=SentimentConfig)
    bars: BarsConfig = field(default_factory=BarsConfig)

    def redacted(self) -> dict[str, Any]:
        """Config for logging to the DB, with adapter options and secrets removed."""
        d = asdict(self)
        d["market_data_options"] = sorted(self.market_data_options)
        d["execution_options"] = sorted(self.execution_options)
        for k in ("x_bearer_token", "reddit_client_id", "reddit_client_secret"):
            d["sentiment"][k] = "***" if d["sentiment"][k] else ""
        return d

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, dotenv_path: str | Path | None = ".env") -> "Settings":
        if env is None:
            if dotenv_path:
                load_dotenv(dotenv_path)
            env = os.environ

        def get(key: str, default: str) -> str:
            v = env.get(key)
            return default if v is None or v.strip() == "" else v.strip()

        def num(key: str, default: float) -> float:
            try:
                return float(get(key, str(default)))
            except ValueError as exc:
                raise ConfigError(f"{key} must be a number") from exc

        mode = get("TRADING_MODE", "paper").lower()
        if mode not in ("paper", "live"):
            raise ConfigError("TRADING_MODE must be 'paper' or 'live'")
        if mode == "live" and env.get("LIVE_TRADING_ACK", "") != LIVE_ACK_VALUE:
            raise ConfigError(f"TRADING_MODE=live requires LIVE_TRADING_ACK={LIVE_ACK_VALUE}")

        symbols = tuple(s.strip() for s in get("SYMBOLS", "AAPL-PERP,NVDA-PERP,TSLA-PERP").split(",") if s.strip())
        if not symbols:
            raise ConfigError("SYMBOLS is empty")

        def opts(prefix: str) -> dict[str, Any]:
            return {k[len(prefix):].lower(): v for k, v in env.items() if k.startswith(prefix)}

        try:
            risk = RiskLimits(
                max_position_pct=num("RISK_MAX_POSITION_PCT", 0.60),
                min_conviction=num("RISK_MIN_CONVICTION", 0.35),
                size_floor_pct=num("RISK_SIZE_FLOOR_PCT", 0.20),
                size_ceiling_pct=num("RISK_SIZE_CEILING_PCT", 0.60),
                max_leverage=num("RISK_MAX_LEVERAGE", 2.0),
                max_hold_days=num("RISK_MAX_HOLD_DAYS", 5.0),
                daily_loss_stop_pct=num("RISK_DAILY_LOSS_STOP_PCT", 0.03),
                flatten_on_daily_stop=_bool(get("RISK_FLATTEN_ON_DAILY_STOP", "true")),
                extreme_funding_apr=num("RISK_EXTREME_FUNDING_APR", 1.0),
                min_notional=num("RISK_MIN_NOTIONAL", 50.0),
                max_data_age_sec=num("RISK_MAX_DATA_AGE_SEC", 180.0),
                max_mark_oracle_dev_bps=num("RISK_MAX_MARK_ORACLE_DEV_BPS", 300.0),
                reentry_cooldown_hours=num("RISK_REENTRY_COOLDOWN_HOURS", 24.0),
            )
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc

        portfolio = PortfolioConfig(
            w_sentiment=num("COMBINE_W_SENTIMENT", 0.45),
            w_flow=num("COMBINE_W_FLOW", 0.55),
            rebalance_band_pct=num("PORTFOLIO_REBALANCE_BAND_PCT", 0.05),
            exit_conviction=num("PORTFOLIO_EXIT_CONVICTION", risk.min_conviction),
            veto_backoff_sec=num("PORTFOLIO_VETO_BACKOFF_SEC", 900.0),
        )
        if abs(portfolio.w_sentiment + portfolio.w_flow - 1.0) > 1e-9 or min(portfolio.w_sentiment,
                                                                             portfolio.w_flow) < 0:
            raise ConfigError("COMBINE_W_SENTIMENT + COMBINE_W_FLOW must be 1 and both >= 0")
        if portfolio.exit_conviction > risk.min_conviction:
            raise ConfigError("PORTFOLIO_EXIT_CONVICTION must be <= RISK_MIN_CONVICTION")

        def csv(key: str, default: str) -> tuple[str, ...]:
            return tuple(s.strip() for s in get(key, default).split(",") if s.strip())

        sentiment = SentimentConfig(
            sources=tuple(s.lower() for s in csv("SENTIMENT_SOURCES", "mock")),
            interval_sec=num("SENTIMENT_INTERVAL_SEC", 900.0),
            lookback_hours=num("SENTIMENT_LOOKBACK_HOURS", 48.0),
            half_life_hours=num("SENTIMENT_HALF_LIFE_HOURS", 12.0),
            scorer=get("SENTIMENT_SCORER", "vader").lower(),
            vader_finance_terms=_bool(get("VADER_FINANCE_TERMS", "true")),
            x_bearer_token=env.get("X_BEARER_TOKEN", ""),
            x_accounts=csv("X_ACCOUNTS", ""),
            reddit_client_id=env.get("REDDIT_CLIENT_ID", ""),
            reddit_client_secret=env.get("REDDIT_CLIENT_SECRET", ""),
            reddit_user_agent=get("REDDIT_USER_AGENT", "niyom/0.1"),
            reddit_subreddits=csv("REDDIT_SUBREDDITS", ",".join(DEFAULT_SUBREDDITS)),
            http_timeout_sec=num("HTTP_TIMEOUT_SEC", 10.0),
        )
        if sentiment.scorer not in ("vader", "lexicon"):
            raise ConfigError("SENTIMENT_SCORER must be vader or lexicon")

        bars = BarsConfig(
            provider=get("BARS_PROVIDER", ""),
            refresh_sec=num("BARS_REFRESH_SEC", 3600.0),
            lookback_days=int(num("BARS_LOOKBACK_DAYS", 60)),
            use_iforest=_bool(get("ANOMALY_USE_IFOREST", "true")),
        )

        return cls(
            mode=mode,
            symbols=symbols,
            db_path=get("DB_PATH", "data/niyom.db"),
            tick_interval_sec=num("TICK_INTERVAL_SEC", 60.0),
            kill_switch_file=get("KILL_SWITCH_FILE", "data/KILL"),
            market_data_adapter=get("MARKET_DATA_ADAPTER", MOCK_MARKET_DATA),
            execution_adapter=get("EXECUTION_ADAPTER", ""),
            market_data_options=opts("MARKET_DATA_OPT_"),
            execution_options=opts("EXECUTION_OPT_"),
            paper_starting_equity=num("PAPER_STARTING_EQUITY", 100_000.0),
            paper_fee_bps=num("PAPER_FEE_BPS", 5.0),
            paper_slippage_bps=num("PAPER_SLIPPAGE_BPS", 2.0),
            max_intent_age_sec=num("MAX_INTENT_AGE_SEC", 30.0),
            max_consecutive_errors=int(num("MAX_CONSECUTIVE_ERRORS", 10)),
            log_level=get("LOG_LEVEL", "INFO").upper(),
            risk=risk,
            portfolio=portfolio,
            sentiment=sentiment,
            bars=bars,
        )
