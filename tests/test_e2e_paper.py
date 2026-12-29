"""End-to-end paper path: mock market data -> agents -> risk kernel -> paper execution -> SQLite."""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from datetime import timedelta

import pytest

from src.adapters.mock import MockMarketDataAdapter
from src.adapters.paper import PaperExecutionAdapter
from src.adapters.registry import AdapterConfigError, build_execution
from src.agents.flow import FlowParams
from src.agents.sentiment import MockHeadlineSource
from src.bus.messages import Message, OrderIntent
from src.clock import SimClock, parse_dt
from src.config import LIVE_ACK_VALUE, ConfigError, PortfolioConfig, Settings
from src.risk.limits import RiskLimits
from src.runner import TradingSystem

SYM = "AAPL-PERP"


E2E_RISK = dict(min_conviction=0.10)  # plumbing tests: let modest mock signals trade


def make_system(tmp_path, *, bias=0.9, risk: RiskLimits | None = None, **settings_kw) -> TradingSystem:
    """Mock world where sentiment and flow agree bullish: positive news, shorts paying funding,
    mark slightly below oracle. Price-reversal/volume terms are switched off so the direction
    is stable over multi-day runs (those terms are unit-tested separately)."""
    risk = risk or RiskLimits(**E2E_RISK)
    settings = Settings(
        symbols=(SYM,),
        db_path=str(tmp_path / "e2e.db"),
        kill_switch_file=str(tmp_path / "KILL"),
        tick_interval_sec=3600,
        risk=risk,
        portfolio=PortfolioConfig(exit_conviction=risk.min_conviction),
        **settings_kw,
    )
    clock = SimClock()
    md = MockMarketDataAdapter({"seed": 3}, clock=clock)
    md.set_funding_override(SYM, -0.6 / 8760)  # -60% APR: shorts pay, longs receive
    md.set_basis_override(SYM, -0.002)
    sources = [MockHeadlineSource(clock, bias_by_ticker={"AAPL": bias})]
    system = TradingSystem(settings, clock=clock, market_data=md, headline_sources=sources)
    system.flow.p = FlowParams(w_reversal=0.0, w_volume=0.0)
    return system


def run(system: TradingSystem, ticks: int, step_sec: float = 3600) -> None:
    for _ in range(ticks):
        assert system.safe_tick()
        system.clock.advance(step_sec)


def test_paper_end_to_end_logs_everything(tmp_path):
    s = make_system(tmp_path)
    run(s, 3)
    q = s.store.query
    types = {r["type"] for r in q("SELECT DISTINCT type FROM messages")}
    assert {"market.snapshot", "market.bars", "account.snapshot", "signal.sentiment", "signal.flow",
            "trade.proposal", "risk.decision", "order.intent", "order.report"} <= types

    orders = q("SELECT * FROM orders")
    assert orders and all(o["status"] == "filled" and o["mode"] == "paper" for o in orders)
    assert q("SELECT count(*) n FROM fills")[0]["n"] == len(orders)
    # every order traces back to a logged risk decision
    for o in orders:
        d = q("SELECT verdict FROM decisions WHERE decision_id=?", (o["decision_id"],))
        assert d and d[0]["verdict"] in ("approve", "resize")
    # every proposal got exactly one decision
    n_props = q("SELECT count(*) n FROM messages WHERE type='trade.proposal'")[0]["n"]
    assert q("SELECT count(*) n FROM decisions")[0]["n"] == n_props

    acct = s.execution_adapter.account()
    assert acct.qty(SYM) > 0  # bullish news + flow agree -> long
    conv = s.portfolio.last[SYM].conviction
    assert conv > 0 and s.portfolio.last[SYM].direction == 1
    assert acct.position(SYM).notional <= 0.60 * acct.equity * 1.01  # never above the hard cap
    props = [json.loads(r["payload"]) for r in q("SELECT payload FROM messages WHERE type='trade.proposal'")]
    assert all(p["conviction"] is not None for p in props if p["kind"] == "rebalance")
    assert q("SELECT side FROM position_state WHERE symbol=?", (SYM,))[0]["side"] == 1
    assert q("SELECT count(*) n FROM events WHERE level='error'")[0]["n"] == 0


def test_max_hold_enforced_end_to_end(tmp_path):
    risk = RiskLimits(max_hold_days=1, reentry_cooldown_hours=6, **E2E_RISK)
    s = make_system(tmp_path, risk=risk)
    run(s, 24 * 4)

    flat = s.store.query("SELECT * FROM orders WHERE kind='force_flatten' AND status='filled' ORDER BY ts")
    assert len(flat) >= 2, "constant bullish signal must be repeatedly force-flattened"

    # Reconstruct continuous holding stretches from account snapshots; none may exceed max hold + 1 tick.
    snaps = s.store.query("SELECT ts, positions FROM account_snapshots ORDER BY id")
    opened, longest = None, timedelta(0)
    for row in snaps:
        ts = parse_dt(row["ts"])
        qty = sum(p["qty"] for p in json.loads(row["positions"]) if p["symbol"] == SYM)
        if qty and opened is None:
            opened = ts
        elif not qty:
            opened = None
        if opened is not None:
            longest = max(longest, ts - opened)
    assert longest <= timedelta(days=1, hours=1)

    # Re-entry cooldown: no opening fill within 6h after a forced exit.
    for f in flat:
        t0 = parse_dt(f["ts"])
        reopen = s.store.query("SELECT ts FROM orders WHERE kind='rebalance' AND status='filled' AND ts>? AND ts<?",
                               (t0.isoformat(), (t0 + timedelta(hours=6)).isoformat()))
        assert reopen == []


def test_kill_switch_file_blocks_every_order(tmp_path):
    s = make_system(tmp_path)
    s.kill_switch.engage("test halt")
    run(s, 3)
    orders = s.store.query("SELECT status, message FROM orders")
    assert orders and all(o["status"] == "blocked" and "kill switch" in o["message"] for o in orders)
    assert s.store.query("SELECT count(*) n FROM fills")[0]["n"] == 0
    assert s.execution_adapter.account().positions == ()
    assert s.store.query("SELECT count(*) n FROM events WHERE event='order_blocked_kill_switch'")[0]["n"] > 0

    s.kill_switch.disengage()
    run(s, 1)
    assert s.store.query("SELECT count(*) n FROM fills")[0]["n"] > 0


def test_kill_switch_env_flag(tmp_path, monkeypatch):
    monkeypatch.setenv("KILL_SWITCH", "1")
    s = make_system(tmp_path)
    run(s, 2)
    assert s.store.query("SELECT count(*) n FROM fills")[0]["n"] == 0


def test_kill_switch_blocks_force_flatten_too(tmp_path):
    s = make_system(tmp_path, risk=RiskLimits(max_hold_days=1, **E2E_RISK))
    run(s, 2)
    assert s.execution_adapter.account().qty(SYM) > 0
    s.kill_switch.engage()
    run(s, 30)
    assert s.execution_adapter.account().qty(SYM) > 0  # human override outranks automated exits
    blocked = s.store.query("SELECT count(*) n FROM orders WHERE kind='force_flatten' AND status='blocked'")
    assert blocked[0]["n"] > 0


def test_only_risk_gate_can_authorize_orders(tmp_path):
    s = make_system(tmp_path)
    run(s, 1)
    n_before = s.store.query("SELECT count(*) n FROM orders")[0]["n"]
    rogue = OrderIntent(intent_id=uuid.uuid4().hex, proposal_id="p", decision_id="d", symbol=SYM, side="buy",
                        qty=10, reduce_only=False, kind="rebalance", created_at=s.clock.now().isoformat())
    s.bus.publish(Message.of(rogue, source="portfolio", ts=s.clock.now()))
    assert s.store.query("SELECT count(*) n FROM orders")[0]["n"] == n_before
    assert s.store.query("SELECT count(*) n FROM events WHERE event='unauthorized_order_intent'")[0]["n"] == 1


def test_restart_preserves_hold_clock_and_daily_baseline(tmp_path):
    s = make_system(tmp_path)
    run(s, 2)
    opened = s.store.get_position_state(SYM).opened_at
    day_rows = s.store.query("SELECT * FROM daily_state")
    s.store.close()

    from src.db.store import Store
    reopened = Store(tmp_path / "e2e.db")
    assert reopened.get_position_state(SYM).opened_at == opened
    assert reopened.query("SELECT * FROM daily_state") == day_rows


# --- mode safety ------------------------------------------------------------

def test_live_mode_requires_explicit_ack():
    with pytest.raises(ConfigError):
        Settings.from_env({"TRADING_MODE": "live"})
    s = Settings.from_env({"TRADING_MODE": "live", "LIVE_TRADING_ACK": LIVE_ACK_VALUE})
    assert s.mode == "live"


def test_paper_mode_never_loads_external_execution_adapter():
    clock = SimClock()
    md = MockMarketDataAdapter(clock=clock)
    ex = build_execution(mode="paper", path="does.not.exist:Adapter", options={}, clock=clock, market_data=md,
                         paper_starting_equity=1000, paper_fee_bps=0, paper_slippage_bps=0)
    assert ex.is_paper


def paper_factory(options, clock, market_data):
    """A 'live' factory that (wrongly) returns a paper adapter."""
    return PaperExecutionAdapter(market_data, clock=clock)


def test_live_mode_rejects_paper_adapter():
    clock = SimClock()
    md = MockMarketDataAdapter(clock=clock)
    with pytest.raises(AdapterConfigError, match="is_paper"):
        build_execution(mode="live", path="test_e2e_paper:paper_factory", options={}, clock=clock,
                        market_data=md, paper_starting_equity=1000, paper_fee_bps=0, paper_slippage_bps=0)


def test_live_mode_requires_adapter_path():
    clock = SimClock()
    with pytest.raises(AdapterConfigError, match="EXECUTION_ADAPTER"):
        build_execution(mode="live", path=None, options={}, clock=clock, market_data=MockMarketDataAdapter(clock=clock),
                        paper_starting_equity=1000, paper_fee_bps=0, paper_slippage_bps=0)


def test_config_rejects_hold_above_hard_cap():
    with pytest.raises(ConfigError):
        Settings.from_env({"RISK_MAX_HOLD_DAYS": "10"})


def test_settings_env_options_prefix():
    s = Settings.from_env({"EXECUTION_OPT_API_KEY": "s3cr3t-value", "MARKET_DATA_OPT_SEED": "5",
                           "X_BEARER_TOKEN": "tok-123"})
    assert s.execution_options == {"api_key": "s3cr3t-value"} and s.market_data_options == {"seed": "5"}
    dumped = json.dumps(s.redacted())
    assert "s3cr3t-value" not in dumped and "tok-123" not in dumped


def test_settings_replace_keeps_validation():
    with pytest.raises(ValueError):
        replace(RiskLimits(), max_hold_days=30)


def test_env_example_parses_to_valid_settings():
    from pathlib import Path

    from src.config import load_dotenv
    env: dict[str, str] = {}
    load_dotenv(Path(__file__).resolve().parents[1] / ".env.example", environ=env)
    s = Settings.from_env(env)
    assert s.mode == "paper" and s.risk.max_position_pct == 0.60 and s.risk.min_conviction == 0.35
    assert s.portfolio.w_sentiment == 0.45 and s.sentiment.scorer == "vader"
    assert s.sentiment.reddit_subreddits == ("wallstreetbets", "stocks", "pennystocks")
