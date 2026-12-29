"""CLI for the Desk Bot.

    python -m src.desk "pause AAPL"
    python -m src.desk "flatten all"            # prints a command id to confirm
    python -m src.desk --confirm-id 12
    python -m src.desk status --json
"""

from __future__ import annotations

import argparse
import json
import sys

from src.desk import confirm_command, handle_command


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Niyom Desk Bot")
    ap.add_argument("text", nargs="*", help="command, e.g. 'pause AAPL'")
    ap.add_argument("--user", default="cli")
    ap.add_argument("--confirm-id", type=int, help="confirm a pending command by id")
    ap.add_argument("--json", action="store_true", help="print the full JSON result")
    ap.add_argument("--env-file", default=".env")
    args = ap.parse_args(argv)
    if args.confirm_id is not None:
        res = confirm_command(args.confirm_id, user=args.user, env_file=args.env_file)
    elif args.text:
        res = handle_command(" ".join(args.text), user=args.user, env_file=args.env_file)
    else:
        ap.print_help()
        return 2
    if args.json:
        print(json.dumps(res, indent=2, default=str))
    else:
        print(f"[#{res['command_id']} {res['status']}] {res['message']}")
        if res["status"] == "needs_confirmation":
            print(f"confirm with: python -m src.desk --confirm-id {res['command_id']}")
    return 0 if res["status"] in ("done", "queued", "needs_confirmation") else 1


if __name__ == "__main__":
    sys.exit(main())
