#!/usr/bin/env python3
"""
Top-level Edge CLI dispatcher (`edge {node,doctor}`).
@intent Route `edge node ...` and `edge doctor ...` subcommands with deterministic exit codes
@concepts federated-bus, cli-router
@invariants [INV-BRIGADE-CROSS-OS-ENV]
"""

import sys
from typing import List, Optional

from tools.common.console import setup_utf8_console
from tools.doctor import cli as doctor_cli
from tools.node import cli as node_cli


def main(argv: Optional[List[str]] = None) -> int:
    """Dispatch top-level `edge` CLI subcommands (`node`, `doctor`)."""
    setup_utf8_console()
    args = sys.argv[1:] if argv is None else list(argv)
    if not args:
        print("Usage: edge <node|doctor> [args...]", file=sys.stderr)
        return 2

    cmd, rest = args[0], args[1:]
    if cmd in ("-h", "--help"):
        print("Usage: edge <node|doctor> [args...]")
        return 0
    if cmd == "node":
        return node_cli.main(rest)
    if cmd == "doctor":
        return doctor_cli.main(rest)

    print(f"Unknown subcommand: {cmd}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
