"""Per-slice state storage, locked brigade.json RMW, migration, resolution, and cleanup."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from tools.brigade.models import BrigadeState, Station, Ticket, TransitionLog
from tools.common import fs as common_fs
from tools.common.paths import normalize_target_path

STALE_SLICE_HOURS: float = 24.0
SLICES_DIR_REL = Path(".edge") / "slices"
BRIGADE_FILE_REL = Path(".edge") / "brigade.json"
CHECKPOINT_FILE_REL = Path(".edge") / "checkpoint.json"
BRIGADE_LOCK_REL = Path(".edge") / "locks" / "brigade.lock"


class SliceResolutionError(ValueError):
    """Raised when --slice cannot uniquely identify an active slice."""

    def __init__(self, message: str, slice_ids: Optional[List[str]] = None, ambiguous: bool = False) -> None:
        super().__init__(message)
        self.slice_ids: List[str] = list(slice_ids or [])
        self.ambiguous: bool = ambiguous


def slices_dir(repo_root: Path) -> Path:
    return Path(repo_root) / SLICES_DIR_REL


def slice_state_path(repo_root: Path, slice_id: str) -> Path:
    return slices_dir(repo_root) / f"{slice_id}.json"


def slice_checkpoint_path(repo_root: Path, slice_id: str) -> Path:
    return slices_dir(repo_root) / f"{slice_id}.checkpoint.json"


def brigade_state_path(repo_root: Path) -> Path:
    return Path(repo_root) / BRIGADE_FILE_REL


def legacy_checkpoint_path(repo_root: Path) -> Path:
    return Path(repo_root) / CHECKPOINT_FILE_REL


def brigade_lock_path(repo_root: Path) -> Path:
    return Path(repo_root) / BRIGADE_LOCK_REL


def normalize_slice_id(raw: str) -> str:
    """Normalize a slice name or slug into a safe filesystem identifier."""
    return re.sub(r"[^a-zA-Z0-9_-]", "-", str(raw or "")).lower().strip("-")


def _ticket_slug_candidates(ticket_data: Any, fallback: str) -> Tuple[str, ...]:
    if isinstance(ticket_data, Ticket):
        return (
            (ticket_data.branch_name or "").rsplit("/", 1)[-1],
            ticket_data.domain or "",
            ticket_data.ticket_id or "",
            fallback,
        )
    if isinstance(ticket_data, dict):
        return (
            str(ticket_data.get("branch_name") or "").rsplit("/", 1)[-1],
            str(ticket_data.get("domain") or ""),
            str(ticket_data.get("ticket_id") or ""),
            fallback,
        )
    return (fallback,)


def derive_slice_id(ticket_data: Any, fallback: str = "legacy-slice") -> str:
    """Derive a stable slice slug from a Ticket object or raw ticket dict."""
    for candidate in _ticket_slug_candidates(ticket_data, fallback):
        slug = normalize_slice_id(candidate)
        if slug:
            return slug
    return "legacy-slice"


def read_json_dict_safe(path: Path) -> Optional[Dict[str, Any]]:
    """Read a JSON object safely without raising or creating files."""
    if not path.is_file():
        return None
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def list_slice_files(repo_root: Path) -> List[Path]:
    """Return sorted active slice JSON paths (excluding checkpoint files)."""
    sdir = slices_dir(repo_root)
    if not sdir.is_dir():
        return []
    return sorted(
        p for p in sdir.glob("*.json")
        if p.is_file() and not p.name.endswith(".checkpoint.json")
    )


def _parse_iso_datetime(raw: Any) -> Optional[datetime]:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def slice_age_hours(data: Dict[str, Any], *, now: Optional[datetime] = None) -> Optional[float]:
    """Return elapsed hours since slice updated_at (or created_at)."""
    ts = _parse_iso_datetime(data.get("updated_at") or data.get("created_at"))
    if ts is None:
        return None
    ref = now or datetime.now(timezone.utc)
    return max(0.0, (ref - ts).total_seconds() / 3600.0)


def is_slice_stale(
    data: Dict[str, Any],
    *,
    now: Optional[datetime] = None,
    threshold_hours: float = STALE_SLICE_HOURS,
) -> bool:
    """Return True when a slice has been idle strictly longer than threshold_hours."""
    age = slice_age_hours(data, now=now)
    return age is not None and age > threshold_hours


def list_active_slices(repo_root: Path) -> List[Dict[str, Any]]:
    """Load all active slice records read-only, enriched with slice_id and staleness."""
    now = datetime.now(timezone.utc)
    records: List[Dict[str, Any]] = []
    for path in list_slice_files(repo_root):
        raw = read_json_dict_safe(path)
        if raw is None:
            continue
        rec = dict(raw)
        state_val = str(rec.get("current_state") or "IDLE").strip().upper()
        if state_val == "IDLE" and not isinstance(rec.get("active_ticket"), dict):
            continue
        rec["slice_id"] = str(rec.get("slice_id") or path.stem)
        age = slice_age_hours(rec, now=now)
        rec["age_hours"] = round(age, 2) if age is not None else None
        rec["stale"] = age is not None and age > STALE_SLICE_HOURS
        records.append(rec)
    records.sort(key=lambda item: item["slice_id"])
    return records


def _default_brigade_payload(repo_root: Path) -> Dict[str, Any]:
    now_iso = datetime.now(timezone.utc).isoformat()
    return BrigadeState(repo_path=str(repo_root), base_branch="development", created_at=now_iso, updated_at=now_iso).to_dict()


def locked_update_brigade_json(
    repo_root: Path,
    updater: Callable[[Dict[str, Any]], Dict[str, Any]],
) -> Dict[str, Any]:
    """Perform locked raw-dict RMW on .edge/brigade.json under .edge/locks/brigade.lock."""
    return common_fs.locked_update_json(
        brigade_state_path(repo_root),
        updater,
        lock_path=brigade_lock_path(repo_root),
        default=_default_brigade_payload(repo_root),
    )


def load_shared_stations(repo_root: Path) -> Dict[str, Station]:
    """Load shared registered stations from .edge/brigade.json strictly read-only."""
    raw = read_json_dict_safe(brigade_state_path(repo_root))
    raw_stations = raw.get("stations") if isinstance(raw, dict) else None
    if not isinstance(raw_stations, dict):
        return {}
    return BrigadeState._migrate_stations(raw_stations)


def update_shared_station(
    repo_root: Path,
    role: str,
    station_dict: Optional[Dict[str, Any]],
) -> None:
    """Register or unregister a shared station in .edge/brigade.json under brigade.lock."""
    def _mutate(raw: Dict[str, Any]) -> Dict[str, Any]:
        stations = raw.get("stations")
        if not isinstance(stations, dict):
            stations = {}
        if station_dict is None:
            stations.pop(role, None)
        else:
            stations[role] = dict(station_dict)
        raw["stations"] = stations
        raw["updated_at"] = datetime.now(timezone.utc).isoformat()
        return raw

    locked_update_brigade_json(repo_root, _mutate)


def _needs_legacy_migration(raw: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(raw, dict):
        return False
    state_val = str(raw.get("current_state") or "IDLE").strip().upper()
    return state_val != "IDLE" and isinstance(raw.get("active_ticket"), dict)


def _pick_migration_slice_id(repo_root: Path, raw_ticket: Dict[str, Any]) -> Tuple[str, bool]:
    base_slug = derive_slice_id(raw_ticket)
    target_tid = str(raw_ticket.get("ticket_id") or "")
    candidate = base_slug
    idx = 2
    while True:
        path = slice_state_path(repo_root, candidate)
        if not path.exists():
            return candidate, False
        existing = read_json_dict_safe(path) or {}
        ex_ticket = existing.get("active_ticket") if isinstance(existing.get("active_ticket"), dict) else {}
        if target_tid and ex_ticket.get("ticket_id") == target_tid:
            return candidate, True
        candidate = f"{base_slug}-{idx}"
        idx += 1


def _move_legacy_checkpoint(repo_root: Path, slice_id: str) -> None:
    src = legacy_checkpoint_path(repo_root)
    if not src.is_file():
        return
    dst = slice_checkpoint_path(repo_root, slice_id)
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(src, dst)
    except OSError:
        common_fs.atomic_write_text(dst, src.read_text(encoding="utf-8"))
        src.unlink(missing_ok=True)


def _build_migrated_slice_payload(raw: Dict[str, Any], slice_id: str) -> Dict[str, Any]:
    now_iso = datetime.now(timezone.utc).isoformat()
    keys = (
        "version", "repo_path", "base_branch", "current_state", "active_ticket",
        "active_branch", "active_worktree", "stations", "review_findings",
        "examiner_receipt", "history", "blocked_reason", "created_at", "updated_at",
    )
    payload: Dict[str, Any] = {k: raw[k] for k in keys if k in raw}
    payload["slice_id"] = slice_id
    payload.setdefault("created_at", now_iso)
    payload.setdefault("updated_at", now_iso)
    return payload


def _reset_legacy_top_level(raw: Dict[str, Any]) -> Dict[str, Any]:
    raw["current_state"] = "IDLE"
    raw["active_ticket"] = None
    raw["active_branch"] = None
    raw["active_worktree"] = None
    raw["review_findings"] = []
    raw["examiner_receipt"] = None
    raw["blocked_reason"] = None
    raw["updated_at"] = datetime.now(timezone.utc).isoformat()
    return raw


def migrate_legacy_brigade_if_needed(repo_root: Path) -> Optional[str]:
    """Idempotently migrate a legacy non-IDLE .edge/brigade.json (+ checkpoint) into .edge/slices/."""
    b_path = brigade_state_path(repo_root)
    if not _needs_legacy_migration(read_json_dict_safe(b_path)):
        return None
    with common_fs.file_lock(brigade_lock_path(repo_root), stale_ttl=5.0, timeout=5.0) as acquired:
        if not acquired:
            raise TimeoutError(f"Failed to acquire lockfile: {brigade_lock_path(repo_root)}")
        raw = read_json_dict_safe(b_path)
        if not _needs_legacy_migration(raw):
            return None
        assert raw is not None
        slice_id, _ = _pick_migration_slice_id(repo_root, raw["active_ticket"])
        common_fs.atomic_write_json(slice_state_path(repo_root, slice_id), _build_migrated_slice_payload(raw, slice_id))
        _move_legacy_checkpoint(repo_root, slice_id)
        common_fs.atomic_write_json(b_path, _reset_legacy_top_level(raw))
        return slice_id


def _parse_issue_ref(ref: str) -> Optional[int]:
    cleaned = ref.strip().lstrip("#")
    return int(cleaned) if cleaned.isdigit() else None


def _slice_ref_strings(rec: Dict[str, Any], ticket: Dict[str, Any]) -> Tuple[str, ...]:
    return (
        str(rec.get("slice_id") or ""),
        str(ticket.get("ticket_id") or ""),
        str(ticket.get("branch_name") or ""),
        str(rec.get("active_branch") or ""),
    )


def _slice_matches_ref(rec: Dict[str, Any], ref: str) -> bool:
    needle = ref.strip()
    needle_low = needle.lower()
    norm_needle = normalize_slice_id(needle)
    ticket = rec.get("active_ticket") if isinstance(rec.get("active_ticket"), dict) else {}
    if any(val and val.lower() in (needle_low, norm_needle) for val in _slice_ref_strings(rec, ticket)):
        return True
    issue_num = _parse_issue_ref(needle)
    return issue_num is not None and ticket.get("issue_number") == issue_num


def _match_ref_in_slices(slices: List[Dict[str, Any]], ref: str) -> Optional[str]:
    for rec in slices:
        if _slice_matches_ref(rec, ref):
            return str(rec["slice_id"])
    return None


def _path_is_within(candidate: Path, worktree: Path) -> bool:
    try:
        cand_res = normalize_target_path(candidate).resolve()
        wt_res = normalize_target_path(worktree).resolve()
    except OSError:
        return False
    return cand_res == wt_res or wt_res in cand_res.parents


def _match_worktree_path(
    repo_root: Path,
    slices: List[Dict[str, Any]],
    candidate: Optional[Path],
) -> Optional[str]:
    if candidate is None:
        return None
    root_res = normalize_target_path(repo_root).resolve()
    for rec in slices:
        ticket = rec.get("active_ticket") if isinstance(rec.get("active_ticket"), dict) else {}
        raw_wt = ticket.get("worktree_path") or rec.get("active_worktree")
        if not raw_wt:
            continue
        wt_path = normalize_target_path(str(raw_wt)).resolve()
        if wt_path == root_res:
            continue
        if _path_is_within(candidate, wt_path):
            return str(rec["slice_id"])
    return None


def _format_slice_list(slices: List[Dict[str, Any]]) -> str:
    return ", ".join(str(s["slice_id"]) for s in slices)


def _resolve_explicit_ref(slices: List[Dict[str, Any]], ids: List[str], slice_ref: str) -> str:
    matched = _match_ref_in_slices(slices, slice_ref)
    if matched is not None:
        return matched
    avail = f" Active slices: {_format_slice_list(slices)}." if slices else " No active slices found."
    raise SliceResolutionError(f"Unknown slice reference '{slice_ref}'.{avail}", slice_ids=ids, ambiguous=False)


def _resolve_tier2_ref(
    repo_root: Path,
    slices: List[Dict[str, Any]],
    cwd: Optional[Path],
    raw_repo_arg: Optional[Path],
) -> Optional[str]:
    env_ref = os.environ.get("EDGE_SLICE_ID", "").strip()
    if env_ref:
        matched = _match_ref_in_slices(slices, env_ref)
        if matched is not None:
            return matched
    for cand in (raw_repo_arg, cwd):
        matched = _match_worktree_path(repo_root, slices, cand)
        if matched is not None:
            return matched
    return None


def resolve_slice_ref(
    repo_root: Path,
    slice_ref: Optional[str] = None,
    *,
    cwd: Optional[Path] = None,
    raw_repo_arg: Optional[Path] = None,
) -> Optional[str]:
    """Resolve active slice via 3-tier precedence: --slice > env/worktree > single fallback."""
    slices = list_active_slices(repo_root)
    ids = [str(s["slice_id"]) for s in slices]

    if slice_ref is not None and str(slice_ref).strip():
        return _resolve_explicit_ref(slices, ids, str(slice_ref))

    tier2 = _resolve_tier2_ref(repo_root, slices, cwd, raw_repo_arg)
    if tier2 is not None:
        return tier2

    if not slices:
        return None
    if len(slices) == 1:
        return str(slices[0]["slice_id"])
    raise SliceResolutionError(
        f"Multiple active slices found ({_format_slice_list(slices)}). Pass --slice <id> or run inside the slice worktree.",
        slice_ids=ids,
        ambiguous=True,
    )


def _log_signature(entry: Dict[str, Any]) -> Tuple[str, str, str, str]:
    return (
        str(entry.get("from_state") or ""),
        str(entry.get("to_state") or ""),
        str(entry.get("timestamp") or ""),
        str(entry.get("message") or ""),
    )


def _build_terminal_details(
    slice_id: str,
    state: BrigadeState,
    outcome: Optional[str],
) -> Dict[str, Any]:
    details: Dict[str, Any] = {"slice_id": slice_id}
    if outcome:
        details["outcome"] = outcome
    ticket = state.active_ticket
    if ticket is not None:
        details["ticket_id"] = ticket.ticket_id
        if ticket.issue_number is not None:
            details["issue_number"] = ticket.issue_number
        if ticket.parent_issue is not None:
            details["parent_issue"] = ticket.parent_issue
        if ticket.branch_name:
            details["branch_name"] = ticket.branch_name
        if ticket.track:
            details["track"] = ticket.track
    if state.examiner_receipt is not None:
        details["examiner_receipt"] = state.examiner_receipt.to_dict()
    return details


def _collect_gate_history_entries(state: BrigadeState) -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    for log in state.history:
        if log.from_state == "GATE" or log.to_state == "GATE":
            entries.append(log.to_dict())
    return entries


def finalize_slice_record(
    repo_root: Path,
    slice_id: str,
    state: BrigadeState,
    message: str,
    *,
    from_state: Optional[str] = None,
    to_state: str = "IDLE",
    outcome: Optional[str] = None,
) -> None:
    """Append valid GATE + terminal TransitionLogs under brigade.lock and unlink slice files."""
    eff_from = from_state or (
        state.current_state.value if hasattr(state.current_state, "value") else str(state.current_state)
    )
    gate_entries = _collect_gate_history_entries(state)
    terminal_log = TransitionLog(
        from_state=eff_from,
        to_state=to_state,
        timestamp=datetime.now(timezone.utc).isoformat(),
        success=True,
        message=message,
        details=_build_terminal_details(slice_id, state, outcome),
    ).to_dict()

    def _append_history(raw: Dict[str, Any]) -> Dict[str, Any]:
        hist = raw.get("history")
        if not isinstance(hist, list):
            hist = []
        seen: Set[Tuple[str, str, str, str]] = {_log_signature(e) for e in hist if isinstance(e, dict)}
        for g_entry in gate_entries:
            sig = _log_signature(g_entry)
            if sig not in seen:
                hist.append(g_entry)
                seen.add(sig)
        hist.append(terminal_log)
        raw["history"] = hist
        raw["updated_at"] = datetime.now(timezone.utc).isoformat()
        return raw

    locked_update_brigade_json(repo_root, _append_history)
    slice_state_path(repo_root, slice_id).unlink(missing_ok=True)
    cp_path = slice_checkpoint_path(repo_root, slice_id)
    cp_path.unlink(missing_ok=True)
    cp_path.with_suffix(".json.bak").unlink(missing_ok=True)
