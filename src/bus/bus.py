"""In-process, synchronous, FIFO message bus.

* ``publish`` serializes to JSON, deserializes and validates. Agents therefore
  only ever see wire-format messages, so this can later be swapped for an
  out-of-process transport (Redis, NATS, ...) without changing agents.
* Every message is persisted to SQLite before it is dispatched.
* Dispatch is breadth-first and single-threaded, so processing order is
  deterministic.
* A failing handler is logged and isolated. It never breaks other subscribers.
"""

from __future__ import annotations

import logging
from collections import defaultdict, deque
from collections.abc import Callable
from typing import TYPE_CHECKING

from src.bus.messages import Message, MsgType

if TYPE_CHECKING:
    from src.db.store import Store

log = logging.getLogger(__name__)

Handler = Callable[[Message], None]
WILDCARD = "*"


class BusOverflowError(RuntimeError):
    pass


class MessageBus:
    def __init__(self, store: "Store | None" = None, max_messages_per_drain: int = 10_000) -> None:
        self.store = store
        self.max_messages_per_drain = max_messages_per_drain
        self._subs: dict[str, list[Handler]] = defaultdict(list)
        self._queue: deque[Message] = deque()
        self._draining = False
        self.handler_errors = 0

    def subscribe(self, msg_type: MsgType | str, handler: Handler) -> None:
        key = msg_type.value if isinstance(msg_type, MsgType) else msg_type
        if key != WILDCARD:
            MsgType(key)  # validate
        self._subs[key].append(handler)

    def publish(self, msg: Message) -> Message:
        wire = msg.to_json()
        msg = Message.from_json(wire)
        msg.parse()  # schema validation; raises MessageValidationError
        if self.store is not None:
            self.store.log_message(msg, wire)
        self._queue.append(msg)
        if not self._draining:
            self.drain()
        return msg

    def drain(self) -> int:
        self._draining = True
        processed = 0
        try:
            while self._queue:
                processed += 1
                if processed > self.max_messages_per_drain:
                    self._queue.clear()
                    raise BusOverflowError("message storm: drain limit exceeded (handler feedback loop?)")
                msg = self._queue.popleft()
                for handler in (*self._subs.get(msg.type.value, ()), *self._subs.get(WILDCARD, ())):
                    try:
                        handler(msg)
                    except Exception as exc:  # isolate handler failures
                        self.handler_errors += 1
                        name = getattr(handler, "__qualname__", repr(handler))
                        log.exception("handler %s failed on %s", name, msg.type.value)
                        if self.store is not None:
                            self.store.log_event("error", "handler_exception",
                                                 {"handler": name, "message_id": msg.id,
                                                  "type": msg.type.value, "error": repr(exc)}, ts=msg.ts)
        finally:
            self._draining = False
        return processed
