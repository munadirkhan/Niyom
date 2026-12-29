"""Structured JSON messages exchanged between agents.

Every message is an envelope (id, ts, type, source, correlation_id,
schema_version) plus a JSON payload. Each message type has a typed payload
with a ``from_dict`` validator. Agents only ever receive messages that
survived a JSON round-trip and validation (enforced by the bus).
"""

from __future__ import annotations

import json
import math
import uuid
from dataclasses import MISSING, dataclass, field, fields
from datetime import datetime
from enum import Enum
from typing import Any, Callable, ClassVar

from src.adapters.types import AccountState, MarketSnapshot

SCHEMA_VERSION = 1


class MessageValidationError(ValueError):
    pass


class MsgType(str, Enum):
    MARKET_SNAPSHOT = "market.snapshot"
    MARKET_BARS = "market.bars"
    ACCOUNT_SNAPSHOT = "account.snapshot"
    SENTIMENT_SIGNAL = "signal.sentiment"
    FLOW_SIGNAL = "signal.flow"
    TRADE_PROPOSAL = "trade.proposal"
    RISK_DECISION = "risk.decision"
    ORDER_INTENT = "order.intent"
    ORDER_REPORT = "order.report"
    SYSTEM_EVENT = "system.event"


def _check(cond: bool, msg: str) -> None:
    if not cond:
        raise MessageValidationError(msg)


def _finite(x: float, name: str) -> None:
    _check(isinstance(x, (int, float)) and math.isfinite(x), f"{name} must be a finite number")


@dataclass(frozen=True)
class Payload:
    msg_type: ClassVar[MsgType]

    def to_dict(self) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Payload":
        _check(isinstance(d, dict), f"{cls.__name__} payload must be an object")
        missing = [f.name for f in fields(cls)
                   if f.name not in d and f.default is MISSING and f.default_factory is MISSING]
        _check(not missing, f"{cls.__name__} missing fields: {missing}")
        names = {f.name for f in fields(cls)}
        try:
            return cls(**{k: v for k, v in d.items() if k in names})
        except (TypeError, ValueError) as exc:
            raise MessageValidationError(f"{cls.__name__}: {exc}") from exc


def _unit(x: float | None, name: str) -> None:
    if x is None:
        return
    _finite(x, name)
    _check(0.0 <= x <= 1.0, f"{name} must be within [0, 1]")


SENTIMENT_COMPONENTS = ("post_count", "mean_sentiment", "engagement", "author_diversity", "time_concentration")


@dataclass(frozen=True)
class MarketBars(Payload):
    msg_type: ClassVar[MsgType] = MsgType.MARKET_BARS
    symbol: str
    interval: str  # "1d"
    source: str
    bars: list[dict[str, Any]]  # Bar.to_dict(), oldest first

    def __post_init__(self) -> None:
        _check(self.interval == "1d", "only daily bars are supported")
        for b in self.bars:
            _check(all(k in b for k in ("ts", "open", "high", "low", "close", "volume")), "malformed bar")


@dataclass(frozen=True)
class SentimentSignal(Payload):
    """Social/news sentiment for one symbol over a 1-7 day horizon.

    ``bias`` is the recency-weighted mean VADER compound, shrunk toward 0 when
    there are few posts. ``components`` are normalized to [0, 1], or None when the
    inputs needed are missing (e.g. headlines have no author/engagement). A high
    ``crowded_score`` means hype (bunched in time + extreme tone). It is a
    conviction penalty, never a buy signal.
    """

    msg_type: ClassVar[MsgType] = MsgType.SENTIMENT_SIGNAL
    symbol: str
    bias: float  # -1 (bearish) .. +1 (bullish)
    horizon_days: int  # 1..7
    confidence: float  # 0..1 data coverage (sample size x agreement)
    n_items: int
    as_of: str
    expires_at: str
    crowded_score: float = 0.0
    components: dict[str, float | None] = field(default_factory=dict)
    sources: list[str] = field(default_factory=list)  # sources that contributed posts
    sources_ok: list[str] = field(default_factory=list)  # fetched without error (possibly 0 posts)
    sources_missing: list[str] = field(default_factory=list)  # failed / unavailable this run
    top_headlines: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        _finite(self.bias, "bias")
        _check(-1.0 <= self.bias <= 1.0, "bias must be within [-1, 1]")
        _check(isinstance(self.horizon_days, int) and 1 <= self.horizon_days <= 7, "horizon_days must be int 1..7")
        _unit(self.confidence, "confidence")
        _unit(self.crowded_score, "crowded_score")
        for k, v in self.components.items():
            _check(k in SENTIMENT_COMPONENTS, f"unknown sentiment component {k!r}")
            _unit(v, f"components.{k}")


@dataclass(frozen=True)
class FlowSignal(Payload):
    """Directional 1-7 day view from price/volume/positioning, plus an anomaly risk input."""

    msg_type: ClassVar[MsgType] = MsgType.FLOW_SIGNAL
    symbol: str
    bias: float  # -1..+1 directional view
    funding_apr: float
    basis_bps: float
    oi_change_pct: float
    open_interest: float
    mark: float
    oracle: float
    as_of: str
    flags: list[str] = field(default_factory=list)
    horizon_days: int = 5
    momentum_5d: float | None = None  # simple return over 5 daily bars
    momentum_z: float | None = None  # 5d return / (daily vol * sqrt 5)
    volume_ratio: float | None = None  # latest full-day volume / trailing 20d average
    anomaly_severity: float = 0.0  # 0..1, risk input only
    anomaly_flags: list[str] = field(default_factory=list)
    components: dict[str, float] = field(default_factory=dict)  # signed contribution of each term

    def __post_init__(self) -> None:
        _finite(self.bias, "bias")
        _check(-1.0 <= self.bias <= 1.0, "bias must be within [-1, 1]")
        _unit(self.anomaly_severity, "anomaly_severity")
        _check(isinstance(self.horizon_days, int) and 1 <= self.horizon_days <= 7, "horizon_days must be int 1..7")


@dataclass(frozen=True)
class TradeProposal(Payload):
    msg_type: ClassVar[MsgType] = MsgType.TRADE_PROPOSAL
    proposal_id: str
    symbol: str
    delta_qty: float  # signed quantity change requested
    current_qty: float
    target_qty: float
    mark: float
    kind: str  # "rebalance" | "force_flatten"
    reason: str
    score: float = 0.0
    horizon_days: int = 1
    reduce_only: bool = False
    direction: int = 0  # -1, 0, +1 from signal combination
    conviction: float | None = None  # 0..1; required by the risk kernel for any opening leg
    details: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _finite(self.delta_qty, "delta_qty")
        _unit(self.conviction, "conviction")
        _check(self.direction in (-1, 0, 1), "direction must be -1, 0 or 1")
        _check(self.delta_qty != 0, "delta_qty must be non-zero")
        _check(self.kind in ("rebalance", "force_flatten"), f"unknown proposal kind {self.kind!r}")


@dataclass(frozen=True)
class RiskDecisionMsg(Payload):
    msg_type: ClassVar[MsgType] = MsgType.RISK_DECISION
    proposal_id: str
    symbol: str
    verdict: str  # approve | resize | veto
    requested_qty: float
    approved_qty: float
    reasons: list[str]
    metrics: dict[str, Any]

    def __post_init__(self) -> None:
        _check(self.verdict in ("approve", "resize", "veto"), f"bad verdict {self.verdict!r}")


@dataclass(frozen=True)
class OrderIntent(Payload):
    msg_type: ClassVar[MsgType] = MsgType.ORDER_INTENT
    intent_id: str
    proposal_id: str
    decision_id: str  # id of the RISK_DECISION message that authorised it
    symbol: str
    side: str  # buy | sell
    qty: float  # positive
    reduce_only: bool
    kind: str
    created_at: str

    def __post_init__(self) -> None:
        _check(self.side in ("buy", "sell"), "side must be buy|sell")
        _finite(self.qty, "qty")
        _check(self.qty > 0, "qty must be > 0")


@dataclass(frozen=True)
class OrderReport(Payload):
    msg_type: ClassVar[MsgType] = MsgType.ORDER_REPORT
    client_order_id: str
    intent_id: str
    symbol: str
    side: str
    qty: float
    status: str
    filled_qty: float
    avg_price: float | None
    fee: float
    mode: str
    kind: str
    message: str = ""


@dataclass(frozen=True)
class SystemEvent(Payload):
    msg_type: ClassVar[MsgType] = MsgType.SYSTEM_EVENT
    level: str  # info | warning | error | critical
    event: str
    detail: dict[str, Any] = field(default_factory=dict)


PARSERS: dict[MsgType, Callable[[dict[str, Any]], Any]] = {
    MsgType.MARKET_SNAPSHOT: MarketSnapshot.from_dict,
    MsgType.MARKET_BARS: MarketBars.from_dict,
    MsgType.ACCOUNT_SNAPSHOT: AccountState.from_dict,
    MsgType.SENTIMENT_SIGNAL: SentimentSignal.from_dict,
    MsgType.FLOW_SIGNAL: FlowSignal.from_dict,
    MsgType.TRADE_PROPOSAL: TradeProposal.from_dict,
    MsgType.RISK_DECISION: RiskDecisionMsg.from_dict,
    MsgType.ORDER_INTENT: OrderIntent.from_dict,
    MsgType.ORDER_REPORT: OrderReport.from_dict,
    MsgType.SYSTEM_EVENT: SystemEvent.from_dict,
}


@dataclass(frozen=True)
class Message:
    type: MsgType
    source: str
    ts: str
    payload: dict[str, Any]
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    correlation_id: str | None = None
    schema_version: int = SCHEMA_VERSION

    @classmethod
    def create(cls, msg_type: MsgType, payload: dict[str, Any], *, source: str, ts: datetime,
               correlation_id: str | None = None) -> "Message":
        return cls(type=msg_type, source=source, ts=ts.isoformat(), payload=payload, correlation_id=correlation_id)

    @classmethod
    def of(cls, payload: Payload, *, source: str, ts: datetime, correlation_id: str | None = None) -> "Message":
        return cls.create(payload.msg_type, payload.to_dict(), source=source, ts=ts, correlation_id=correlation_id)

    def parse(self) -> Any:
        """Return the typed payload, raising MessageValidationError if invalid."""
        try:
            return PARSERS[self.type](self.payload)
        except MessageValidationError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise MessageValidationError(f"{self.type.value}: invalid payload: {exc}") from exc

    def to_json(self) -> str:
        try:
            return json.dumps(
                {
                    "id": self.id,
                    "type": self.type.value,
                    "source": self.source,
                    "ts": self.ts,
                    "correlation_id": self.correlation_id,
                    "schema_version": self.schema_version,
                    "payload": self.payload,
                },
                sort_keys=True,
                allow_nan=False,
            )
        except (TypeError, ValueError) as exc:
            raise MessageValidationError(f"message not JSON-serializable: {exc}") from exc

    @classmethod
    def from_json(cls, raw: str) -> "Message":
        try:
            d = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise MessageValidationError(f"invalid JSON: {exc}") from exc
        for key in ("id", "type", "source", "ts", "payload"):
            _check(key in d, f"envelope missing {key!r}")
        try:
            msg_type = MsgType(d["type"])
        except ValueError as exc:
            raise MessageValidationError(f"unknown message type {d['type']!r}") from exc
        _check(d.get("schema_version", SCHEMA_VERSION) == SCHEMA_VERSION, "unsupported schema_version")
        return cls(type=msg_type, source=d["source"], ts=d["ts"], payload=d["payload"], id=d["id"],
                   correlation_id=d.get("correlation_id"), schema_version=d.get("schema_version", SCHEMA_VERSION))
