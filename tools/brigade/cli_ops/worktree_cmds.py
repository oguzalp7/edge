"""Isolated worktree management and transcript context-heat check commands."""

import argparse
from pathlib import Path
from typing import Any, Dict

from tools.brigade.cli_ops._facade import resolve_symbol
from tools.brigade.worktree_git import is_native_worktree_path
from tools.common import normalize_target_path
from tools.common.cache_telemetry import (
    SessionCacheTelemetry,
    aggregate_cache_telemetry,
    analyze_transcript_cache_telemetry,
)


def _worktree_lease(fsm: Any, args: argparse.Namespace) -> int:
    branch = getattr(args, "branch", None) or (fsm.state.active_ticket.branch_name if fsm.state.active_ticket else None)
    if not branch:
        print("❌ --branch is required to lease a worktree when no active ticket is present.")
        return 1
    acquire_fn = resolve_symbol("acquire_worktree", "tools.brigade.worktree")
    ok, wt_path, err = acquire_fn(fsm.target_repo, branch_name=branch, lease_holder=getattr(args, "holder", "edge-brigade"))
    if not ok:
        print(f"❌ Failed to acquire isolated worktree: {err}")
        return 1
    fsm.state.active_worktree = wt_path
    if fsm.state.active_ticket:
        fsm.state.active_ticket.worktree_path = wt_path
    fsm.save()
    print("\n=======================================================\n🌳  ISOLATED WORKTREE LEASED\n=======================================================")
    print(f"Repository:      {fsm.target_repo}\nBranch:          {branch}\nWorktree Path:   {wt_path}\n=======================================================")
    print(f"\n👉 ZERO-TOUCH INVARIANT: Execute all file edits & tests inside:\n   cd {wt_path}\n")
    return 0


def _clear_active_worktree(fsm: Any, path_to_return: str) -> None:
    if fsm.state.active_worktree == path_to_return:
        fsm.state.active_worktree = None
    if fsm.state.active_ticket and fsm.state.active_ticket.worktree_path == path_to_return:
        fsm.state.active_ticket.worktree_path = None
    fsm.save()


def _worktree_return(fsm: Any, args: argparse.Namespace) -> int:
    path_to_return = getattr(args, "path", None) or fsm.state.active_worktree or (fsm.state.active_ticket.worktree_path if fsm.state.active_ticket else None)
    if not path_to_return:
        print("❌ No active worktree recorded to return. Specify --path.")
        return 1
    return_fn = resolve_symbol("return_worktree", "tools.brigade.worktree")
    ret_kwargs: Dict[str, Any] = {"force": getattr(args, "force", False)}
    if is_native_worktree_path(path_to_return):
        ret_kwargs["base_branch"] = fsm.state.base_branch or "development"
    ok, msg = return_fn(fsm.target_repo, path_to_return, **ret_kwargs)
    if not ok:
        print(f"❌ Failed to return worktree: {msg}")
        return 1
    _clear_active_worktree(fsm, path_to_return)
    print(f"✅ Worktree at '{path_to_return}' returned cleanly: {msg}")
    return 0


def _worktree_prune(fsm: Any, _args: argparse.Namespace) -> int:
    prune_fn = resolve_symbol("prune_worktrees", "tools.brigade.worktree")
    ok, msg = prune_fn(fsm.target_repo)
    if not ok:
        print(f"❌ Failed to prune worktrees: {msg}")
        return 1
    print(f"✅ {msg}")
    return 0


def cmd_worktree(args: argparse.Namespace) -> int:
    """Inspect, lease, return, or prune isolated worktrees."""
    repo_path = normalize_target_path(args.repo)
    fsm = resolve_symbol("BrigadeFSM", "tools.brigade.fsm")(repo_path)
    action = getattr(args, "action", "status")
    if action == "lease":
        return _worktree_lease(fsm, args)
    if action == "return":
        return _worktree_return(fsm, args)
    if action == "prune":
        return _worktree_prune(fsm, args)
    print("\n=======================================================\n🌳  ISOLATED WORKTREE STATUS\n=======================================================")
    print(f"Repository:      {fsm.target_repo}\nActive Worktree: {fsm.state.active_worktree or 'None (idle/no active lease)'}")
    ok, out, err = resolve_symbol("get_pool_status", "tools.brigade.worktree")(fsm.target_repo)
    print(f"\n--- Worktree Pool Status ---\n{out}" if ok else f"\n⚠️ Could not query worktree status: {err}")
    print("=======================================================\n")
    return 0


def _measure_heat_cache_telemetry(norm_path: Path, role: str) -> SessionCacheTelemetry:
    if norm_path.is_file():
        return analyze_transcript_cache_telemetry(norm_path, role=role)
    if norm_path.is_dir():
        items = [analyze_transcript_cache_telemetry(p, session_id=p.stem, role=role) for p in sorted(norm_path.glob("*.jsonl"))]
        agg = aggregate_cache_telemetry(items)
        return SessionCacheTelemetry(
            role=role,
            turns=agg.total_turns,
            total_input_tokens=agg.total_input_tokens,
            total_cache_read_tokens=agg.total_cache_read_tokens,
            cache_hit_rate=agg.cache_hit_rate,
            cold_drop_count=agg.cold_drop_count,
            cold_drop_tokens=agg.cold_drop_tokens,
        )
    return SessionCacheTelemetry(role=role)


def cmd_check_heat(args: argparse.Namespace) -> int:
    """Measure context window token heat and cache telemetry for a transcript path."""
    transcript_path = Path(args.transcript)
    role = str(getattr(args, "role", "") or "").strip()
    fsm = resolve_symbol("BrigadeFSM", "tools.brigade.fsm")(normalize_target_path(getattr(args, "repo", ".")))
    zone, tokens, recommendation = fsm.check_heat(transcript_path, role=role)
    telemetry = _measure_heat_cache_telemetry(normalize_target_path(transcript_path), role)
    zone_icons = {"GREEN": "🟢 GREEN ZONE (Optimal)", "YELLOW": "🟡 YELLOW ZONE (Drain & Freeze)", "RED": "🔴 RED ZONE (Emergency Checkpoint)"}
    z_str = zone.value if hasattr(zone, "value") else str(zone)
    print("\n=======================================================\n🌡️  CONTEXT HEAT MONITOR\n=======================================================")
    print(f"Transcript Path:  {transcript_path}\nEstimated Tokens: {tokens:,}\nHeat Status:      {zone_icons.get(z_str, z_str)}")
    if telemetry.turns > 0:
        print(f"Cache Hit Rate:   {telemetry.cache_hit_rate * 100.0:.1f}% | Cold Drops: {telemetry.cold_drop_count} ({telemetry.cold_drop_tokens:,} tok)")
    print(f"\nPolicy Recommendation:\n   {recommendation}\n=======================================================\n")
    return 0
