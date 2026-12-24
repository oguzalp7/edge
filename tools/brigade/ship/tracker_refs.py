"""Ship-prep submodule: zero-disk tracker issue ref discovery (git trailers + brigade.json)."""

from datetime import datetime
import json
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_CLOSES_TRAILER_RE = re.compile(r"(?im)^\s*Closes\s+#(\d+)\b")
_PARENT_SPEC_TRAILER_RE = re.compile(r"(?im)^\s*Parent\s+Spec:\s*#(\d+)\b")


def _run_git_stdout(repo_path: Path, args: List[str]) -> str:
    try:
        proc = subprocess.run(
            ["git", *args], cwd=str(repo_path), capture_output=True, text=True, check=False
        )
        return proc.stdout if proc.returncode == 0 else ""
    except OSError:
        return ""


def _base_commit_ts(repo_path: Path, base_ref: Optional[str]) -> int:
    if not base_ref:
        return 0
    out = _run_git_stdout(repo_path, ["log", "-1", "--format=%ct", base_ref]).strip()
    try:
        return int(out) if out else 0
    except ValueError:
        return 0


def _parse_iso_ts(ts_val: Any) -> Optional[int]:
    if not isinstance(ts_val, str) or not ts_val.strip():
        return None
    try:
        return int(datetime.fromisoformat(ts_val.strip().replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def read_git_log_issue_refs(
    repo_path: Path, base_ref: Optional[str]
) -> Tuple[List[int], Optional[int]]:
    if not base_ref:
        return [], None
    log_out = _run_git_stdout(repo_path, ["log", "--format=%B", f"{base_ref}..HEAD"])
    if not log_out:
        return [], None
    parent_matches = _PARENT_SPEC_TRAILER_RE.findall(log_out)
    parent = int(parent_matches[-1]) if parent_matches else None
    closes = [int(m) for m in _CLOSES_TRAILER_RE.findall(log_out) if int(m) != parent]
    return list(dict.fromkeys(closes)), parent


def _entry_issue_if_in_range(entry: Any, base_ts: int) -> Tuple[Optional[int], Optional[int]]:
    if not isinstance(entry, dict):
        return None, None
    entry_ts = _parse_iso_ts(entry.get("timestamp"))
    if base_ts > 0 and (entry_ts is None or entry_ts < base_ts):
        return None, None
    details = entry.get("details")
    if not isinstance(details, dict):
        return None, None
    iss = int(details["issue_number"]) if details.get("issue_number") is not None else None
    par = int(details["parent_issue"]) if details.get("parent_issue") is not None else None
    return iss, par


def _extract_issues_from_brigade_data(
    data: Dict[str, Any], base_ts: int
) -> Tuple[List[int], Optional[int], bool]:
    ticket = data.get("active_ticket")
    issues: List[int] = []
    parent: Optional[int] = None
    b_offline = False
    if isinstance(ticket, dict):
        if ticket.get("issue_number") is not None:
            issues.append(int(ticket["issue_number"]))
        if ticket.get("parent_issue") is not None:
            parent = int(ticket["parent_issue"])
        b_offline = bool(ticket.get("tracker_offline", False))
    for entry in data.get("history") or []:
        iss, par = _entry_issue_if_in_range(entry, base_ts)
        if iss is not None:
            issues.append(iss)
        if parent is None and par is not None:
            parent = par
    deduped = [n for n in dict.fromkeys(issues) if n != parent]
    return deduped, parent, b_offline


def _collect_slice_issue_refs(
    root: Path,
    issues: List[int],
    parent: Optional[int],
    b_offline: bool,
) -> Tuple[Optional[int], bool]:
    from tools.brigade.slice_store import list_active_slices

    for rec in list_active_slices(root):
        ticket = rec.get("active_ticket")
        if not isinstance(ticket, dict):
            continue
        if ticket.get("issue_number") is not None:
            issues.append(int(ticket["issue_number"]))
        if parent is None and ticket.get("parent_issue") is not None:
            parent = int(ticket["parent_issue"])
        if not ticket.get("tracker_offline", True):
            b_offline = False
        elif not issues:
            b_offline = bool(ticket.get("tracker_offline", False))
    return parent, b_offline


def _extract_root_issue_refs(root: Path, base_ts: int) -> Tuple[List[int], Optional[int], bool]:
    cfg = root / ".edge" / "brigade.json"
    issues: List[int] = []
    parent: Optional[int] = None
    b_offline = False
    if cfg.is_file():
        try:
            data = json.loads(cfg.read_text(encoding="utf-8"))
        except Exception:
            data = None
        if isinstance(data, dict):
            hist_issues, hist_parent, hist_offline = _extract_issues_from_brigade_data(data, base_ts)
            issues.extend(hist_issues)
            parent = hist_parent
            b_offline = hist_offline
    parent, b_offline = _collect_slice_issue_refs(root, issues, parent, b_offline)
    deduped = [n for n in dict.fromkeys(issues) if n != parent]
    return deduped, parent, b_offline


def read_brigade_issue_refs(
    repo_path: Path, base_ref: Optional[str] = None
) -> Tuple[List[int], Optional[int], bool]:
    from tools.common.fs import resolve_target_repo_root

    roots = [resolve_target_repo_root(repo_path)]
    if repo_path not in roots:
        roots.append(repo_path)
    base_ts = _base_commit_ts(repo_path, base_ref)
    for root in roots:
        deduped, parent, b_offline = _extract_root_issue_refs(root, base_ts)
        if deduped or parent is not None:
            return deduped, parent, b_offline
    return [], None, False
