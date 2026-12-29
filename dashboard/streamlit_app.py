"""Niyom Streamlit dashboard: a simple read-only view of the SQLite DB.

    streamlit run dashboard/streamlit_app.py

It writes only two things:
* the kill-switch file (engage/release buttons), and
* Desk Bot commands, via ``src.desk.DeskBot`` (``desk_commands`` / ``symbol_controls``).
It never talks to an adapter. Desk flattens are queued and executed by the runner
through the risk kernel, so the kill switch and every hard rule still apply.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.config import Settings, load_dotenv  # noqa: E402
from src.db.store import Store  # noqa: E402
from src.desk import DeskBot  # noqa: E402
from src.killswitch import KillSwitch  # noqa: E402

load_dotenv(ROOT / ".env")
try:
    SETTINGS = Settings.from_env(dotenv_path=None)
except Exception as exc:  # a config error shouldn't hide the dashboard
    st.warning(f"config error ({exc}); showing defaults")
    SETTINGS = Settings()


def _resolve(p: str) -> Path:
    path = Path(p)
    return path if path.is_absolute() else ROOT / path


DB_PATH = _resolve(SETTINGS.db_path)
KILL = KillSwitch(_resolve(SETTINGS.kill_switch_file), SETTINGS.kill_switch_env)

st.set_page_config(page_title="Niyom", layout="wide")


def connect() -> sqlite3.Connection | None:
    if not DB_PATH.exists():
        return None
    return sqlite3.connect(f"file:{DB_PATH.as_posix()}?mode=ro", uri=True, check_same_thread=False)


def q(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> pd.DataFrame:
    try:
        return pd.read_sql_query(sql, conn, params=params)
    except Exception as exc:  # missing table on a fresh DB, etc.
        st.caption(f"query failed: {exc}")
        return pd.DataFrame()


def age_str(ts: str | None) -> str:
    if not ts:
        return "n/a"
    secs = (datetime.now(timezone.utc) - datetime.fromisoformat(ts)).total_seconds()
    if secs < 120:
        return f"{secs:.0f}s ago"
    return f"{secs / 60:.0f}m ago" if secs < 7200 else f"{secs / 3600:.1f}h ago"


st.title("Niyom")

engaged, why = KILL.status()
c1, c2, c3 = st.columns([3, 1, 1])
c1.markdown(f"**Kill switch:** {'ENGAGED: ' + why if engaged else 'released'}")
if c2.button("Engage kill switch", type="primary", disabled=engaged):
    KILL.engage(f"dashboard {datetime.now(timezone.utc).isoformat()}")
    st.rerun()
if c3.button("Release kill file", disabled=not KILL.file_path.exists()):
    KILL.disengage()
    st.rerun()

conn = connect()
if conn is None:
    st.info(f"No database at `{DB_PATH}` yet. Start the runner: `python -m src.runner`.")
    st.stop()


def desk_bot() -> DeskBot:
    return DeskBot(Store(str(DB_PATH)), replace(SETTINGS, db_path=str(DB_PATH), kill_switch_file=str(KILL.file_path)))


def desk_call(fn_name: str, *args, **kw) -> None:
    bot = desk_bot()
    try:
        st.session_state["desk_last"] = getattr(bot, fn_name)(*args, **kw).to_dict()
    finally:
        bot.store.close()


st.subheader("Desk")
st.caption("Plain-language commands. The desk never places trades: it pauses names, tightens per-name limits, "
           "explains decisions, or queues reduce-only flattens for the risk kernel. Type `help` for the list.")
with st.form("desk", clear_on_submit=True):
    desk_text = st.text_input("Command", placeholder="pause AAPL · cap TSLA at 20% · flatten all · explain NVDA · status")
    desk_sent = st.form_submit_button("Send")
if desk_sent and desk_text.strip():
    desk_call("handle", desk_text, user="dashboard")
last = st.session_state.get("desk_last")
if last:
    box = {"done": st.success, "queued": st.info, "needs_confirmation": st.warning}.get(last["status"], st.error)
    box(f"#{last['command_id']} {last['intent']}: {last['status']}")
    st.text(last["message"])
    if last["status"] == "needs_confirmation":
        b1, b2, _ = st.columns([1, 1, 4])
        if b1.button("Confirm", type="primary"):
            desk_call("confirm", last["command_id"], user="dashboard")
            st.rerun()
        if b2.button("Cancel"):
            bot = desk_bot()
            try:
                bot.store.update_desk_command(last["command_id"], status="cancelled", message="cancelled on dashboard")
            finally:
                bot.store.close()
            st.session_state.pop("desk_last")
            st.rerun()

refresh = st.sidebar.number_input("Auto-refresh (s, 0 = off)", min_value=0, max_value=600, value=15)
st.sidebar.caption(f"DB: `{DB_PATH}`")


def render() -> None:
    run = q(conn, "SELECT * FROM runs ORDER BY started_at DESC LIMIT 1")
    acct = q(conn, "SELECT ts, equity, cash, gross_notional, positions FROM account_snapshots ORDER BY id DESC LIMIT 1")
    day = q(conn, "SELECT * FROM daily_state ORDER BY day DESC LIMIT 1")

    m = st.columns(6)
    if not run.empty:
        r = run.iloc[0]
        m[0].metric("Mode", str(r["mode"]).upper())
        m[1].metric("Run", str(r["status"]), help=f"run_id {r['run_id']}")
        m[2].metric("Heartbeat", age_str(r["last_heartbeat"]))
    if not acct.empty:
        a = acct.iloc[0]
        m[3].metric("Equity", f"{a['equity']:,.2f}")
        lev = a["gross_notional"] / a["equity"] if a["equity"] else 0.0
        m[4].metric("Gross leverage", f"{lev:.2f}x", help=f"max {SETTINGS.risk.max_leverage}x")
        if not day.empty:
            d = day.iloc[0]
            m[5].metric("Day PnL", f"{a['equity'] / d['start_equity'] - 1:+.2%}",
                        help=f"stop at -{SETTINGS.risk.daily_loss_stop_pct:.1%}")
            if d["loss_stop_triggered_at"]:
                st.error(f"Daily loss stop triggered at {d['loss_stop_triggered_at']}")

    eq = q(conn, "SELECT ts, equity FROM account_snapshots ORDER BY id DESC LIMIT 5000")
    if not eq.empty:
        eq["ts"] = pd.to_datetime(eq["ts"])
        st.subheader("Equity")
        st.line_chart(eq.sort_values("ts").set_index("ts")["equity"])

    st.subheader("Positions")
    positions = pd.DataFrame(json.loads(acct.iloc[0]["positions"])) if not acct.empty else pd.DataFrame()
    if positions.empty:
        st.caption("Flat.")
    else:
        states = q(conn, "SELECT symbol, opened_at, last_forced_exit_at FROM position_state")
        positions = positions.drop(columns=["opened_at"], errors="ignore").merge(states, on="symbol", how="left")
        positions["notional"] = (positions["qty"] * positions["mark"]).abs()
        positions["upnl"] = positions["qty"] * (positions["mark"] - positions["entry_price"])
        as_of = pd.Timestamp(acct.iloc[0]["ts"])
        positions["hold_days"] = (as_of - pd.to_datetime(positions["opened_at"])).dt.total_seconds() / 86400
        positions["max_hold_days"] = SETTINGS.risk.max_hold_days
        st.dataframe(positions, hide_index=True)

    left, right = st.columns(2)
    with left:
        st.subheader("Latest signals")
        sig = q(conn, """
            SELECT m.type, m.ts, m.payload FROM messages m
            JOIN (SELECT type, json_extract(payload, '$.symbol') AS sym, MAX(ts) AS mts FROM messages
                  WHERE type IN ('signal.sentiment', 'signal.flow') GROUP BY 1, 2) x
              ON m.type = x.type AND json_extract(m.payload, '$.symbol') = x.sym AND m.ts = x.mts""")
        rows = []
        for _, r in sig.iterrows():
            p = json.loads(r["payload"])
            rows.append({"type": r["type"].split(".")[-1], "symbol": p["symbol"], "bias": p["bias"],
                         "horizon_d": p.get("horizon_days"), "confidence": p.get("confidence"),
                         "crowded": p.get("crowded_score"), "missing": ",".join(p.get("sources_missing", [])),
                         "anomaly": p.get("anomaly_severity"), "mom_z": p.get("momentum_z"),
                         "vol_ratio": p.get("volume_ratio"), "funding_apr": p.get("funding_apr"),
                         "basis_bps": p.get("basis_bps"), "ts": r["ts"]})
        if rows:
            st.dataframe(pd.DataFrame(rows).drop_duplicates(["type", "symbol"]), hide_index=True)
    with right:
        st.subheader("Risk decisions")
        st.dataframe(q(conn, "SELECT ts, symbol, kind, verdict, json_extract(metrics, '$.conviction') AS conviction,"
                             " json_extract(metrics, '$.size_pct') AS size_pct, requested_qty, approved_qty, reasons"
                             " FROM decisions ORDER BY id DESC LIMIT 50"), hide_index=True)

    st.subheader("Orders")
    st.dataframe(q(conn, "SELECT ts, symbol, side, qty, kind, status, filled_qty, avg_price, fee, mode, message"
                         " FROM orders ORDER BY ts DESC LIMIT 100"), hide_index=True)

    dl, dr = st.columns([3, 1])
    with dl:
        st.subheader("Desk commands")
        st.dataframe(q(conn, "SELECT id, ts, user, text, intent, status, message FROM desk_commands"
                             " ORDER BY id DESC LIMIT 50"), hide_index=True)
    with dr:
        st.subheader("Desk controls")
        ctl = q(conn, "SELECT symbol, paused, max_position_pct, min_conviction, updated_by FROM symbol_controls")
        if ctl.empty:
            st.caption("None (global limits only).")
        else:
            st.dataframe(ctl, hide_index=True)

    st.subheader("Events")
    st.dataframe(q(conn, "SELECT ts, level, event, detail FROM events ORDER BY id DESC LIMIT 100"), hide_index=True)


if refresh and hasattr(st, "fragment"):
    st.fragment(run_every=refresh)(render)()
else:
    render()
    if st.sidebar.button("Refresh"):
        st.rerun()
