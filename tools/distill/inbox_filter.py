"""Signal fingerprinting, noise classification, and prune filtering for FactoryInbox."""

from datetime import datetime, timedelta, timezone
import hashlib
import re
from typing import Any, Dict, Optional, Set

from tools.common.paths import to_wsl_path
from tools.distill.lexical_gate import LexicalStackGate
from tools.distill.state_io import (
    BENIGN_WSL_RELAY_BANNER_RE,
    EXPECTED_GUARDRAIL_MARKERS,
    _BACKGROUND_NOTICE_MARKER,
    _TOOL_EXEC_ERROR_MARKER,
    _TRUNCATED_NOTICE_MARKER,
    _is_anchored_zero_exit,
    _is_benign_manage_task_status,
    _is_empty_exit_one,
    _is_ephemeral_test_path,
    _sanitize_signal_summary,
    _strip_benign_wsl_relay_lines,
    _strip_control_and_ansi,
    has_edge_harness_anchor,
)

_INBOX_PRESERVATION_MARKERS = (
    "Traceback", "ERROR:", "error TS", "fatal:", "FAILED", "BLOCKED",
    "AssertionError", "SyntaxError", "ModuleNotFoundError",
    "Encountered error in tool execution", "was forcefully killed", "hung or required excessive polling",
)
_NONZERO_EXIT_RE = re.compile(r"Command exited with code\s+[1-9]\d*")
_BENIGN_INBOX_TOOLS = frozenset({"read_file", "read_board", "edit_file", "manage_task", "invoke_subagent"})
_BENIGN_INBOX_SNIPPETS = ("Showing lines ", "Made 1 replacement")
PRUNE_REASONS = (
    "exit_zero",
    "benign_tool",
    "truncated_notice",
    "empty_exit_one",
    "expected_guardrail",
    "project_stack",
    "ephemeral",
    "duplicate",
    "resolved",
    "expired",
)


def compute_signal_fingerprint(kind: str, role_or_tool: str, summary: str) -> str:
    """Compute deterministic 16-char SHA-256 fingerprint for deduplicating inbox signals."""
    clean_summary = _sanitize_signal_summary(summary)
    return hashlib.sha256(f"{kind}:{role_or_tool}:{clean_summary}".lower().encode("utf-8")).hexdigest()[:16]


def _normalize_scope_path(raw: str) -> str:
    if not raw or not raw.strip():
        return ""
    return to_wsl_path(raw.strip()).replace("\\", "/").rstrip("/").lower()


def match_project_scope(source_project: str, target_project: str) -> bool:
    """Return True when source_project equals or lives under target_project."""
    proj = _normalize_scope_path(target_project)
    if not proj:
        return True
    src = _normalize_scope_path(source_project)
    return bool(src) and (src == proj or src.startswith(proj + "/"))


def _is_expired_signal(created_at: str, max_age_days: int, now: datetime) -> bool:
    if not created_at or not isinstance(created_at, str):
        return False
    ts_str = created_at.strip()
    if ts_str.endswith("Z"):
        ts_str = ts_str[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(ts_str)
    except (ValueError, TypeError):
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (now - dt) > timedelta(days=max_age_days)


def _has_preservation_marker(summary: str) -> bool:
    if not summary:
        return False
    if _NONZERO_EXIT_RE.search(summary):
        return True
    cleaned = BENIGN_WSL_RELAY_BANNER_RE.sub("", summary)
    return any(marker in cleaned for marker in _INBOX_PRESERVATION_MARKERS)


def _is_benign_override(role_or_tool: str, summary: str) -> bool:
    if _TOOL_EXEC_ERROR_MARKER in summary:
        return False
    if _BACKGROUND_NOTICE_MARKER in summary:
        return True
    if role_or_tool in ("read_file", "view_file") and "Showing lines " in summary:
        return True
    return role_or_tool == "manage_task" and _is_benign_manage_task_status(summary)


def _is_project_stack_noise(role_or_tool: str, summary: str) -> bool:
    cleaned = _strip_benign_wsl_relay_lines(_strip_control_and_ansi(summary))
    combined = f"{role_or_tool} {cleaned}"
    if has_edge_harness_anchor(combined):
        return False
    scope_class, _ = LexicalStackGate.classify(combined)
    return scope_class == "REPO_LOCAL"


def _classify_structural_noise(
    role_or_tool: str,
    summary: str,
    drop_exit_zero: bool,
    drop_benign_tools: bool,
) -> Optional[str]:
    if drop_exit_zero and _is_anchored_zero_exit(summary) and _TOOL_EXEC_ERROR_MARKER not in summary:
        return "exit_zero"
    if not drop_benign_tools:
        return None
    if any(m in summary for m in EXPECTED_GUARDRAIL_MARKERS):
        return "expected_guardrail"
    if _is_empty_exit_one(summary):
        return "empty_exit_one"
    return "benign_tool" if _is_benign_override(role_or_tool, summary) else None


def _classify_benign_tail(role_or_tool: str, summary: str) -> Optional[str]:
    if _has_preservation_marker(summary):
        return None
    if _TRUNCATED_NOTICE_MARKER in summary:
        return "truncated_notice"
    if role_or_tool in _BENIGN_INBOX_TOOLS or any(snip in summary for snip in _BENIGN_INBOX_SNIPPETS):
        return "benign_tool"
    return None


def _classify_noise_reason(
    kind: str,
    role_or_tool: str,
    summary: str,
    drop_exit_zero: bool = True,
    drop_benign_tools: bool = True,
    drop_project_stack: bool = False,
) -> Optional[str]:
    if kind != "HARNESS_FRICTION":
        return None
    structural = _classify_structural_noise(role_or_tool, summary, drop_exit_zero, drop_benign_tools)
    if structural:
        return structural
    if drop_project_stack and _is_project_stack_noise(role_or_tool, summary):
        return "project_stack"
    return _classify_benign_tail(role_or_tool, summary) if drop_benign_tools else None


def _check_age_or_dup(record: Dict[str, Any], fp: str, seen_fps: Set[str], opts: Dict[str, Any], now: datetime) -> Optional[str]:
    if opts["max_age_days"] is not None and _is_expired_signal(str(record.get("created_at", "")), opts["max_age_days"], now):
        return "expired"
    if opts["deduplicate"] and fp in seen_fps:
        return "duplicate"
    return None


def classify_prune_reason(record: Dict[str, Any], fp: str, seen_fps: Set[str], opts: Dict[str, Any], now: datetime) -> Optional[str]:
    """Return prune reason key for an inbox record or None to retain."""
    if opts["resolved_only"]:
        return "resolved" if record.get("resolved", False) else None
    if opts["drop_ephemeral"] and _is_ephemeral_test_path(str(record.get("source_project", ""))):
        return "ephemeral"
    noise = _classify_noise_reason(
        str(record.get("kind", "HARNESS_FRICTION")),
        str(record.get("role_or_tool", "")),
        str(record.get("summary", "")),
        opts["drop_exit_zero"],
        opts["drop_benign_tools"],
        bool(opts.get("drop_project_stack", False)),
    )
    return noise or _check_age_or_dup(record, fp, seen_fps, opts, now)
