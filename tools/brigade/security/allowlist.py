"""SHA-256-pinned security audit allowlist loading, drift detection, application, and updates."""

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from tools.brigade.security.constants import _ALLOWLIST_REASON_PREFIX
from tools.brigade.security.ledger_select import _finding_rel_path
from tools.brigade.security.models import SecurityFinding, _write_json_atomic

ALLOWLIST_REASON_PREFIX = _ALLOWLIST_REASON_PREFIX
_ALLOWLIST_REASON_STEM = ALLOWLIST_REASON_PREFIX.rstrip()
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_REQUIRED_FIELDS: Tuple[str, ...] = (
    "id",
    "file",
    "file_sha256",
    "entrypoint",
    "sink",
    "attack_class",
    "reason",
    "approved_by",
    "approved_at",
)


@dataclass
class AllowlistEntry:
    id: str
    file: str
    file_sha256: str
    entrypoint: str
    sink: str
    attack_class: str
    reason: str
    approved_by: str
    approved_at: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _normalize_rel_path(raw: str) -> str:
    return raw.strip().replace("\\", "/").lstrip("./")


def _parse_allowlist_entry(raw: Any) -> Optional[AllowlistEntry]:
    if not isinstance(raw, dict):
        return None
    cleaned: Dict[str, str] = {}
    for key in _REQUIRED_FIELDS:
        val = raw.get(key)
        if not isinstance(val, str) or not val.strip():
            return None
        cleaned[key] = val.strip()
    if not _SHA256_RE.match(cleaned["file_sha256"]):
        return None
    cleaned["file"] = _normalize_rel_path(cleaned["file"])
    return AllowlistEntry(**cleaned)


def _extract_raw_entries(raw: Any) -> Optional[List[Any]]:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict) and isinstance(raw.get("entries"), list):
        return raw["entries"]
    return None


def load_allowlist(sec_dir: Path) -> List[AllowlistEntry]:
    """Loads valid SHA-256-pinned allowlist entries fail-closed (missing/corrupt -> [])."""
    allow_path = Path(sec_dir) / "allowlist.json"
    if not allow_path.is_file():
        return []
    try:
        raw = json.loads(allow_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    items = _extract_raw_entries(raw)
    if items is None:
        return []
    entries: List[AllowlistEntry] = []
    for item in items:
        parsed = _parse_allowlist_entry(item)
        if parsed is not None:
            entries.append(parsed)
    return entries


def _find_matching_entry(
    finding: SecurityFinding,
    rel: str,
    live_sha: str,
    entries: List[AllowlistEntry],
) -> Optional[AllowlistEntry]:
    if not live_sha:
        return None
    norm_rel = _normalize_rel_path(rel)
    sink = str(finding.trace.get("sink") or "")
    for entry in entries:
        if (
            entry.id == finding.finding_id
            and entry.file == norm_rel
            and entry.file_sha256 == live_sha
            and entry.attack_class == finding.attack_class
            and entry.sink == sink
        ):
            return entry
    return None


def find_stale_allowlisted_files(
    prior_findings: List[SecurityFinding],
    shas: Dict[str, str],
    entries: List[AllowlistEntry],
) -> Set[str]:
    """Returns files with previously allowlisted findings lacking a live SHA-matching entry."""
    stale: Set[str] = set()
    for finding in prior_findings:
        if finding.verdict != "rejected":
            continue
        reason = finding.rejection_reason or ""
        if not reason.startswith(_ALLOWLIST_REASON_STEM):
            continue
        rel = _normalize_rel_path(_finding_rel_path(finding))
        if _find_matching_entry(finding, rel, shas.get(rel, ""), entries) is None:
            stale.add(rel)
    return stale


def apply_allowlist(
    findings: List[SecurityFinding],
    shas: Dict[str, str],
    entries: List[AllowlistEntry],
) -> List[SecurityFinding]:
    """Downgrades non-rejected findings matching an exact live SHA-256-pinned entry."""
    if not entries:
        return list(findings)
    updated: List[SecurityFinding] = []
    for finding in findings:
        if finding.verdict == "rejected":
            updated.append(finding)
            continue
        rel = _normalize_rel_path(_finding_rel_path(finding))
        entry = _find_matching_entry(finding, rel, shas.get(rel, ""), entries)
        if entry is None:
            updated.append(finding)
            continue
        updated.append(
            SecurityFinding(
                finding_id=finding.finding_id,
                fingerprint=finding.fingerprint,
                verdict="rejected",
                severity=None,
                attack_class=finding.attack_class,
                boundary=finding.boundary,
                trace=finding.trace,
                evidence=finding.evidence,
                rejection_reason=f"{ALLOWLIST_REASON_PREFIX}{entry.reason}",
                blocker=finding.blocker,
                fix_target=finding.fix_target,
            )
        )
    return updated


def _read_findings_for_id(sec_dir: Path, finding_id: str) -> Tuple[Optional[SecurityFinding], str]:
    findings_path = sec_dir / "findings.json"
    if not findings_path.is_file():
        return None, f"Missing findings file: {findings_path}"
    try:
        raw = json.loads(findings_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, f"Invalid JSON in {findings_path}: {exc}"
    items = raw.get("findings") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return None, f"Invalid findings schema in {findings_path}"
    for item in items:
        if isinstance(item, dict) and item.get("finding_id") == finding_id:
            return SecurityFinding.from_dict(item), ""
    return None, f"Finding '{finding_id}' not found in {findings_path}"


def _read_allowlist_for_update(allow_path: Path) -> Tuple[Optional[List[Dict[str, Any]]], str]:
    if not allow_path.is_file():
        return [], ""
    try:
        raw = json.loads(allow_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, f"Refusing to overwrite corrupted allowlist {allow_path}: {exc}"
    items = _extract_raw_entries(raw)
    if items is None:
        return None, f"Refusing to overwrite invalid allowlist schema in {allow_path}"
    return [item for item in items if isinstance(item, dict)], ""


def _upsert_entry_dict(entries: List[Dict[str, Any]], new_entry: Dict[str, Any]) -> List[Dict[str, Any]]:
    key = (new_entry["id"], new_entry["file"], new_entry["sink"])
    result: List[Dict[str, Any]] = []
    replaced = False
    for existing in entries:
        ex_key = (
            str(existing.get("id") or ""),
            _normalize_rel_path(str(existing.get("file") or "")),
            str(existing.get("sink") or ""),
        )
        if ex_key == key:
            result.append(new_entry)
            replaced = True
        else:
            result.append(existing)
    if not replaced:
        result.append(new_entry)
    return result


def _validate_add_inputs(finding_id: str, reason: str, approved_by: str) -> Tuple[str, str, str, str]:
    clean_id = (finding_id or "").strip()
    clean_reason = (reason or "").strip()
    clean_approver = (approved_by or "captain").strip() or "captain"
    if not clean_reason:
        return "", "", "", "Allowlist --reason must be non-empty."
    if not clean_id:
        return "", "", "", "Allowlist --allowlist-add finding_id must be non-empty."
    return clean_id, clean_reason, clean_approver, ""


def _build_entry(
    finding: SecurityFinding,
    rel: str,
    live_sha: str,
    reason: str,
    approved_by: str,
    now_iso: str,
) -> AllowlistEntry:
    return AllowlistEntry(
        id=finding.finding_id,
        file=rel,
        file_sha256=live_sha,
        entrypoint=str(finding.trace.get("entrypoint") or ""),
        sink=str(finding.trace.get("sink") or ""),
        attack_class=finding.attack_class,
        reason=reason,
        approved_by=approved_by,
        approved_at=now_iso,
    )


def add_allowlist_entry(
    repo_path: Path,
    finding_id: str,
    reason: str,
    approved_by: str = "captain",
) -> Tuple[bool, str]:
    """Adds or updates a SHA-256-pinned entry in .edge/security/allowlist.json (fail-closed)."""
    clean_id, clean_reason, clean_approver, input_err = _validate_add_inputs(finding_id, reason, approved_by)
    if input_err:
        return False, input_err

    repo = Path(repo_path).resolve()
    sec_dir = repo / ".edge" / "security"
    finding, err = _read_findings_for_id(sec_dir, clean_id)
    if finding is None:
        return False, err

    rel = _normalize_rel_path(_finding_rel_path(finding))
    target_path = (repo / rel).resolve()
    if not target_path.is_file():
        return False, f"Target file not found for finding '{clean_id}': {rel}"

    allow_path = sec_dir / "allowlist.json"
    existing, read_err = _read_allowlist_for_update(allow_path)
    if existing is None:
        return False, read_err

    live_sha = hashlib.sha256(target_path.read_bytes()).hexdigest()
    now_iso = datetime.now(timezone.utc).isoformat()
    entry = _build_entry(finding, rel, live_sha, clean_reason, clean_approver, now_iso)
    merged = _upsert_entry_dict(existing, entry.to_dict())
    _write_json_atomic(allow_path, {"version": "1.0.0", "updated_at": now_iso, "entries": merged})
    return True, f"Allowlisted {entry.id} ({rel}, sha256={live_sha[:12]}...) in {allow_path}"
