"""Locked admission, concurrency cap, identity uniqueness, and file-overlap guards."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from tools.brigade.slice_store import list_active_slices, slice_state_path
from tools.common import env as common_env
from tools.common import fs as common_fs

ADMISSION_LOCK_REL = Path(".edge") / "locks" / "admission.lock"
CAP_EXCLUDED_STATES = frozenset({"PAUSED", "AWAITING_MERGE", "IDLE"})


@dataclass
class AdmissionResult:
    """Outcome of atomic slice admission and O_EXCL claim."""

    allowed: bool
    reason: str = ""
    warnings: List[str] = field(default_factory=list)
    claim_path: Optional[Path] = None
    conflicting_slices: List[str] = field(default_factory=list)


def admission_lock_path(repo_root: Path) -> Path:
    """Return primary-repo admission lockfile path."""
    return Path(repo_root) / ADMISSION_LOCK_REL


def _normalize_scope_path(raw: str) -> str:
    norm = str(raw or "").strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.rstrip("/")


def _collect_scope_paths(expected_files: Optional[Sequence[str]], target_file: str) -> Set[str]:
    paths: Set[str] = set()
    for item in expected_files or ():
        norm = _normalize_scope_path(item)
        if norm:
            paths.add(norm)
    norm_target = _normalize_scope_path(target_file)
    if norm_target:
        paths.add(norm_target)
    return paths


def _slice_scope_paths(rec: Dict[str, Any]) -> Set[str]:
    ticket = rec.get("active_ticket") if isinstance(rec.get("active_ticket"), dict) else {}
    return _collect_scope_paths(ticket.get("expected_files"), str(ticket.get("target_file") or ""))


def _format_cap_slice_entry(rec: Dict[str, Any]) -> str:
    sid = str(rec.get("slice_id") or "")
    st = str(rec.get("current_state") or "IDLE")
    tag = " [STALE]" if rec.get("stale") else ""
    return f"{sid} [{st}]{tag}"


def _stale_conflict_suffix(rec: Dict[str, Any]) -> str:
    if not rec.get("stale"):
        return ""
    sid = str(rec.get("slice_id") or "")
    return f" [STALE] (idle >24h — run 'brigade abort <repo> --slice {sid}' to reclaim)"


def _check_identity_conflict(
    rec: Dict[str, Any],
    slice_id: str,
    branch_name: str,
    issue_number: Optional[int],
) -> Optional[str]:
    sid = str(rec.get("slice_id") or "")
    stale_note = _stale_conflict_suffix(rec)
    if sid.lower() == slice_id.lower():
        return f"Cannot start slice: slice_id '{slice_id}' is already active (unconditional identity deny).{stale_note}"
    ticket = rec.get("active_ticket") if isinstance(rec.get("active_ticket"), dict) else {}
    br_low = branch_name.strip().lower()
    if br_low:
        for existing_br in (ticket.get("branch_name"), rec.get("active_branch")):
            if existing_br and str(existing_br).strip().lower() == br_low:
                return f"Cannot start slice: branch '{branch_name}' is already owned by slice '{sid}'.{stale_note}"
    if issue_number is not None and ticket.get("issue_number") == issue_number:
        return f"Cannot start slice: issue #{issue_number} is already owned by slice '{sid}'.{stale_note}"
    return None


def _check_identity_conflicts(
    slices: List[Dict[str, Any]],
    slice_id: str,
    branch_name: str,
    issue_number: Optional[int],
) -> Optional[AdmissionResult]:
    for rec in slices:
        msg = _check_identity_conflict(rec, slice_id, branch_name, issue_number)
        if msg is not None:
            return AdmissionResult(allowed=False, reason=msg, conflicting_slices=[str(rec.get("slice_id") or "")])
    return None


def _check_concurrency_cap(slices: List[Dict[str, Any]]) -> Optional[AdmissionResult]:
    max_cap = common_env.get_max_active_slices()
    running = [
        rec for rec in slices
        if str(rec.get("current_state") or "").strip().upper() not in CAP_EXCLUDED_STATES
    ]
    if len(running) < max_cap:
        return None
    listing = ", ".join(_format_cap_slice_entry(rec) for rec in slices)
    return AdmissionResult(
        allowed=False,
        reason=(
            f"Cannot start slice: active slice cap reached ({len(running)}/{max_cap}). "
            f"Active slices: {listing}. Finish, pause, or abort a slice first."
        ),
        conflicting_slices=[str(rec.get("slice_id") or "") for rec in running],
    )


def _check_file_overlaps(
    slices: List[Dict[str, Any]],
    requested_paths: Set[str],
    allow_overlap: bool,
) -> Optional[AdmissionResult]:
    if allow_overlap or not requested_paths:
        return None
    conflicts: List[str] = []
    details: List[str] = []
    for rec in slices:
        shared = sorted(requested_paths & _slice_scope_paths(rec))
        if shared:
            sid = str(rec.get("slice_id") or "")
            conflicts.append(sid)
            details.append(f"{sid} ({', '.join(shared)}){_stale_conflict_suffix(rec)}")
    if not conflicts:
        return None
    return AdmissionResult(
        allowed=False,
        reason=(
            f"Cannot start slice: file overlap detected with {'; '.join(details)}. "
            "Pass --allow-overlap to override."
        ),
        conflicting_slices=conflicts,
    )


def _claim_slice_exclusive(
    claim_path: Path,
    slice_id: str,
    branch_name: str,
    issue_number: Optional[int],
    expected_files: List[str],
    target_file: str,
) -> bool:
    claim_path.parent.mkdir(parents=True, exist_ok=True)
    now_iso = datetime.now(timezone.utc).isoformat()
    placeholder = {
        "version": "1.0.0",
        "slice_id": slice_id,
        "current_state": "TRIAGE",
        "active_branch": branch_name,
        "active_ticket": {
            "ticket_id": "",
            "branch_name": branch_name,
            "issue_number": issue_number,
            "target_file": target_file,
            "expected_files": list(expected_files),
        },
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    payload = (json.dumps(placeholder, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        fd = os.open(str(claim_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)
    return True


def release_slice_claim(claim_path: Optional[Path]) -> None:
    """Unlink a claimed slice file on rollback or failure."""
    if claim_path is not None:
        Path(claim_path).unlink(missing_ok=True)


def _evaluate_admission(
    slices: List[Dict[str, Any]],
    claim_path: Path,
    slice_id: str,
    branch_name: str,
    issue_number: Optional[int],
    requested_paths: Set[str],
    allow_overlap: bool,
) -> Optional[AdmissionResult]:
    if claim_path.exists():
        return AdmissionResult(
            allowed=False,
            reason=f"Cannot start slice: slice file '{slice_id}.json' already exists.",
            conflicting_slices=[slice_id],
        )
    for check in (
        _check_identity_conflicts(slices, slice_id, branch_name, issue_number),
        _check_concurrency_cap(slices),
        _check_file_overlaps(slices, requested_paths, allow_overlap),
    ):
        if check is not None:
            return check
    return None


def admit_and_claim_slice(
    repo_root: Path,
    slice_id: str,
    *,
    branch_name: str,
    issue_number: Optional[int] = None,
    expected_files: Optional[Sequence[str]] = None,
    target_file: str = "",
    allow_overlap: bool = False,
) -> AdmissionResult:
    """Atomically validate cap/identity/overlap guards and O_EXCL-claim .edge/slices/<id>.json."""
    root = Path(repo_root)
    claim_path = slice_state_path(root, slice_id)
    exp_list = list(expected_files or ())
    requested_paths = _collect_scope_paths(exp_list, target_file)
    with common_fs.file_lock(admission_lock_path(root), stale_ttl=5.0, timeout=5.0) as acquired:
        if not acquired:
            return AdmissionResult(allowed=False, reason="Timed out acquiring admission lock.")
        slices = list_active_slices(root)
        blocked = _evaluate_admission(
            slices, claim_path, slice_id, branch_name, issue_number, requested_paths, allow_overlap
        )
        if blocked is not None:
            return blocked
        warnings: List[str] = []
        if not requested_paths and slices:
            warnings.append(
                f"WARNING: Slice '{slice_id}' has undeclared scope (empty expected_files/target_file) "
                "alongside active slice(s); overlap check skipped."
            )
        if not _claim_slice_exclusive(claim_path, slice_id, branch_name, issue_number, exp_list, target_file):
            return AdmissionResult(
                allowed=False,
                reason=f"Cannot start slice: slice_id '{slice_id}' was already claimed concurrently.",
                conflicting_slices=[slice_id],
            )
        return AdmissionResult(allowed=True, warnings=warnings, claim_path=claim_path)
