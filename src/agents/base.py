from __future__ import annotations

import logging
from typing import Any

from src.bus.bus import MessageBus
from src.bus.messages import Message, MsgType, Payload, SystemEvent
from src.clock import Clock


class Agent:
    """Base class: agents talk only through the bus, using structured JSON messages."""

    name: str = "agent"

    def __init__(self, bus: MessageBus, clock: Clock) -> None:
        self.bus = bus
        self.clock = clock
        self.log = logging.getLogger(f"agent.{self.name}")

    def emit(self, payload: Payload, correlation_id: str | None = None) -> Message:
        return self.bus.publish(Message.of(payload, source=self.name, ts=self.clock.now(),
                                           correlation_id=correlation_id))

    def emit_raw(self, msg_type: MsgType, payload: dict[str, Any], correlation_id: str | None = None) -> Message:
        return self.bus.publish(Message.create(msg_type, payload, source=self.name, ts=self.clock.now(),
                                               correlation_id=correlation_id))

    def event(self, level: str, event: str, **detail: Any) -> Message:
        getattr(self.log, "warning" if level == "warning" else ("error" if level in ("error", "critical") else "info"))(
            "%s %s", event, detail)
        return self.emit(SystemEvent(level=level, event=event, detail=detail))
