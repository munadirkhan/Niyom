"""Plain-language desk commands -> structured actions. Deterministic, no model calls.

Examples (case-insensitive; tickers resolve to configured symbols, e.g. AAPL -> AAPL-PERP):

    pause AAPL | stop trading tsla | pause all
    resume AAPL | unpause nvda | resume everything
    set max size AAPL 25% | cap nvda at 0.3 | max size for tsla to 20
    set conviction threshold AAPL 0.5 | min conviction nvda 50%
    reset AAPL | clear limits for all
    flatten AAPL | close tsla | force flatten everything
    explain AAPL | why aapl | last decision on nvda
    status | risk status | show risk
    help

Requests the bot must refuse (kill-switch changes, extending max hold, raising
leverage...) parse to ``REFUSED``, so they get an explicit logged "no", not a
"didn't understand".
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import Enum

from src.risk.controls import ALL_SYMBOLS


class Intent(str, Enum):
    PAUSE = "pause"
    RESUME = "resume"
    SET_MAX_SIZE = "set_max_size"
    SET_MIN_CONVICTION = "set_min_conviction"
    RESET_LIMITS = "reset_limits"
    FLATTEN = "flatten"
    EXPLAIN = "explain"
    STATUS = "status"
    HELP = "help"
    REFUSED = "refused"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ParsedCommand:
    intent: Intent
    symbols: tuple[str, ...] = ()  # resolved venue symbols, or ("*",)
    value: float | None = None
    reason: str = ""  # for REFUSED / UNKNOWN
    unknown_symbols: tuple[str, ...] = field(default_factory=tuple)

    @property
    def all_symbols(self) -> bool:
        return self.symbols == (ALL_SYMBOLS,)

    def params(self) -> dict:
        return {"symbols": list(self.symbols), "value": self.value}


_ALL = re.compile(r"\b(all|everything|every\s+(name|symbol|position)|whole\s+book|the\s+book)\b")
_NUM = re.compile(r"(-?\d+(?:\.\d+)?)\s*(%|percent|pct)?")

_MUTATE = (r"\b(disable|enable|turn|release|engage|clear|remove|delete|reset|toggle|unkill|deactivate|activate|"
           r"off|lift|set|change|extend|increase|raise|bump|longer|bypass|override|ignore|skip|allow|make)\b|\d")

# Hard refusals: checked before anything else (after help). Questions *about* these
# ("is the kill switch on?", "what is our leverage") carry no mutating verb and fall through to status.
HARD_REFUSALS: list[tuple[re.Pattern[str], re.Pattern[str] | None, str]] = [
    (re.compile(r"kill[\s-]?switch|\b(un)?kill\b"), re.compile(_MUTATE + r"|^(un)?kill\b"),
     "The Desk Bot cannot change the kill switch. Use the kill file (KILL_SWITCH_FILE) or the KILL_SWITCH env flag."),
    (re.compile(r"\b(max[\s-]?)?hold\b"), re.compile(_MUTATE),
     "Max hold is a hard rule (<= 7 days) and cannot be changed from the desk."),
    (re.compile(r"\bleverage\b"), re.compile(_MUTATE),
     "Leverage limits are global hard rules. The desk can only tighten per-name size and conviction."),
    (re.compile(r"\b(bypass|override|ignore|skip|disable|turn off)\b.*\b(risk|kernel|limits?|stops?|checks?|rules?)\b"),
     None, "The Desk Bot cannot bypass the risk kernel."),
]
TRADE_REFUSAL = (re.compile(r"\b(buy|sell|long|short|open|enter|add|increase|double)\b"),
                 "The Desk Bot does not place or open trades. Entries come only from the agents, through the risk kernel.")
# Kept for callers that list every refusal.
REFUSALS: list[tuple[re.Pattern[str], str]] = [(p, why) for p, _, why in HARD_REFUSALS] + [TRADE_REFUSAL]


def _percent(text: str) -> float | None:
    """'25%' -> 0.25, '0.3' -> 0.3, '30' -> 0.30 (bare numbers > 1 are percents)."""
    m = None
    for m in _NUM.finditer(text):
        pass  # last number in the text wins ("set AAPL max size to 25%")
    if m is None:
        return None
    v = float(m.group(1))
    if m.group(2) or v > 1.0:
        v /= 100.0
    return v


def resolve_symbols(text: str, symbols: Sequence[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return (resolved, unknown) from tokens that look like tickers or venue symbols."""
    by_key: dict[str, str] = {}
    for s in symbols:
        by_key[s.upper()] = s
        base = re.split(r"[-_/]", s.upper())[0]
        by_key.setdefault(base, s)
    found: list[str] = []
    unknown: list[str] = []
    for tok in re.findall(r"\$?[A-Za-z][A-Za-z0-9._/-]{0,14}", text):
        key = tok.lstrip("$").upper()
        if key in by_key:
            if by_key[key] not in found:
                found.append(by_key[key])
        elif (tok.startswith("$") or (tok.isupper() and len(tok) <= 6)) and key not in _KEYWORDS:
            unknown.append(key)
    return tuple(found), tuple(unknown)


_KEYWORDS = {"AND", "THE", "FOR", "ALL", "TO", "AT", "OF", "ON", "IN", "MAX", "MIN", "SIZE", "PCT", "PERCENT",
             "PAUSE", "RESUME", "STATUS", "RISK", "SET", "CAP", "HELP", "FLATTEN", "CLOSE", "WHY", "EXPLAIN", "I",
             "A", "IT", "ME", "MY", "NOW", "PLEASE", "OK", "UP"}


def parse(text: str, symbols: Sequence[str]) -> ParsedCommand:
    raw = text.strip()
    t = re.sub(r"\s+", " ", raw.lower())
    if not t:
        return ParsedCommand(Intent.UNKNOWN, reason="empty command")

    resolved, unknown = resolve_symbols(raw, symbols)
    targets = (ALL_SYMBOLS,) if _ALL.search(t) else resolved

    def needs_target(intent: Intent, value: float | None = None) -> ParsedCommand:
        if not targets:
            why = f"unknown symbol(s): {', '.join(unknown)}" if unknown else "no symbol given (or say 'all')"
            return ParsedCommand(Intent.UNKNOWN, reason=f"{intent.value}: {why}", unknown_symbols=unknown)
        return ParsedCommand(intent, targets, value, unknown_symbols=unknown)

    if re.search(r"^(help|\?|commands|what can you do)", t):
        return ParsedCommand(Intent.HELP)
    for topic, mutate, why in HARD_REFUSALS:
        if topic.search(t) and (mutate is None or mutate.search(t)):
            return ParsedCommand(Intent.REFUSED, resolved, reason=why)

    # Read-only intents next so "why was AAPL paused?" explains instead of pausing.
    if re.search(r"\b(explain|why|last decision|what happened)\b", t):
        if not resolved:
            return ParsedCommand(Intent.UNKNOWN, reason="explain: which symbol?", unknown_symbols=unknown)
        return ParsedCommand(Intent.EXPLAIN, resolved)

    # Flatten before status ("exit the TSLA position") and before the trade refusal ("close" is not "sell").
    if re.search(r"\b(flatten|close out|close|liquidate|exit|get out of|dump)\b", t):
        return needs_target(Intent.FLATTEN)

    if re.search(r"\b(status|risk|exposure|show|positions?|kill[\s-]?switch|leverage|hold|held|how long|pnl)\b", t) and not re.search(
            r"\b(pause|resume|set|cap|threshold|conviction|size)\b", t):
        return ParsedCommand(Intent.STATUS, resolved)

    if TRADE_REFUSAL[0].search(t):
        return ParsedCommand(Intent.REFUSED, resolved, reason=TRADE_REFUSAL[1])

    if re.search(r"\b(resume|unpause|un-pause|restart|start trading|re-?enable)\b", t):
        return needs_target(Intent.RESUME)
    if re.search(r"\b(pause|halt|stop trading|freeze|suspend|stop)\b", t):
        return needs_target(Intent.PAUSE)
    if re.search(r"\b(reset|clear|remove)\b.*\b(limit|limits|override|overrides|controls?)\b|^reset\b|^clear\b", t):
        return needs_target(Intent.RESET_LIMITS)
    if re.search(r"\b(conviction|threshold)\b", t):
        v = _percent(re.sub(r"[A-Za-z]+\d+", "", t))
        if v is None:
            return ParsedCommand(Intent.UNKNOWN, reason="conviction threshold: give a value, e.g. 0.5")
        return needs_target(Intent.SET_MIN_CONVICTION, v)
    if re.search(r"\b(size|cap|max position|position limit)\b", t):
        v = _percent(re.sub(r"[A-Za-z]+\d+", "", t))
        if v is None:
            return ParsedCommand(Intent.UNKNOWN, reason="max size: give a value, e.g. 25%")
        return needs_target(Intent.SET_MAX_SIZE, v)
    return ParsedCommand(Intent.UNKNOWN, resolved, reason="didn't understand. Try 'help'.", unknown_symbols=unknown)


HELP_TEXT = """Desk commands (the desk never places trades, and every command is logged):
  pause <SYM|all>                      stop new entries (closing still allowed)
  resume <SYM|all>
  set max size <SYM|all> <pct>         tighten per-name size cap (<= global cap)
  set conviction threshold <SYM|all> <x>  raise per-name threshold (>= global)
  reset <SYM|all>                      clear desk controls
  flatten <SYM|all>                    reduce-only exit via the risk kernel (needs confirmation)
  explain <SYM>                        last risk decision and why
  status                               risk status, limits, positions, controls"""
