# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

FastAPI + single HTML/JS page, self-contained under `dashboard/`. Confirmed by the user. The trading core remains Python under `src/`; the dashboard only reads the SQLite store and kill-switch file.

## Users

The primary user is the operator of Niyom, a short-term equity-perpetual multi-agent system. They watch the book, risk limits, and agent flow while the runner is live (paper by default). The same first screen is also used as a quant-interview screenshot, so it must read as a real desk monitor, not a demo toy.

## Product Purpose

Niyom runs sentiment, flow, portfolio, risk-gate, and execution agents against equity perps, with a hard short-term hold constraint and a daily loss stop. The dashboard exists so an operator can see equity, positions, signals, funding, daily PnL, and risk status (kill switch, daily loss, max-hold countdown) without reading logs or SQL.

Success: within one screen, the operator can tell whether the book is safe, what is open, what the agents last decided, and how close the system is to a forced flatten.

## Positioning

A read-only desk for a multi-agent equity-perp book whose risk kernel, hold clock, and kill switch are first-class, not a generic crypto PnL page.

## Operating Context

- Core runner writes SQLite at `data/niyom.db` (override with `DB_PATH`).
- Kill switch file defaults to `data/KILL`; env `KILL_SWITCH` can also engage it.
- Default universe: `AAPL-PERP`, `NVDA-PERP`, `TSLA-PERP`.
- Paper starting equity: 100,000.
- Risk defaults: 10% max position, 2.0x max leverage, 5-day max hold (hard cap 7), 3% daily loss stop.
- Dashboard must not modify anything under `src/`.

## Capabilities and Constraints

Confirmed dashboard capabilities:
- Equity curve, open positions, recent signals, funding paid, daily PnL, risk status.
- Read schema v1 tables: `runs`, `messages`, `decisions`, `orders`, `fills`, `account_snapshots`, `position_state`, `daily_state`, `events`.
- Fall back to realistic mock data when the DB is missing or empty, with a visible SIM / MOCK tape.
- Quiet mock labeling so synthetic PnL is never mistaken for a live book.

Undecided:
- Live venue adapters (private/).
- Whether funding paid will later be persisted as its own series; schema v1 has no funding table, so the dashboard reconstructs an estimate from snapshots and market messages.

## Brand Commitments

Name: Niyom. User-requested look: real quant trading terminal at Citadel / Jane Street / Two Sigma craft level. Dark theme, tight typography, precise numbers, subtle borders, no cartoon UI.

## Evidence on Hand

- Schema: `src/db/schema.sql`
- Store: `src/db/store.py`
- Config defaults: `src/config.py`
- Risk limits: `src/risk/limits.py`
- Kill switch: `src/killswitch.py`
- No live trading results, testimonials, or production screenshots.

## Product Principles

1. Risk state is visible before PnL storytelling.
2. Numbers are exact, labeled, and never decorative.
3. Synthetic data is marked; live data is never faked as live.
4. The dashboard observes the core; it does not become a second trading engine.
5. Short-term hold and daily-loss constraints stay on screen.

## Accessibility & Inclusion

No product-specific requirement was established. Desk UI still needs readable contrast, keyboard-reachable kill switch, and tabular figures that do not rely on color alone.
