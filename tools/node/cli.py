#!/usr/bin/env python3
"""
CLI for Edge Node federated bus commands (`edge node init|sync|update|repo-init`).
@intent Provide deterministic stdlib CLI subcommands for node manifest, delta sync, updater, and repo-init
@concepts federated-bus, node-cli, release-updater, repo-init
@invariants [INV-BRIGADE-CROSS-OS-ENV], [INV-BRIGADE-ATOMIC-STATE]
"""

import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys
from typing import List, Optional

from tools.common.console import setup_utf8_console
from tools.common.env import get_edge_home
from tools.tracker.models import TrackerAuthError, TrackerError

from .bus import BusOfflineError
from .config import (
    NodeOwnerConflictError,
    VALID_CHANNELS,
    VALID_PRIVACY_TIERS,
    init_node_config,
    load_node_config,
)
from .delta_sync import sync_deltas
from .repo_init import EXIT_AUTH_REQUIRED, init_repo
from .updater import STATUS_ROLLED_BACK, apply_release


def _add_init_sync_parsers(subparsers: argparse._SubParsersAction) -> None:
    """Register `init` and `sync` subparsers."""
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


def _add_update_repo_parsers(subparsers: argparse._SubParsersAction) -> None:
    """Register `update` and `repo-init` subparsers."""
    p_upd = subparsers.add_parser("update", help="Apply verified holding-bus release")
    p_upd.add_argument("--install-root", default=None)
    p_upd.add_argument("--bus-root", default=None)
    p_upd.add_argument("--channel", default=None, choices=VALID_CHANNELS)
    p_upd.add_argument("--json", action="store_true")

    p_repo = subparsers.add_parser("repo-init", help="Create or adopt private GitHub repo and register on bus")
    p_repo.add_argument("repo_name", help="Repository name")
    p_repo.add_argument("--repo-path", default=".")
    p_repo.add_argument("--org", default=None)
    p_repo.add_argument("--force-codeowners", action="store_true")
    p_repo.add_argument("--bus-root", default=None)
    p_repo.add_argument("--json", action="store_true")


def _build_parser() -> argparse.ArgumentParser:
    """Construct argument parser for `edge node {init,sync,update,repo-init}`."""
    parser = argparse.ArgumentParser(prog="edge node", description="Edge Node federated bus CLI")
    subparsers = parser.add_subparsers(dest="subcommand")
    _add_init_sync_parsers(subparsers)
    _add_update_repo_parsers(subparsers)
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

    print(json.dumps(cfg.to_dict(), indent=2) if args.json else f"Initialized node {cfg.node_id}")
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

    msg = f"Synced {result.records_synced} records in {result.chunks_written} chunks"
    print(json.dumps(result.to_dict(), indent=2) if args.json else msg)
    return 0


def _cmd_update(args: argparse.Namespace) -> int:
    """Handle `edge node update`."""
    try:
        cfg = load_node_config()
        if args.bus_root:
            cfg = replace(cfg, bus_root=args.bus_root)
        install_root = Path(args.install_root) if args.install_root else (get_edge_home() / "install")
        res = apply_release(cfg, install_root=install_root, channel=args.channel)
    except (BusOfflineError, FileNotFoundError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(res.to_dict(), indent=2) if args.json else f"Update {res.status}: {res.version}")
    return 1 if res.status == STATUS_ROLLED_BACK else 0


def _cmd_repo_init(args: argparse.Namespace) -> int:
    """Handle `edge node repo-init`."""
    try:
        cfg = load_node_config()
        if args.bus_root:
            cfg = replace(cfg, bus_root=args.bus_root)
        res = init_repo(
            cfg,
            args.repo_path,
            args.repo_name,
            github_org=args.org,
            force_codeowners=args.force_codeowners,
        )
    except TrackerAuthError as exc:
        print(f"Auth Error: {exc}", file=sys.stderr)
        return EXIT_AUTH_REQUIRED
    except (TrackerError, BusOfflineError, FileNotFoundError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(res.to_dict(), indent=2) if args.json else f"Repo ready: {res.canonical_repo_url}")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    """Execute `edge node <subcommand>` and return a deterministic exit code."""
    setup_utf8_console()
    parser = _build_parser()
    args = parser.parse_args(argv)
    handlers = {
        "init": _cmd_init,
        "sync": _cmd_sync,
        "update": _cmd_update,
        "repo-init": _cmd_repo_init,
    }
    handler = handlers.get(args.subcommand)
    if handler is not None:
        return handler(args)
    parser.print_help(sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
