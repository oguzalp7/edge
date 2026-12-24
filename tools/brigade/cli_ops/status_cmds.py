"""Brigade FSM status dashboard and state-graph rendering commands."""

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from tools.brigade.cli_ops._facade import open_brigade_fsm, resolve_symbol
from tools.brigade.guard.heat_policy import classify_heat_zone
from tools.brigade.guard.role_detection import normalize_role
from tools.brigade.locks import read_active_locks
from tools.brigade.models import CycleState, StationRole
from tools.brigade.slice_store import list_active_slices
from tools.common import normalize_target_path, toon_encode
from tools.common.cache_telemetry import SessionCacheTelemetry, analyze_transcript_cache_telemetry
from tools.common.env import get_active_stations_path, get_brain_dir, resolve_host_path
from tools.common.fs import resolve_target_repo_root

_STATE_ICONS = {
    CycleState.IDLE: "⚪ IDLE", CycleState.TRIAGE: "🔍 TRIAGE", CycleState.RED_TEST: "🔴 RED_TEST",
    CycleState.SURGERY: "🔪 SURGERY", CycleState.VERIFY: "🧪 VERIFY", CycleState.REVIEW: "🧐 REVIEW",
    CycleState.POLISH: "✨ POLISH", CycleState.GATE: "🚪 GATE", CycleState.QA: "🍷 QA",
    CycleState.STAGING: "🚢 STAGING", CycleState.COMPLETED: "🏆 COMPLETED",
    CycleState.BLOCKED: "🛑 BLOCKED", CycleState.PAUSED: "⏸️ PAUSED",
}
_HEAT_ICONS = {"GREEN": "🟢", "YELLOW": "🟡", "RED": "🔴"}


def _is_safe_cid_segment(cid: str) -> bool:
    clean = cid.strip()
    if not clean or clean in (".", ".."):
        return False
    return not any(bad in clean for bad in (":", "/", "\\", "..", "\x00"))


def _read_active_stations_readonly() -> Dict[str, Dict[str, Any]]:
    """Read edge_active_stations.json strictly read-only; never create it if absent."""
    stations_path = get_active_stations_path()
    if not stations_path.is_file():
        return {}
    try:
        parsed = json.loads(stations_path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(parsed, dict):
        return {}
    raw_stations = parsed.get("stations") if isinstance(parsed.get("stations"), dict) else parsed
    return {k: v for k, v in raw_stations.items() if isinstance(v, dict)}


def _record_matches_swarm_or_role(info: Dict[str, Any], handle: str, canonical: str) -> bool:
    swarm_name = str(info.get("swarmName") or "").strip().lower()
    if handle and swarm_name == handle:
        return True
    raw_role = str(info.get("canonicalRole") or info.get("role") or "")
    rec_role = normalize_role(raw_role) or raw_role.strip().upper()
    return bool(canonical and rec_role == canonical)


def _collect_promoted_candidates(
    active_stations: Dict[str, Dict[str, Any]],
    handle: str,
    canonical: str,
) -> List[Tuple[int, str, str, Dict[str, Any]]]:
    candidates: List[Tuple[int, str, str, Dict[str, Any]]] = []
    for cid, info in active_stations.items():
        if cid.startswith("swarm:") or not _record_matches_swarm_or_role(info, handle, canonical):
            continue
        inactive = 1 if info.get("status", "IDLE") in ("TERMINATED", "ROTATED", "STALE") else 0
        ts = str(info.get("lastActiveAt") or info.get("registeredAt") or "")
        candidates.append((inactive, ts, cid, info))
    return candidates


def _match_promoted_station(
    active_stations: Dict[str, Dict[str, Any]],
    handle: str,
    role_norm: str,
) -> Optional[Tuple[str, Dict[str, Any]]]:
    canonical = normalize_role(handle or role_norm) or (role_norm or handle).upper()
    candidates = _collect_promoted_candidates(active_stations, handle, canonical)
    if not candidates:
        return None
    active_only = [c for c in candidates if c[0] == 0]
    pool = active_only if active_only else candidates
    chosen = max(pool, key=lambda item: item[1])
    return chosen[2], chosen[3]


def _resolve_station_transcript_path(
    raw_cid: str,
    role_norm: str,
    active_stations: Dict[str, Dict[str, Any]],
    brain_dir: Path,
) -> Tuple[str, Optional[Path]]:
    cid = raw_cid.strip()
    rec = active_stations.get(cid)
    eff_cid = cid
    if rec is None and cid.startswith("swarm:"):
        handle = cid.split(":", 1)[1].strip().lower()
        promoted = _match_promoted_station(active_stations, handle, role_norm)
        if promoted is not None:
            eff_cid, rec = promoted
    if isinstance(rec, dict) and rec.get("transcriptPath"):
        tp = resolve_host_path(str(rec["transcriptPath"]))
        if tp and tp.is_file():
            return eff_cid, tp
    if not _is_safe_cid_segment(eff_cid):
        return eff_cid, None
    fallback = brain_dir / eff_cid / ".system_generated" / "logs" / "transcript.jsonl"
    return (eff_cid, fallback) if fallback.is_file() else (eff_cid, None)


def _collect_station_telemetry(state: Any) -> Dict[str, Tuple[SessionCacheTelemetry, str]]:
    active_stations = _read_active_stations_readonly()
    brain_dir = get_brain_dir()
    collected: Dict[str, Tuple[SessionCacheTelemetry, str]] = {}
    for key, station in state.stations.items():
        role_norm = str(getattr(station, "role", "") or key).strip().lower()
        raw_cid = str(getattr(station, "conversation_id", "") or "").strip()
        eff_cid, tp = _resolve_station_transcript_path(raw_cid, role_norm, active_stations, brain_dir)
        if tp is None:
            continue
        telem = analyze_transcript_cache_telemetry(tp, session_id=eff_cid, role=role_norm)
        if telem.turns <= 0:
            continue
        zone = classify_heat_zone(telem.latest_tokens, role=role_norm)
        collected[key] = (telem, zone)
    return collected


def _format_station_telemetry_suffix(telem: SessionCacheTelemetry, heat_zone: str) -> str:
    icon = _HEAT_ICONS.get(heat_zone, "⚪")
    pct = telem.cache_hit_rate * 100.0
    cold_part = ""
    if telem.cold_drop_count > 0:
        label = "cold drop" if telem.cold_drop_count == 1 else "cold drops"
        cold_part = f" ({telem.cold_drop_count} {label}, {telem.cold_drop_tokens:,} tok)"
    return f" | {icon} {telem.latest_tokens:,} tok | cache {pct:.1f}%{cold_part}"


def _build_station_telemetry_payload(
    telemetry_map: Dict[str, Tuple[SessionCacheTelemetry, str]],
) -> Dict[str, Dict[str, Any]]:
    return {
        key: {**telem.to_dict(), "heat_zone": zone}
        for key, (telem, zone) in telemetry_map.items()
    }


def _print_status_ticket(state: Any) -> None:
    ticket = state.active_ticket
    print("\n📋 ACTIVE TICKET:")
    if not ticket:
        print("   No active ticket. (Run 'triage' to pick from radar)")
        return
    print(f"   ID:          {ticket.ticket_id}\n   Domain:      {ticket.domain}")
    print(f"   Target File: {ticket.target_file}:{ticket.line_number}\n   Rule:        {ticket.rule_id} ({ticket.severity})")
    print(f"   Allowance:   +{ticket.scaffolding_allowance} lines")
    if ticket.escalation_reason:
        print(f"   ⚠️ ESCALATION: {ticket.escalation_reason} ({ticket.escalation_at})")
    if ticket.captain_decision:
        print(f"   👑 CAPTAIN DECISION: {ticket.captain_decision}")


def _print_status_sections(state: Any, telemetry_map: Dict[str, Tuple[SessionCacheTelemetry, str]]) -> None:
    print(f"\n🔍 REVIEW FINDINGS ({len(state.review_findings)}):")
    for f in state.review_findings:
        print(f"   {'🔴' if f.severity == 'CRITICAL' else '🟡'} [{f.axis.upper()}] {f.file_path}:{f.line_number or 'N/A'} - {f.rule}: {f.description}")
    if not state.review_findings:
        print("   None recorded.")
    print(f"\n🏛️ STATIONS REGISTERED ({len(state.stations)}):")
    for r, s in state.stations.items():
        base_line = f"   - {r.upper()}: {s.name} (ID: {s.conversation_id[:8]}...) [{s.status}]"
        suffix = _format_station_telemetry_suffix(*telemetry_map[r]) if r in telemetry_map else ""
        print(f"{base_line}{suffix}")


def _print_status_human(state: Any, telemetry_map: Dict[str, Tuple[SessionCacheTelemetry, str]]) -> None:
    ticket = state.active_ticket
    print("\n=======================================================\n🎖️  EDGE BRIGADE — STATE MACHINE DASHBOARD\n=======================================================")
    print(f"Repository:      {state.repo_path}\nBase Branch:     {state.base_branch}")
    print(f"Active State:    {_STATE_ICONS.get(state.current_state, str(state.current_state))}")
    print(f"Active Branch:   {state.active_branch or 'None'}")
    print(f"Active Worktree: {state.active_worktree or (ticket.worktree_path if ticket else 'None (primary checkout)')}")
    _print_status_ticket(state)
    _print_status_sections(state, telemetry_map)
    print("\n📜 RECENT TRANSITIONS:")
    for log in (state.history[-5:] if state.history else []):
        print(f"   - [{log.from_state} ➔ {log.to_state}]: {log.message}")
    if not state.history:
        print("   No transitions recorded yet.")
    print("=======================================================\n")


def _format_slice_row(repo_arg: str, rec: Dict[str, Any]) -> str:
    sid = str(rec.get("slice_id") or "")
    st = str(rec.get("current_state") or "IDLE")
    ticket = rec.get("active_ticket") if isinstance(rec.get("active_ticket"), dict) else {}
    tid = str(ticket.get("ticket_id") or "None")
    age = rec.get("age_hours")
    age_str = f"{age:.1f}h" if isinstance(age, (int, float)) else "n/a"
    stale_tag = " [STALE]" if rec.get("stale") else ""
    line = f"   - {sid} [{st}] {tid} (idle {age_str}){stale_tag}"
    if rec.get("stale"):
        line += f"\n     Hint: brigade abort {repo_arg} --slice {sid}"
    return line


def _print_active_locks_section(active_locks: Dict[str, Dict[str, Any]]) -> None:
    if not active_locks:
        return
    print(f"\n🔒 ACTIVE LOCKS ({len(active_locks)}):")
    for lock_name, meta in active_locks.items():
        holder = meta.get("slice_id") or meta.get("path") or "held"
        print(f"   - {lock_name}: {holder}")


def _print_multi_slice_human(
    repo_arg: str,
    state: Any,
    slices: List[Dict[str, Any]],
    telemetry_map: Dict[str, Tuple[SessionCacheTelemetry, str]],
    active_locks: Optional[Dict[str, Dict[str, Any]]] = None,
) -> None:
    print("\n=======================================================\n🎖️  EDGE BRIGADE — MULTI-SLICE DASHBOARD\n=======================================================")
    print(f"Repository:      {state.repo_path}\nBase Branch:     {state.base_branch}")
    print(f"\n📂 ACTIVE SLICES ({len(slices)}):")
    for rec in slices:
        print(_format_slice_row(repo_arg, rec))
    _print_active_locks_section(active_locks or {})
    _print_status_sections(state, telemetry_map)
    print("=======================================================\n")


def _emit_status_payload(
    fmt: str,
    state: Any,
    telemetry_map: Dict[str, Tuple[SessionCacheTelemetry, str]],
    active_slices: Optional[List[Dict[str, Any]]] = None,
    active_locks: Optional[Dict[str, Dict[str, Any]]] = None,
) -> int:
    data: Dict[str, Any] = {"brigade_status": state.to_dict()}
    if active_slices is not None:
        data["active_slices"] = active_slices
    if active_locks:
        data["active_locks"] = active_locks
    if telemetry_map:
        data["station_telemetry"] = _build_station_telemetry_payload(telemetry_map)
    print(json.dumps(data, indent=2) if fmt == "json" else toon_encode(data))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    """Print current brigade FSM state card or multi-slice dashboard."""
    fmt = getattr(args, "format", "human")
    repo_root = resolve_target_repo_root(normalize_target_path(args.repo))
    active_locks = read_active_locks(repo_root)
    if getattr(args, "slice", None) is not None:
        fsm, err_rc = open_brigade_fsm(args)
        if err_rc is not None:
            return err_rc
        telemetry_map = _collect_station_telemetry(fsm.state)
        if fmt in ("toon", "json"):
            return _emit_status_payload(fmt, fsm.state, telemetry_map, active_locks=active_locks)
        _print_status_human(fsm.state, telemetry_map)
        _print_active_locks_section(active_locks)
        return 0
    active_slices = list_active_slices(repo_root)
    if len(active_slices) >= 2:
        fsm, err_rc = open_brigade_fsm(args, auto_resolve=False)
        if err_rc is not None:
            return err_rc
        telemetry_map = _collect_station_telemetry(fsm.state)
        if fmt in ("toon", "json"):
            return _emit_status_payload(fmt, fsm.state, telemetry_map, active_slices=active_slices, active_locks=active_locks)
        _print_multi_slice_human(args.repo, fsm.state, active_slices, telemetry_map, active_locks=active_locks)
        return 0
    fsm, err_rc = open_brigade_fsm(args)
    if err_rc is not None:
        return err_rc
    telemetry_map = _collect_station_telemetry(fsm.state)
    if fmt in ("toon", "json"):
        return _emit_status_payload(fmt, fsm.state, telemetry_map, active_slices=active_slices, active_locks=active_locks)
    _print_status_human(fsm.state, telemetry_map)
    _print_active_locks_section(active_locks)
    return 0


def _read_core_ledger_counts(repo_path: Path) -> Tuple[int, int, int]:
    ledger_path = repo_path / ".edge" / "ledger" / "core.json"
    if not ledger_path.exists():
        return 0, 0, 0
    try:
        items = json.loads(ledger_path.read_text(encoding="utf-8")).get("items", [])
        return (
            sum(1 for i in items if i.get("status") == "OPEN"),
            sum(1 for i in items if i.get("status") == "RESOLVED"),
            sum(1 for i in items if i.get("status") == "STAGNATED"),
        )
    except Exception:
        return 0, 0, 0


def _print_graph_mermaid(curr: str) -> None:
    print("\n📊 MERMAID GRAPH:\n```mermaid\nstateDiagram-v2\n    direction LR")
    for edge in (
        "IDLE --> TRIAGE: triage / start-slice", "TRIAGE --> SURGERY: assign to Coder/Surgeon",
        "SURGERY --> VERIFY: test seam & tsc", "VERIFY --> GATE: hermetic verify == 0",
        "GATE --> QA: gate.py == 0 (if QA required)", "GATE --> REVIEW: gate.py == 0 (no QA)",
        "QA --> REVIEW: ProofVerifier PASS", "REVIEW --> STAGING: 3-axis PASS + seal-review",
        "REVIEW --> POLISH: CRITICAL or FAIL", "POLISH --> GATE: hermetic re-verify",
        "STAGING --> COMPLETED: ff-merge & archive spec",
    ):
        print(f"    {edge}")
    print(f"    classDef active fill:#22c55e,stroke:#15803d,stroke-width:3px,color:#fff\n    class {curr} active\n```")


def _print_graph_ticket(ticket: Any) -> None:
    if not ticket:
        print("\n🎫 ACTIVE TICKET: None (System is IDLE)")
        return
    h_b = f"{ticket.health_before}%" if ticket.health_before is not None else "N/A"
    h_a = f"{ticket.health_after}%" if ticket.health_after is not None else "(in progress)"
    print(f"\n🎫 ACTIVE TICKET: {ticket.ticket_id} [{ticket.domain}]\n   Target:        {ticket.target_file}:{ticket.line_number}")
    print(f"   Branch:        {ticket.branch_name}\n   Rule:          {ticket.rule_id} ({ticket.severity})")
    print(f"   Health Trend:  {h_b} ➔ {h_a} (SLOC: {ticket.sloc_before or 'N/A'} ➔ {ticket.sloc_after or '(in progress)'})")
    print(f"   Attempts:      {ticket.attempt_count} / {ticket.max_attempts}")


def _print_graph_roster(stations: Dict[str, Any]) -> None:
    print("\n🧑‍🍳 STATION ROSTER:")
    for role in (StationRole.SPEC_WRITER, StationRole.RESEARCHER, StationRole.SEAM_ARCHITECT, StationRole.CODER, StationRole.SURGEON, StationRole.EXAMINER, StationRole.QA_ENGINEER, StationRole.SPEC_CRITIC):
        s = stations.get(role.value)
        dot = "🟢" if s and s.status == "IDLE" else ("🟡" if s else "⚪")
        cid_s = f"({s.conversation_id[:12]}...)" if s and s.conversation_id else ""
        print(f"   {dot} {role.value.upper():<20} {s.name if s else 'Not registered'} {cid_s}")


def cmd_graph(args: argparse.Namespace) -> int:
    """Render ASCII and optional Mermaid brigade dispatcher state graph."""
    repo_path = normalize_target_path(args.repo)
    fsm, err_rc = open_brigade_fsm(args)
    if err_rc is not None:
        return err_rc
    state = fsm.state
    curr = state.current_state.value if isinstance(state.current_state, CycleState) else str(state.current_state)
    open_c, res_c, stag_c = _read_core_ledger_counts(repo_path)
    print("\n" + "=" * 65 + "\n🏛️  EDGE BRIGADE — LIVE DISPATCHER & STATE GRAPH\n" + "=" * 65)
    print(f"📍 CURRENT STATE: [{curr}]\n🌿 BASE BRANCH:   {state.base_branch}")
    print(f"📊 LEDGER DEBT:   {open_c} Open | {res_c} Resolved | {stag_c} Stagnated")
    _print_graph_ticket(state.active_ticket)
    _print_graph_roster(state.stations)
    flow = "".join(f" ▶ [{s}]* ➔" if s == curr else f" [{s}] ➔" for s in ("IDLE", "TRIAGE", "SURGERY", "VERIFY", "GATE", "QA", "REVIEW", "STAGING", "COMPLETED"))
    print(f"\n🔄 PIPELINE FLOW (ASCII):\n  {flow.rstrip(' ➔')}")
    if getattr(args, "format", "all") in ("mermaid", "all"):
        _print_graph_mermaid(curr)
    print("=" * 65 + "\n")
    return 0
