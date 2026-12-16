#!/usr/bin/env python3
"""
Top-level Edge CLI dispatcher (`edge {node,doctor}`).
@intent Route `edge node ...` and `edge doctor ...` subcommands with deterministic exit codes
@concepts federated-bus, cli-router
@invariants [INV-BRIGADE-CROSS-OS-ENV]
"""

from typing import List, Optional


def main(argv: Optional[List[str]] = None) -> int:
    """Dispatch top-level `edge` CLI subcommands (`node`, `doctor`)."""
    raise NotImplementedError("tools.cli.main is not implemented yet")


if __name__ == "__main__":
    raise SystemExit(main())
