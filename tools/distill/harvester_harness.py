"""
Harness vs project signal routing and flight-recorder entry parsing.
"""

from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Tuple

from tools.distill.lexical_gate import LexicalStackGate
from tools.distill.models import StationEscapeSignal, ToolFrictionSignal
from tools.distill.state import FactoryInbox
from tools.distill.state_io import (
    EDGE_HARNESS_ANCHORS,
    _is_benign_manage_task_status,
    _strip_benign_wsl_relay_lines,
    _strip_control_and_ansi,
    has_edge_harness_anchor,
)

HARNESS_KEYWORDS = EDGE_HARNESS_ANCHORS
_GENUINE_WSL_RELAY_ERROR_RE = re.compile(r"WSL\s*\(\s*\d+\s*-\s*Relay\s*\)\s*ERROR:", re.IGNORECASE)


def _is_friction_harness_signal(sig: ToolFrictionSignal) -> bool:
    err_type = str(getattr(sig, "error_type", "")).lower()
    if err_type in ("task_killed", "background_hang"):
        return True
    cleaned_cmd = _strip_benign_wsl_relay_lines(_strip_control_and_ansi(sig.command_or_args))
    cleaned_err = _strip_benign_wsl_relay_lines(_strip_control_and_ansi(sig.error_output))
    if (sig.tool_name or "").lower() == "manage_task" and _is_benign_manage_task_status(cleaned_err):
        return False
    comb = f"{cleaned_cmd} {cleaned_err} {sig.tool_name} {err_type}"
    if has_edge_harness_anchor(comb):
        return True
    scope_class, _ = LexicalStackGate.classify(comb)
    if scope_class == "REPO_LOCAL":
        return False
    return bool(_GENUINE_WSL_RELAY_ERROR_RE.search(comb))


def _is_harness_signal(sig: Any) -> bool:
    if isinstance(sig, StationEscapeSignal):
        return True
    if isinstance(sig, ToolFrictionSignal):
        return _is_friction_harness_signal(sig)
    return False


def _split_single_signal_list(signals: List[Any]) -> Tuple[List[Any], List[Any]]:
    return [s for s in signals if not _is_harness_signal(s)], [s for s in signals if _is_harness_signal(s)]


def _friction_to_inbox_dict(f: ToolFrictionSignal, target_path: Optional[Path]) -> Dict[str, Any]:
    return {
        "kind": "HARNESS_FRICTION",
        "source_project": str(target_path) if target_path else "",
        "role_or_tool": f.tool_name or "run_command",
        "summary": f.error_output.strip() or f.command_or_args,
    }


def _escape_to_inbox_dict(esc: StationEscapeSignal, target_path: Optional[Path]) -> Dict[str, Any]:
    return {
        "kind": "STATION_ESCAPE",
        "source_project": str(target_path) if target_path else "",
        "role_or_tool": esc.station_role.lower(),
        "summary": esc.description or esc.evidence,
    }


def _enqueue_harness_signals(
    harness_frictions: List[ToolFrictionSignal],
    harness_escapes: List[StationEscapeSignal],
    target_path: Optional[Path],
) -> int:
    queue = [_friction_to_inbox_dict(f, target_path) for f in harness_frictions]
    queue.extend(_escape_to_inbox_dict(esc, target_path) for esc in harness_escapes)
    if queue:
        FactoryInbox().append_signals(queue)
    return len(queue)


def _parse_dead_end_entry(dead: Any) -> Dict[str, Any]:
    if not isinstance(dead, dict):
        s = str(dead).strip()
        return {"kind": "dead_end", "title": s, "reason": "", "prohibited_rule": "", "dead_end": s, "details": dead}
    title = str(dead.get("title") or dead.get("approach") or "").strip()
    reason = str(dead.get("reason") or "").strip()
    prohibited_rule = str(dead.get("prohibited_rule") or "").strip()
    return {
        "kind": "dead_end",
        "title": title,
        "reason": reason,
        "prohibited_rule": prohibited_rule,
        "dead_end": title or reason or prohibited_rule,
        "details": dead,
    }


def _parse_guard_failure_entry(gfail: Any) -> Dict[str, Any]:
    if not isinstance(gfail, dict):
        return {"kind": "guard_failure", "state": "", "message": str(gfail).strip(), "details": {}, "guard_failure": gfail}
    return {
        "kind": "guard_failure",
        "state": str(gfail.get("state", "")).strip(),
        "message": str(gfail.get("message", "")).strip(),
        "details": gfail.get("details", {}),
        "guard_failure": gfail,
    }
