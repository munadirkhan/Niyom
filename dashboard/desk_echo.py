"""Local Desk Bot echo used until a live Desk Bot HTTP endpoint exists.

Parses a few plain commands so the panel can be tested. Does not write the
book, place orders, or import the trading core.
"""

from __future__ import annotations

import re
from typing import Any

SYMBOLS = ("AAPL", "NVDA", "TSLA")
_PENDING: dict[str, Any] | None = None
_NEXT_ID = 1


def _names(text: str) -> list[str]:
    found = []
    upper = text.upper()
    if re.search(r"\b(ALL|EVERYTHING|BOOK)\b", upper):
        return ["all"]
    for sym in SYMBOLS:
        if re.search(rf"\b{sym}\b", upper):
            found.append(sym)
    return found


def _pct(text: str) -> float | None:
    match = None
    for match in re.finditer(r"(-?\d+(?:\.\d+)?)\s*(%|percent|pct)?", text, flags=re.I):
        pass
    if match is None:
        return None
    value = float(match.group(1))
    if match.group(2) or value > 1.0:
        value /= 100.0
    return value


def _label(names: list[str]) -> str:
    if names == ["all"]:
        return "all"
    return ", ".join(names)


def echo_command(text: str, *, confirm: bool = False, command_id: int | None = None) -> dict[str, Any]:
    global _PENDING, _NEXT_ID
    raw = (text or "").strip()
    cid = _NEXT_ID
    _NEXT_ID += 1

    if confirm or (command_id is not None) or raw.lower() in {"confirm", "yes", "y"}:
        pending = _PENDING
        if pending is None or (command_id is not None and pending.get("command_id") != command_id):
            return {
                "command_id": cid,
                "status": "rejected",
                "intent": "confirm",
                "message": "No command is awaiting confirmation.",
                "source": "local",
            }
        _PENDING = None
        names = pending["names"]
        return {
            "command_id": pending["command_id"],
            "status": "queued",
            "intent": "flatten",
            "message": f"Flatten {_label(names)} queued",
            "source": "local",
        }

    if not raw:
        return {"command_id": cid, "status": "rejected", "intent": "unknown", "message": "Empty command.", "source": "local"}

    lower = raw.lower()
    names = _names(raw)

    if re.search(r"^(help|\?|commands)\b", lower):
        return {
            "command_id": cid,
            "status": "done",
            "intent": "help",
            "message": "pause NVDA · resume AAPL · set max size AAPL 25% · flatten TSLA · status",
            "source": "local",
        }

    if re.search(r"\b(status|risk status)\b", lower) and not re.search(r"\b(pause|resume|flatten|set|size)\b", lower):
        return {
            "command_id": cid,
            "status": "done",
            "intent": "status",
            "message": "Local echo only. Desk Bot endpoint is not connected.",
            "source": "local",
        }

    if re.search(r"\b(flatten|close|liquidate)\b", lower):
        if not names:
            return {"command_id": cid, "status": "rejected", "intent": "flatten", "message": "Flatten needs a symbol or all.", "source": "local"}
        _PENDING = {"command_id": cid, "names": names}
        return {
            "command_id": cid,
            "status": "needs_confirmation",
            "intent": "flatten",
            "message": f"Flatten {_label(names)} needs confirmation. Type confirm.",
            "source": "local",
        }

    if re.search(r"\b(pause|halt|stop trading)\b", lower):
        if not names:
            return {"command_id": cid, "status": "rejected", "intent": "pause", "message": "Pause needs a symbol or all.", "source": "local"}
        target = "all" if names == ["all"] else names[0] if len(names) == 1 else _label(names)
        return {"command_id": cid, "status": "done", "intent": "pause", "message": f"Paused {target}", "source": "local"}

    if re.search(r"\b(resume|unpause)\b", lower):
        if not names:
            return {"command_id": cid, "status": "rejected", "intent": "resume", "message": "Resume needs a symbol or all.", "source": "local"}
        target = "all" if names == ["all"] else names[0] if len(names) == 1 else _label(names)
        return {"command_id": cid, "status": "done", "intent": "resume", "message": f"Resumed {target}", "source": "local"}

    if re.search(r"\b(size|cap|max position)\b", lower):
        value = _pct(raw)
        if not names or value is None:
            return {"command_id": cid, "status": "rejected", "intent": "set_max_size", "message": "Max size needs a symbol and a percent.", "source": "local"}
        pct = f"{value * 100:.0f}%"
        if names == ["all"]:
            message = f"all max size set to {pct}"
        elif len(names) == 1:
            message = f"{names[0]} max size set to {pct}"
        else:
            message = f"{_label(names)} max size set to {pct}"
        return {"command_id": cid, "status": "done", "intent": "set_max_size", "message": message, "source": "local"}

    return {
        "command_id": cid,
        "status": "done",
        "intent": "echo",
        "message": raw,
        "source": "local",
    }
