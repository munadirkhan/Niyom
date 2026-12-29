"""Desk Bot: operator commands in plain language. See ``bot.py`` for the safety model.

Dashboard / API entry point::

    from src.desk import handle_command
    handle_command("pause AAPL", user="alice")            # -> dict (JSON-serializable)
    handle_command("flatten all")                         # -> status "needs_confirmation", command_id
    confirm_command(command_id, user="alice")             # -> status "queued"
"""

from __future__ import annotations

from typing import Any

from src.desk.bot import DeskBot, DeskResult
from src.desk.parser import Intent, ParsedCommand, parse

__all__ = ["DeskBot", "DeskResult", "Intent", "ParsedCommand", "confirm_command", "handle_command", "parse"]


def _bot(env_file: str | None) -> DeskBot:
    from src.config import Settings
    from src.db.store import Store

    settings = Settings.from_env(dotenv_path=env_file)
    return DeskBot(Store(settings.db_path), settings)


def handle_command(text: str, *, user: str = "desk", confirm: bool = False, env_file: str | None = ".env"
                   ) -> dict[str, Any]:
    """One-shot entry point for dashboards and HTTP handlers. Returns DeskResult.to_dict()."""
    bot = _bot(env_file)
    try:
        return bot.handle(text, user=user, confirm=confirm).to_dict()
    finally:
        bot.store.close()


def confirm_command(command_id: int, *, user: str = "desk", env_file: str | None = ".env") -> dict[str, Any]:
    bot = _bot(env_file)
    try:
        return bot.confirm(command_id, user=user).to_dict()
    finally:
        bot.store.close()
