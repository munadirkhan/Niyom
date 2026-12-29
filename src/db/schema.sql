-- Niyom SQLite schema (schema version 1).
-- Timestamps are ISO-8601 UTC strings. JSON columns hold serialized objects.

CREATE TABLE IF NOT EXISTS runs (
    run_id          TEXT PRIMARY KEY,
    started_at      TEXT NOT NULL,
    mode            TEXT NOT NULL,              -- paper | live
    market_data     TEXT NOT NULL,
    execution       TEXT NOT NULL,
    last_heartbeat  TEXT,
    ended_at        TEXT,
    status          TEXT NOT NULL DEFAULT 'running',
    config_json     TEXT
);

-- Every bus message, verbatim (full audit trail of agent communication).
CREATE TABLE IF NOT EXISTS messages (
    id              TEXT PRIMARY KEY,
    ts              TEXT NOT NULL,
    type            TEXT NOT NULL,
    source          TEXT NOT NULL,
    correlation_id  TEXT,
    payload         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_type_ts ON messages(type, ts);
CREATE INDEX IF NOT EXISTS idx_messages_corr ON messages(correlation_id);

-- Every risk-kernel decision.
CREATE TABLE IF NOT EXISTS decisions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    decision_id     TEXT NOT NULL UNIQUE,       -- bus message id of the RISK_DECISION
    ts              TEXT NOT NULL,
    proposal_id     TEXT NOT NULL,
    symbol          TEXT NOT NULL,
    kind            TEXT NOT NULL,              -- rebalance | force_flatten
    verdict         TEXT NOT NULL,              -- approve | resize | veto
    requested_qty   REAL NOT NULL,
    approved_qty    REAL NOT NULL,
    mark            REAL,
    reasons         TEXT NOT NULL,              -- JSON array
    metrics         TEXT NOT NULL               -- JSON object
);
CREATE INDEX IF NOT EXISTS idx_decisions_ts ON decisions(ts);

-- Every order attempt, including ones blocked locally (kill switch, stale intent).
CREATE TABLE IF NOT EXISTS orders (
    client_order_id TEXT PRIMARY KEY,
    ts              TEXT NOT NULL,
    intent_id       TEXT NOT NULL,
    proposal_id     TEXT NOT NULL,
    decision_id     TEXT NOT NULL,
    symbol          TEXT NOT NULL,
    side            TEXT NOT NULL,
    qty             REAL NOT NULL,
    order_type      TEXT NOT NULL,
    reduce_only     INTEGER NOT NULL,
    kind            TEXT NOT NULL,
    mode            TEXT NOT NULL,
    status          TEXT NOT NULL,
    venue_order_id  TEXT,
    filled_qty      REAL NOT NULL DEFAULT 0,
    avg_price       REAL,
    fee             REAL NOT NULL DEFAULT 0,
    message         TEXT,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_orders_ts ON orders(ts);

CREATE TABLE IF NOT EXISTS fills (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              TEXT NOT NULL,
    client_order_id TEXT NOT NULL REFERENCES orders(client_order_id),
    symbol          TEXT NOT NULL,
    side            TEXT NOT NULL,
    qty             REAL NOT NULL,
    price           REAL NOT NULL,
    fee             REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS account_snapshots (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              TEXT NOT NULL,
    equity          REAL NOT NULL,
    cash            REAL NOT NULL,
    gross_notional  REAL NOT NULL,
    positions       TEXT NOT NULL               -- JSON array
);
CREATE INDEX IF NOT EXISTS idx_account_ts ON account_snapshots(ts);

-- System-owned hold clock. Survives restarts so max-hold cannot be reset by rebooting.
CREATE TABLE IF NOT EXISTS position_state (
    symbol              TEXT PRIMARY KEY,
    side                INTEGER NOT NULL DEFAULT 0,  -- -1, 0, +1
    opened_at           TEXT,
    last_forced_exit_at TEXT,
    updated_at          TEXT NOT NULL
);

-- Start-of-day equity baseline (UTC day). Survives restarts so the daily stop cannot be reset.
CREATE TABLE IF NOT EXISTS daily_state (
    day                     TEXT PRIMARY KEY,
    start_equity            REAL NOT NULL,
    loss_stop_triggered_at  TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT NOT NULL,
    level   TEXT NOT NULL,
    event   TEXT NOT NULL,
    detail  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);

-- ---------------------------------------------------------------------------
-- v2: Desk Bot
-- ---------------------------------------------------------------------------

-- Operator controls per symbol ('*' = all). Tighten-only: the kernel takes the stricter of
-- these and the global RiskLimits, so a row here can never loosen risk.
CREATE TABLE IF NOT EXISTS symbol_controls (
    symbol              TEXT PRIMARY KEY,
    paused              INTEGER NOT NULL DEFAULT 0,
    max_position_pct    REAL,
    min_conviction      REAL,
    updated_at          TEXT NOT NULL,
    updated_by          TEXT,
    command_id          INTEGER
);

-- Every Desk Bot command and its result, including rejected and unparsed ones.
CREATE TABLE IF NOT EXISTS desk_commands (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              TEXT NOT NULL,
    user            TEXT NOT NULL,
    text            TEXT NOT NULL,
    intent          TEXT,
    params          TEXT NOT NULL DEFAULT '{}',   -- JSON
    status          TEXT NOT NULL,                -- done | queued | needs_confirmation | rejected | error |
                                                  -- applied | failed | expired
    message         TEXT,
    result          TEXT NOT NULL DEFAULT '{}',   -- JSON
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_desk_status ON desk_commands(status);
