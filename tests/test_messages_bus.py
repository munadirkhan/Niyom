from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from src.bus.bus import MessageBus
from src.bus.messages import Message, MessageValidationError, MsgType, SentimentSignal, TradeProposal
from src.db.store import Store

TS = datetime(2026, 3, 2, tzinfo=timezone.utc)


def sentiment(**kw) -> SentimentSignal:
    base = dict(symbol="AAPL-PERP", bias=0.4, horizon_days=3, confidence=0.7, n_items=9, as_of=TS.isoformat(),
                expires_at=TS.isoformat(), sources=["mock"], top_headlines=["x"])
    base.update(kw)
    return SentimentSignal(**base)


def test_json_roundtrip_preserves_envelope_and_payload():
    msg = Message.of(sentiment(), source="sentiment", ts=TS, correlation_id="c1")
    back = Message.from_json(msg.to_json())
    assert back == msg
    assert back.parse() == sentiment()
    assert json.loads(msg.to_json())["type"] == "signal.sentiment"


@pytest.mark.parametrize("kw", [dict(bias=1.5), dict(bias=float("nan")), dict(horizon_days=8),
                                dict(horizon_days=0), dict(confidence=-0.1)])
def test_invalid_sentiment_rejected(kw):
    with pytest.raises(MessageValidationError):
        sentiment(**kw)


def test_missing_fields_and_unknown_type_rejected():
    with pytest.raises(MessageValidationError):
        TradeProposal.from_dict({"symbol": "AAPL-PERP"})
    raw = json.dumps({"id": "1", "type": "nope", "source": "x", "ts": TS.isoformat(), "payload": {}})
    with pytest.raises(MessageValidationError):
        Message.from_json(raw)


def test_bus_validates_before_dispatch():
    bus = MessageBus()
    got = []
    bus.subscribe(MsgType.SENTIMENT_SIGNAL, got.append)
    bad = Message.create(MsgType.SENTIMENT_SIGNAL, {"symbol": "AAPL-PERP", "bias": 3}, source="x", ts=TS)
    with pytest.raises(MessageValidationError):
        bus.publish(bad)
    assert got == []


def test_bus_persists_and_isolates_handler_failures(tmp_db):
    store = Store(tmp_db)
    bus = MessageBus(store=store)
    got = []

    def boom(_):
        raise RuntimeError("handler bug")

    bus.subscribe(MsgType.SENTIMENT_SIGNAL, boom)
    bus.subscribe(MsgType.SENTIMENT_SIGNAL, got.append)
    bus.publish(Message.of(sentiment(), source="sentiment", ts=TS))
    assert len(got) == 1  # second handler still ran
    assert store.query("SELECT count(*) n FROM messages")[0]["n"] == 1
    assert store.query("SELECT event FROM events")[0]["event"] == "handler_exception"


def test_bus_dispatch_is_fifo_breadth_first():
    bus = MessageBus()
    order = []

    def first(m):
        order.append(("a", m.payload["symbol"]))
        if m.payload["symbol"] == "A":
            bus.publish(Message.of(sentiment(symbol="C"), source="t", ts=TS))

    bus.subscribe(MsgType.SENTIMENT_SIGNAL, first)
    bus.subscribe("*", lambda m: order.append(("*", m.payload["symbol"])))
    bus.publish(Message.of(sentiment(symbol="A"), source="t", ts=TS))
    assert order == [("a", "A"), ("*", "A"), ("a", "C"), ("*", "C")]
