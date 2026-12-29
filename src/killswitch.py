"""Kill switch, checked by the Execution agent immediately before every order.

Engaged if EITHER:
  * the kill file exists (default ``data/KILL``). This is the live toggle: create
    it from a shell or the dashboard and the next order attempt is blocked.
  * the env flag is truthy (``KILL_SWITCH=1``). It is read from the process
    environment on every check, but an env change only reaches a process when
    it starts, so use the file for a running system.

While engaged, EVERY order is blocked, including force-flattens. The kill switch
is a human override and outranks automated risk exits. Blocked attempts are
logged to the ``orders`` and ``events`` tables.
"""

from __future__ import annotations

import os
from pathlib import Path

TRUTHY = {"1", "true", "yes", "on", "kill", "halt"}


class KillSwitch:
    def __init__(self, file_path: str | Path, env_var: str = "KILL_SWITCH") -> None:
        self.file_path = Path(file_path)
        self.env_var = env_var

    def status(self) -> tuple[bool, str]:
        env_val = os.environ.get(self.env_var, "").strip().lower()
        if env_val in TRUTHY:
            return True, f"env {self.env_var}={env_val}"
        try:
            if self.file_path.exists():
                note = self.file_path.read_text(encoding="utf-8", errors="replace").strip()[:200]
                return True, f"kill file {self.file_path}" + (f": {note}" if note else "")
        except OSError as exc:  # unreadable/permission error => fail closed
            return True, f"kill file check failed: {exc!r}"
        return False, ""

    @property
    def engaged(self) -> bool:
        return self.status()[0]

    def engage(self, reason: str = "manual") -> None:
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        self.file_path.write_text(reason, encoding="utf-8")

    def disengage(self) -> None:
        self.file_path.unlink(missing_ok=True)
