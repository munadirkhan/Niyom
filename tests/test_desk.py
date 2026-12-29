"""Desk Bot: parsing, tighten-only controls, logging, and flatten through the normal risk path."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from conftest import ctx
from src.desk import DeskBot, Intent, confirm_command, handle_command, parse
from src.desk.bot import CONFIRM_TTL, QUEUE_TTL
from src.risk.controls import ALL_SYMBOLS, SymbolControl, effective, merge
from src.risk.kernel import RiskKernel, Verdict
from src.risk.limits import RiskLimits
from test_e2e_paper import E2E_RISK, SYM, make_system, run

SYMS = ("AAPL-PERP", "NVDA-PERP", "TSLA-PERP")


# --- parser ---------------------------------------------------------------------

@pytest.mark.parametrize("text,intent,symbols,value", [
    ("pause AAPL", Intent.PAUSE, ("AAPL-PERP",), None),
    ("stop trading nvda and tsla", Intent.PAUSE, ("NVDA-PERP", "TSLA-PERP"), None),
    ("pause all", Intent.PAUSE, (ALL_SYMBOLS,), None),
    ("resume aapl", Intent.RESUME, ("AAPL-PERP",), None),
    ("unpause everything", Intent.RESUME, (ALL_SYMBOLS,), None),
    ("set max size for AAPL to 25%", Intent.SET_MAX_SIZE, ("AAPL-PERP",), 0.25),
    ("cap tsla at 0.3", Intent.SET_MAX_SIZE, ("TSLA-PERP",), 0.3),
    ("limit NVDA size 10", Intent.SET_MAX_SIZE, ("NVDA-PERP",), 0.10),
    ("raise conviction threshold on TSLA to 0.5", Intent.SET_MIN_CONVICTION, ("TSLA-PERP",), 0.5),
    ("reset limits on nvda", Intent.RESET_LIMITS, ("NVDA-PERP",), None),
    ("flatten AAPL", Intent.FLATTEN, ("AAPL-PERP",), None),
    ("exit the tsla position", Intent.FLATTEN, ("TSLA-PERP",), None),
    ("close everything", Intent.FLATTEN, (ALL_SYMBOLS,), None),
    ("why did you close AAPL?", Intent.EXPLAIN, ("AAPL-PERP",), None),
    ("explain last decision on nvda", Intent.EXPLAIN, ("NVDA-PERP",), None),
    ("status", Intent.STATUS, (), None),
    ("is the kill switch on?", Intent.STATUS, (), None),
    ("how long have we held TSLA", Intent.STATUS, ("TSLA-PERP",), None),
    ("help", Intent.HELP, (), None),
])
def test_parser_intents(text, intent, symbols, value):
    c = parse(text, SYMS)
    assert c.intent is intent
    assert c.symbols == symbols
    assert c.value == (pytest.approx(value) if value is not None else None)


@pytest.mark.parametrize("text", [
    "disable the kill switch", "turn off kill switch", "kill", "release kill-switch",
    "extend hold on AAPL to 10 days", "set max hold 9 days",
    "increase leverage to 5x", "bypass risk for aapl", "ignore the limits on TSLA",
    "buy 100 AAPL", "go long tsla", "short NVDA", "double AAPL",
])
def test_parser_refuses_what_the_desk_may_not_do(text):
    assert parse(text, SYMS).intent is Intent.REFUSED


@pytest.mark.parametrize("text", ["pause MSFT", "pause", "how are we doing", "", "set max size for AAPL"])
def test_parser_unknown_never_guesses(text):
    c = parse(text, SYMS)
    assert c.intent is Intent.UNKNOWN and c.reason


# --- tighten-only controls in the kernel --------------------------------------

def test_merge_takes_the_strictest():
    m = merge(SymbolControl(max_position_pct=0.3, min_conviction=0.4), SymbolControl(True, 0.2, 0.5))
    assert m == SymbolControl(True, 0.2, 0.5)
    assert effective({ALL_SYMBOLS: SymbolControl(paused=True)}, SYM).paused


def test_paused_symbol_blocks_opening_but_allows_closing():
    k = RiskKernel(RiskLimits())
    c = replace(ctx(), symbol_controls={SYM: SymbolControl(paused=True)})
    r = k.evaluate(SYM, 10, c, conviction=1.0)
    assert r.verdict is Verdict.VETO and any("symbol_paused" in x for x in r.reasons)

    held = replace(ctx(positions={SYM: 50}), symbol_controls={SYM: SymbolControl(paused=True)})
    assert k.evaluate(SYM, -50, held, reduce_only=True).verdict is Verdict.APPROVE  # exit still allowed
    flip = k.evaluate(SYM, -80, held, conviction=1.0)  # flip: close leg only
    assert flip.verdict is Verdict.RESIZE and flip.approved_qty == pytest.approx(-50)

    star = replace(ctx(), symbol_controls={ALL_SYMBOLS: SymbolControl(paused=True)})
    assert k.evaluate(SYM, 10, star, conviction=1.0).verdict is Verdict.VETO
    assert k.evaluate(SYM, 10, ctx(), conviction=1.0).verdict is Verdict.APPROVE  # resume == no control


def test_tighter_size_and_conviction_are_enforced_by_the_kernel():
    k = RiskKernel(RiskLimits())
    c = replace(ctx(equity=100_000), symbol_controls={SYM: SymbolControl(max_position_pct=0.10)})
    r = k.evaluate(SYM, 500, c, conviction=1.0)  # 500 * 100 = 50% wanted
    assert r.verdict is Verdict.RESIZE and r.approved_qty == pytest.approx(100)  # 10% cap

    c = replace(ctx(), symbol_controls={SYM: SymbolControl(min_conviction=0.7)})
    r = k.evaluate(SYM, 10, c, conviction=0.6)
    assert r.verdict is Verdict.VETO and any("conviction_below_threshold" in x for x in r.reasons)


def test_loose_db_row_cannot_loosen_limits():
    """Defense in depth: even if a bad row bypassed the bot's validation, the kernel takes the stricter value."""
    L = RiskLimits()
    k = RiskKernel(L)
    loose = SymbolControl(max_position_pct=5.0, min_conviction=0.01)
    c = replace(ctx(equity=100_000), symbol_controls={SYM: loose})
    r = k.evaluate(SYM, 10_000, c, conviction=1.0)
    assert r.approved_qty * 100 <= L.max_position_pct * 100_000 + 1e-6
    assert k.evaluate(SYM, 10, c, conviction=L.min_conviction - 0.01).verdict is Verdict.VETO


# --- the bot ---------------------------------------------------------------------

@pytest.fixture
def system(tmp_path):
    s = make_system(tmp_path)
    yield s
    s.close()


@pytest.fixture
def bot(system):
    return DeskBot(system.store, system.settings, clock=system.clock)


def commands(store):
    return store.query("SELECT * FROM desk_commands ORDER BY id")


def test_every_command_is_logged_including_rejected_and_unknown(bot, system):
    texts = ["pause AAPL", "gibberish", "disable kill switch", "set max size for AAPL to 90%", "status",
             "explain AAPL", "flatten all"]
    results = [bot.handle(t, user="alice") for t in texts]
    rows = commands(system.store)
    assert [r["text"] for r in rows] == texts
    assert [r["status"] for r in rows] == [x.status for x in results]
    assert all(r["user"] == "alice" and r["message"] for r in rows)
    assert [x.status for x in results] == ["done", "rejected", "rejected", "rejected", "done", "done",
                                           "needs_confirmation"]


def test_pause_and_resume_write_controls(bot, system):
    r = bot.handle("pause AAPL")
    assert r.status == "done" and system.store.symbol_controls()[SYM].paused
    row = system.store.query("SELECT * FROM symbol_controls WHERE symbol=?", (SYM,))[0]
    assert row["command_id"] == r.command_id
    bot.handle("resume AAPL")
    assert SYM not in system.store.symbol_controls()  # default control row removed


def test_controls_merge_and_reset(bot, system):
    bot.handle("cap AAPL at 20%")
    bot.handle("raise conviction threshold on AAPL to 0.5")
    bot.handle("pause AAPL")
    assert system.store.symbol_controls()[SYM] == SymbolControl(True, 0.20, 0.5)
    bot.handle("resume AAPL")
    assert system.store.symbol_controls()[SYM] == SymbolControl(False, 0.20, 0.5)
    bot.handle("reset AAPL")
    assert system.store.symbol_controls() == {}


@pytest.mark.parametrize("text", ["set max size for AAPL to 90%", "cap AAPL at 0", "max size AAPL 100%"])
def test_bot_rejects_loosening_size(bot, system, text):
    r = bot.handle(text)
    assert r.status == "rejected" and system.store.symbol_controls() == {}


def test_bot_rejects_conviction_below_global(bot, system):
    floor = system.settings.risk.min_conviction
    r = bot.handle(f"min conviction AAPL {floor / 2:.3f}")
    assert r.status == "rejected" and system.store.symbol_controls() == {}
    assert bot.handle("min conviction AAPL 1.5").status == "rejected"


def test_refusals_change_nothing(bot, system, tmp_path):
    kill = tmp_path / "KILL"
    system.kill_switch.engage("ops")
    before = kill.read_text()
    for t in ["disable the kill switch", "remove kill switch", "kill", "extend hold on AAPL to 10 days",
              "increase leverage to 4x", "buy 10 AAPL", "bypass risk"]:
        assert bot.handle(t).status == "rejected"
    assert kill.exists() and kill.read_text() == before
    assert system.store.symbol_controls() == {}
    assert system.settings.risk.max_hold_days == RiskLimits(**E2E_RISK).max_hold_days


# --- through the trading path ---------------------------------------------------

def test_pause_stops_entries_end_to_end(system, bot):
    bot.handle("pause AAPL")
    run(system, 4)
    assert system.execution_adapter.account().qty(SYM) == 0
    assert system.store.query("SELECT count(*) n FROM orders")[0]["n"] == 0
    bot.handle("resume AAPL")
    run(system, 2)
    assert system.execution_adapter.account().qty(SYM) > 0


def test_size_cap_applies_end_to_end(system, bot):
    bot.handle("cap AAPL at 5%")
    run(system, 4)
    acct = system.execution_adapter.account()
    p = next(p for p in acct.positions if p.symbol == SYM)
    assert abs(p.qty * p.mark) <= 0.05 * acct.equity * 1.02  # small mark drift after fill


def test_flatten_needs_confirmation_then_runs_through_kernel(system, bot):
    run(system, 3)
    assert system.execution_adapter.account().qty(SYM) > 0

    r = bot.handle("flatten AAPL", user="alice")
    assert r.status == "needs_confirmation"
    system.tick()  # same sim instant: still inside the confirmation window
    assert system.execution_adapter.account().qty(SYM) > 0  # nothing happens before confirmation

    c = bot.confirm(r.command_id, user="alice")
    assert c.status == "queued"
    system.tick()
    assert system.execution_adapter.account().qty(SYM) == 0

    row = system.store.desk_command(r.command_id)
    assert row["status"] == "applied" and row["result"][SYM]["order_status"] == "filled"
    d = system.store.query("SELECT * FROM decisions WHERE proposal_id=?", (row["result"][SYM]["proposal_id"],))[0]
    assert d["kind"] == "force_flatten"
    msg = system.store.query("SELECT source, payload FROM messages WHERE type='trade.proposal' AND "
                             "json_extract(payload,'$.proposal_id')=?", (d["proposal_id"],))[0]
    assert msg["source"] == "desk" and '"reduce_only": true' in msg["payload"]
    # forced exit -> re-entry cooldown: the agents do not immediately re-open
    run(system, 3)
    assert system.execution_adapter.account().qty(SYM) == 0
    assert bot.confirm(r.command_id).status == "rejected"  # cannot be replayed


def test_flatten_is_blocked_by_kill_switch(system, bot):
    run(system, 3)
    qty = system.execution_adapter.account().qty(SYM)
    assert qty > 0
    system.kill_switch.engage("halt")
    r = bot.handle("flatten all", confirm=True)
    assert r.status == "queued" and "kill switch is engaged" in r.message
    system.tick()
    assert system.execution_adapter.account().qty(SYM) == pytest.approx(qty)
    row = system.store.desk_command(r.command_id)
    assert row["status"] == "failed" and row["result"][SYM]["order_status"] == "blocked"


def test_flatten_when_flat_and_expiry(system, bot):
    r = bot.handle("flatten AAPL", confirm=True)
    run(system, 1)
    row = system.store.desk_command(r.command_id)
    assert row["status"] == "applied" and row["result"][SYM]["outcome"] == "already flat"

    r = bot.handle("flatten AAPL", confirm=True)
    system.clock.advance(QUEUE_TTL.total_seconds() + 1)
    system.tick()
    assert system.store.desk_command(r.command_id)["status"] == "expired"

    r = bot.handle("flatten AAPL")
    system.clock.advance(CONFIRM_TTL.total_seconds() + 1)
    assert bot.confirm(r.command_id).status == "rejected"
    assert system.store.desk_command(r.command_id)["status"] == "expired"


def test_explain_and_status(system, bot):
    assert "no risk decisions" in bot.handle("explain AAPL").message
    run(system, 3)
    bot.handle("cap AAPL at 30%")
    run(system, 1)
    ex = bot.handle("why AAPL")
    assert ex.status == "done"
    text = ex.message
    assert SYM in text and "Conviction" in text and "Sentiment" in text and "Flow" in text
    assert ex.data[SYM]["decision"]["verdict"] in ("approve", "resize", "veto")

    st = bot.handle("risk status")
    s = st.data
    assert s["kill_switch"]["engaged"] is False
    assert s["account"]["equity"] > 0
    pos = next(p for p in s["positions"] if p["symbol"] == SYM)
    assert pos["hold_days"] is not None and pos["days_to_force_flatten"] <= s["limits"]["max_hold_days"]
    assert pos["size_cap_pct"] == pytest.approx(0.30)
    assert "Kill switch: released" in st.message and SYM in st.message


def test_handle_command_function_for_dashboard(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "d.db"))
    monkeypatch.setenv("KILL_SWITCH_FILE", str(tmp_path / "KILL"))
    monkeypatch.setenv("SYMBOLS", "AAPL-PERP")
    res = handle_command("flatten AAPL", user="dash", env_file=None)
    assert res["status"] == "needs_confirmation" and isinstance(res["command_id"], int)
    assert confirm_command(res["command_id"], user="dash", env_file=None)["status"] == "queued"
    assert handle_command("pause AAPL", env_file=None)["status"] == "done"


def test_desk_never_imports_an_adapter():
    import ast

    import src.desk.bot as b
    import src.desk.parser as pa
    import src.desk.processor as p
    for mod in (b, p, pa):
        tree = ast.parse(open(mod.__file__, encoding="utf-8").read())
        imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        imported |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        assert not any(m and (m.startswith("src.adapters.") and m != "src.adapters.types"
                              or m.startswith("src.agents.execution")) for m in imported), (mod.__name__, imported)
        names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        assert not names & {"submit_order", "cancel_all", "execution_adapter"}
