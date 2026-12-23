"""Atomic per-CID debounce state persistence for PreInvocation and message heat guards (stdlib-only)."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any, Dict, List, Optional

from tools.brigade.guard.role_detection import to_wsl_path
from tools.brigade.guard.station_store import effective_stations_file

_SAFE_CID_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def _safe_cid_filename(cid: str) -> str:
    return _SAFE_CID_RE.sub("_", cid.strip()).strip("_")


def resolve_hook_state_path(payload: Dict[str, Any], cid: str = "") -> Optional[Path]:
    """Resolve per-CID .hook_state*.json path without cross-worker contention."""
    raw_artifact = str(payload.get("artifactDirectoryPath") or "").strip()
    if raw_artifact:
        return to_wsl_path(raw_artifact) / "scratch" / ".hook_state.json"
    eff_cid = (cid or str(payload.get("conversationId") or "")).strip()
    safe_cid = _safe_cid_filename(eff_cid)
    if not safe_cid:
        return None
    return effective_stations_file().parent / "scratch" / f".hook_state_{safe_cid}.json"


def _read_text_retry(path: Path) -> str:
    for attempt in range(3):
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:
            if attempt == 2:
                raise
            time.sleep(0.002)
    return ""


def _replace_retry(src: str, dst: Path) -> None:
    for attempt in range(3):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == 2:
                raise
            time.sleep(0.002)


def load_hook_state(path: Path) -> Dict[str, Any]:
    """Load and normalize hook debounce state, falling back cleanly on missing/corrupt JSON."""
    base: Dict[str, Any] = {"version": "1.0", "conversations": {}, "messageWarnings": {}}
    if not path.is_file():
        return base
    try:
        parsed = json.loads(_read_text_retry(path))
    except Exception:
        return base
    if not isinstance(parsed, dict):
        return base
    convs = parsed.get("conversations")
    warns = parsed.get("messageWarnings")
    base["conversations"] = dict(convs) if isinstance(convs, dict) else {}
    base["messageWarnings"] = dict(warns) if isinstance(warns, dict) else {}
    return base


def save_hook_state(path: Path, state: Dict[str, Any]) -> None:
    """Atomically persist hook state via unique sibling tempfile and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(state, indent=2, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
        _replace_retry(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _clear_conversation_debounce(path: Optional[Path], cid: str) -> None:
    if path is None or not cid or not path.is_file():
        return
    state = load_hook_state(path)
    if cid in state["conversations"]:
        del state["conversations"][cid]
        save_hook_state(path, state)


def update_conversation_heat_debounce(
    path: Optional[Path],
    cid: str,
    zone: str,
    tokens: int,
) -> bool:
    """Record zone transition in .hook_state*.json; return True iff a fresh notice should emit."""
    if zone == "GREEN":
        _clear_conversation_debounce(path, cid)
        return False
    if zone not in ("YELLOW", "RED"):
        return False
    if path is None or not cid:
        return True
    state = load_hook_state(path)
    prev = state["conversations"].get(cid)
    if isinstance(prev, dict) and prev.get("lastNotifiedZone") == zone:
        return False
    state["conversations"][cid] = {
        "lastNotifiedZone": zone,
        "lastNotifiedTokens": int(tokens),
        "updatedAt": datetime.now(timezone.utc).isoformat(),
    }
    save_hook_state(path, state)
    return True


def clear_message_warnings(path: Optional[Path], target_cids: List[str]) -> None:
    """Remove GREEN target CIDs from messageWarnings so future YELLOW re-entry advises once."""
    if path is None or not target_cids or not path.is_file():
        return
    state = load_hook_state(path)
    warns = state["messageWarnings"]
    changed = False
    for cid in target_cids:
        if cid in warns:
            del warns[cid]
            changed = True
    if changed:
        save_hook_state(path, state)


def consume_yellow_message_warnings(path: Optional[Path], target_cids: List[str]) -> List[str]:
    """Return target CIDs not yet advised for YELLOW and persist them atomically."""
    if not target_cids:
        return []
    if path is None:
        return list(target_cids)
    state = load_hook_state(path)
    warns = state["messageWarnings"]
    fresh = [cid for cid in target_cids if warns.get(cid) != "YELLOW"]
    if fresh:
        for cid in fresh:
            warns[cid] = "YELLOW"
        save_hook_state(path, state)
    return fresh
