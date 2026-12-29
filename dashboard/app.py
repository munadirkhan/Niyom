"""Niyom desk server.

Run from the repository root:

    .\\.venv\\Scripts\\python.exe dashboard\\app.py

Binds 0.0.0.0:$PORT (default 8787). Reads SQLite; never writes trading tables.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dashboard.book import db_path, db_ready, load_snapshot, resolve_source, set_kill
from dashboard.desk_echo import echo_command


def _run_desk_command(text: str, *, confirm: bool = False, command_id: int | None = None) -> dict:
    try:
        from src.desk import confirm_command, handle_command
    except Exception:
        return echo_command(text, confirm=confirm, command_id=command_id)
    try:
        if confirm and command_id is not None:
            result = confirm_command(int(command_id), user="dashboard")
        else:
            result = handle_command(text, user="dashboard", confirm=confirm)
        if isinstance(result, dict):
            result.setdefault("source", "desk")
            return result
    except Exception:
        return echo_command(text, confirm=confirm, command_id=command_id)
    return echo_command(text, confirm=confirm, command_id=command_id)

STATIC = Path(__file__).resolve().parent / "static"

app = FastAPI(title="Niyom Desk", docs_url=None, redoc_url=None)


@app.middleware("http")
async def no_cache_static(request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    return response


app.mount("/static", StaticFiles(directory=STATIC), name="static")


class KillBody(BaseModel):
    engage: bool
    reason: str = Field(default="dashboard", max_length=200)
    source: str | None = None


class DeskBody(BaseModel):
    text: str = Field(default="", max_length=500)
    confirm: bool = False
    command_id: int | None = None


def _desk_bot_url() -> str | None:
    url = (os.environ.get("DESK_BOT_URL") or os.environ.get("NIYOM_DESK_BOT_URL") or "").strip()
    return url or None


def _forward_desk(payload: dict) -> dict | None:
    url = _desk_bot_url()
    if not url:
        return None
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
        raise HTTPException(status_code=502, detail=f"Desk Bot endpoint failed: {exc}") from exc
    if not isinstance(body, dict):
        raise HTTPException(status_code=502, detail="Desk Bot endpoint returned a non-object.")
    body.setdefault("source", "desk")
    return body


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/api/health")
def health() -> dict:
    path = db_path()
    return {
        "ok": True,
        "db_path": str(path),
        "db_ready": db_ready(path),
        "source": resolve_source(None),
    }


@app.get("/api/snapshot")
def snapshot(source: str | None = None) -> dict:
    return load_snapshot(source)


@app.post("/api/kill")
def kill(body: KillBody) -> dict:
    source = resolve_source(body.source)
    try:
        status = set_kill(body.engage, source=source, reason=body.reason or "dashboard")
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"kill switch write failed: {exc}") from exc
    return {"ok": True, "source": source, "kill": status}


@app.post("/api/desk")
def desk_command(body: DeskBody) -> dict:
    payload = {"text": body.text, "user": "dashboard", "confirm": body.confirm, "command_id": body.command_id}
    forwarded = _forward_desk(payload)
    if forwarded is not None:
        return forwarded
    return _run_desk_command(body.text, confirm=body.confirm, command_id=body.command_id)


def main() -> None:
    import uvicorn

    host = os.environ.get("DASHBOARD_HOST", "0.0.0.0")
    port = int(os.environ.get("PORT") or os.environ.get("DASHBOARD_PORT") or "8787")
    uvicorn.run(app, host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
