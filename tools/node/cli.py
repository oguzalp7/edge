#!/usr/bin/env python3
"""
CLI for Edge Node federated bus commands (`edge node init`, `edge node sync`).
@intent Provide deterministic stdlib CLI subcommands for node manifest setup and delta sync
@concepts federated-bus, node-cli
@invariants [INV-BRIGADE-CROSS-OS-ENV], [INV-BRIGADE-ATOMIC-STATE]
"""

import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys
from typing import List, Optional

from .bus import BusOfflineError
from .config import (
    NodeOwnerConflictError,
    VALID_CHANNELS,
    VALID_PRIVACY_TIERS,
    init_node_config,
    load_node_config,
)
from .delta_sync import sync_deltas


def _build_parser() -> argparse.ArgumentParser:
    """Construct argument parser for `edge node {init,sync}`."""
    parser = argparse.ArgumentParser(prog="edge node", description="Edge Node federated bus CLI")
    subparsers = parser.add_subparsers(dest="subcommand")

    p_init = subparsers.add_parser("init", help="Initialize ~/.edge/node.json and brain lock")
    p_init.add_argument("--hostname", required=True)
    p_init.add_argument("--email-local", required=True)
    p_init.add_argument("--bus-root", required=True)
    p_init.add_argument("--os-mode", default=None)
    p_init.add_argument("--captain-email", default="")
    p_init.add_argument("--maintainer-github", default="")
    p_init.add_argument("--github-org", default="")
    p_init.add_argument("--privacy-tier", default="raw-compact", choices=VALID_PRIVACY_TIERS)
    p_init.add_argument("--channel", default="stable", choices=VALID_CHANNELS)
    p_init.add_argument("--brain-dir", default=None)
    p_init.add_argument("--json", action="store_true")

    p_sync = subparsers.add_parser("sync", help="Sync newline-aligned JSONL deltas to holding bus")
    p_sync.add_argument("--source", action="append", default=[], help="JSONL source path (repeatable)")
    p_sync.add_argument("--bus-root", default=None)
    p_sync.add_argument("--privacy-tier", default=None, choices=VALID_PRIVACY_TIERS)
    p_sync.add_argument("--json", action="store_true")
    return parser


def _cmd_init(args: argparse.Namespace) -> int:
    """Handle `edge node init`."""
    try:
        cfg = init_node_config(
            hostname=args.hostname,
            email_local=args.email_local,
            bus_root=args.bus_root,
            os_mode=args.os_mode,
            captain_email=args.captain_email,
            maintainer_github=args.maintainer_github,
            github_org=args.github_org,
            privacy_tier=args.privacy_tier,
            channel=args.channel,
            brain_dir=Path(args.brain_dir) if args.brain_dir else None,
        )
    except (ValueError, NodeOwnerConflictError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(cfg.to_dict(), indent=2))
    else:
        print(f"Initialized node {cfg.node_id}")
    return 0


def _cmd_sync(args: argparse.Namespace) -> int:
    """Handle `edge node sync`."""
    try:
        cfg = load_node_config()
        if args.bus_root:
            cfg = replace(cfg, bus_root=args.bus_root)
        if args.privacy_tier:
            cfg = replace(cfg, privacy_tier=args.privacy_tier)
        result = sync_deltas(cfg, [Path(src) for src in args.source])
    except (BusOfflineError, FileNotFoundError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        print(f"Synced {result.records_synced} records in {result.chunks_written} chunks")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    """Execute `edge node <subcommand>` (`init`, `sync`) and return a deterministic exit code."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.subcommand == "init":
        return _cmd_init(args)
    if args.subcommand == "sync":
        return _cmd_sync(args)
    parser.print_help(sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
