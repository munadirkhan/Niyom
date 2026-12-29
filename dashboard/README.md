# Niyom desk

Read-only trading dashboard for the Niyom runner. It does not import or modify `src/`. When `data/niyom.db` is missing or empty, the desk serves a labeled **SIM** book so the first screen can be reviewed immediately.

## Run

From the repository root, with the project venv:

```powershell
.\.venv\Scripts\pip.exe install -r dashboard\requirements.txt
.\.venv\Scripts\python.exe dashboard\app.py
```

Open [http://127.0.0.1:8787](http://127.0.0.1:8787).

The server binds `0.0.0.0` and honors `PORT` (default `8787`).

## Data source

| Condition | What the desk shows |
|---|---|
| No DB, or `account_snapshots` empty | Mock book, quiet SIM mark |
| Runner has written snapshots | Live SQLite (`data/niyom.db`) |
| `NIYOM_DASHBOARD_SOURCE=mock` | Force mock |
| `?` query is not used; set the env var to force a source |

Override paths with the same names the core uses:

- `DB_PATH` or `NIYOM_DB` (default `data/niyom.db`)
- `KILL_SWITCH_FILE` (default `data/KILL`)
- `KILL_SWITCH=1` is treated as engaged
- Risk display limits: `RISK_MAX_POSITION_PCT`, `RISK_MIN_CONVICTION`, `RISK_SIZE_FLOOR_PCT`, `RISK_SIZE_CEILING_PCT`, `RISK_MAX_LEVERAGE`, `RISK_MAX_HOLD_DAYS`, `RISK_DAILY_LOSS_STOP_PCT`

SQLite is opened read-only (`mode=ro`) so the dashboard can sit beside a WAL writer.

## Schema mapping (v1)

| Desk panel | Source |
|---|---|
| Equity curve, cash, gross | `account_snapshots` |
| Price chart | `market.snapshot` marks aggregated to 5m candles; falls back to latest `market.bars` |
| Agent levels | `chart.level` / `agent.level` / `signal.level` messages, plus derived ENTRY / MARK / VWAP / session high-low |
| Open positions | latest `account_snapshots.positions` JSON + `position_state.opened_at` |
| Day PnL | `daily_state.start_equity` vs latest equity |
| Daily loss stop | `daily_state.loss_stop_triggered_at` and day PnL vs 3% default |
| Max-hold countdown | `position_state.opened_at` vs `RISK_MAX_HOLD_DAYS` |
| Signal tape | latest `signal.sentiment` + `signal.flow` per symbol; conviction and size reconstructed with the same combine/size rules as the core (`0.45` sentiment + `0.55` flow, trade only when signs agree) |
| Agent prints | `messages` where type is `signal.sentiment` or `signal.flow` |
| Risk decisions | `decisions` |
| Agent heartbeats | latest sentiment / flow print, latest risk decision, latest fill |
| Decision log | last 8 reconstructed actions from signals, decisions, and fills |
| Run / heartbeat | `runs` |
| Event tape | `events` |
| Fills | `fills` |
| Funding paid | **estimated**: schema v1 has no funding table. The desk reconstructs `−qty × mark × funding_rate × dt` from positions and `market.snapshot` messages. Treat as approximate until the core persists funding. |
| Kill switch | `data/KILL` or `KILL_SWITCH`. The latch on the desk writes/removes the kill file, which is the live toggle described by the core. |
| Desk Bot | `POST /api/desk`. Calls `src.desk.handle_command` / `confirm_command`. Forwards to `DESK_BOT_URL` when that endpoint is set. Local echo is only a fallback if the desk interface cannot run. |

## Once the core is running

1. Start the runner so it creates `data/niyom.db`.
2. Start this desk.
3. Confirm the SIM mark disappears and the run id matches `runs.run_id`.

If the SIM mark stays up, the DB path is wrong or the runner has not logged an account snapshot yet.

User drawings stay in the browser (`localStorage`). Agents can write chart levels by logging a `chart.level` message with `symbol`, `price`, and `label`.
