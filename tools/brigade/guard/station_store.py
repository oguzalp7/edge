"""Persistent active station store, bounded lockfile concurrency, and fork-safe CID promotion (stdlib-only)."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
from typing import Any, Dict, Iterator, List, Optional, Tuple, Union

from tools.brigade.guard.role_detection import EPHEMERAL_GOLDFISH_ROLES, normalize_role, to_wsl_path
from tools.brigade.guard.station_models import StationRecord, StationStoreEnvelope, TokenHeatRecord
from tools.brigade.guard.transcript_roles import _SWARM_TAG_RE, extract_message_body

_LOCK_STALE_TTL_SECONDS: float = 5.0
_LOCK_SPIN_BUDGET_SECONDS: float = 0.014
_RETRY_ATTEMPTS: int = 3
_RETRY_SLEEP_SECONDS: float = 0.002

_PROCESS_LOCKS_GUARD = threading.Lock()
_PROCESS_LOCKS: Dict[str, threading.RLock] = {}

_SENDER_CID_RE = re.compile(r"\bsender=([A-Za-z0-9_-]+)")
_BOARD_ASSIGN_RE = re.compile(r"recorded on the board as #\d+ for @([a-z0-9_-]+)", re.IGNORECASE)
_SHARD_SUFFIX_RE = re.compile(r"-\d+$")
_INACTIVE_STATUSES = frozenset({"TERMINATED", "ROTATED", "STALE"})


def _get_process_lock(store_path: Path) -> threading.RLock:
    key = str(store_path.resolve())
    with _PROCESS_LOCKS_GUARD:
        lock = _PROCESS_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PROCESS_LOCKS[key] = lock
        return lock


def _reap_stale_lock(lock_path: Path, stale_ttl: float) -> bool:
    try:
        age = time.time() - lock_path.stat().st_mtime
        if age > stale_ttl:
            os.unlink(lock_path)
            return True
    except OSError:
        return True
    return False


def _try_acquire_lockfile(lock_path: Path) -> bool:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + _LOCK_SPIN_BUDGET_SECONDS
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, str(os.getpid()).encode("ascii", errors="ignore"))
            finally:
                os.close(fd)
            return True
        except FileExistsError:
            if _reap_stale_lock(lock_path, _LOCK_STALE_TTL_SECONDS):
                continue
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.001)
        except OSError:
            return False


@contextmanager
def _store_lock(store_path: Path) -> Iterator[None]:
    proc_lock = _get_process_lock(store_path)
    lock_path = store_path.with_name(f".{store_path.name}.lock")
    with proc_lock:
        acquired = _try_acquire_lockfile(lock_path)
        try:
            yield
        finally:
            if acquired:
                try:
                    os.unlink(lock_path)
                except OSError:
                    pass


def _read_text_with_retry(path: Path) -> str:
    for attempt in range(_RETRY_ATTEMPTS):
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:
            if attempt == _RETRY_ATTEMPTS - 1:
                raise
            time.sleep(_RETRY_SLEEP_SECONDS)
    return ""


def _replace_with_retry(src: str, dst: Path) -> None:
    for attempt in range(_RETRY_ATTEMPTS):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == _RETRY_ATTEMPTS - 1:
                raise
            time.sleep(_RETRY_SLEEP_SECONDS)


def _atomic_write_json(target: Path, payload: Dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, indent=2, ensure_ascii=False)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(serialized)
        _replace_with_retry(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _normalize_envelope_payload(envelope: Any) -> Dict[str, Any]:
    now_iso = datetime.now(timezone.utc).isoformat()
    if isinstance(envelope, StationStoreEnvelope):
        return {
            "version": envelope.get("version", "1.0"),
            "initializedAt": envelope.get("initializedAt", now_iso),
            "sessions": envelope.get("sessions", {}),
            "stations": envelope.get_stations(),
        }
    if isinstance(envelope, dict) and ("version" in envelope or "stations" in envelope):
        return {
            "version": envelope.get("version", "1.0"),
            "initializedAt": envelope.get("initializedAt", now_iso),
            "sessions": envelope.get("sessions", {}),
            "stations": envelope.get("stations", {}),
        }
    stations = dict(envelope) if isinstance(envelope, dict) else {}
    return {"version": "1.0", "initializedAt": now_iso, "sessions": {}, "stations": stations}


def _strip_shard_suffix(name: str) -> str:
    return _SHARD_SUFFIX_RE.sub("", name.strip().lower())


def _is_sharded_name(name: str) -> bool:
    return bool(_SHARD_SUFFIX_RE.search(name.strip().lower()))


def _swarm_name_matches_role(swarm_name: str, canonical_role: str) -> bool:
    if not swarm_name:
        return False
    base = _strip_shard_suffix(swarm_name)
    return (normalize_role(base) or base.upper()) == canonical_role


def _extract_head_binding_hints(transcript_path: str) -> Tuple[str, str]:
    """Extract (parent_cid, swarm_name) from <= 4 SYSTEM lines in bounded transcript head."""
    tp = to_wsl_path(transcript_path)
    if not transcript_path or not tp.is_file():
        return "", ""
    parent_cid, swarm_name, sys_seen = "", "", 0
    try:
        with open(tp, "r", encoding="utf-8-sig", errors="ignore") as fh:
            for idx, line in enumerate(fh):
                if idx >= 25 or sys_seen >= 4:
                    break
                parent_cid, swarm_name, sys_seen = _scan_head_system_line(line, parent_cid, swarm_name, sys_seen)
                if parent_cid and swarm_name:
                    break
    except OSError:
        pass
    return parent_cid, swarm_name


def _scan_head_system_line(line: str, parent_cid: str, swarm_name: str, sys_seen: int) -> Tuple[str, str, int]:
    try:
        obj = json.loads(line)
    except Exception:
        return parent_cid, swarm_name, sys_seen
    if not isinstance(obj, dict) or obj.get("source") != "SYSTEM":
        return parent_cid, swarm_name, sys_seen
    content = str(obj.get("content") or "")
    if not parent_cid:
        m_sender = _SENDER_CID_RE.search(content)
        if m_sender:
            parent_cid = m_sender.group(1).strip()
    if not swarm_name:
        swarm_name = _extract_swarm_handle_from_content(content)
    return parent_cid, swarm_name, sys_seen + 1


def _extract_swarm_handle_from_content(content: str) -> str:
    m_board = _BOARD_ASSIGN_RE.search(content)
    if m_board:
        return m_board.group(1).strip().lower()
    body = extract_message_body(content)
    m_tag = _SWARM_TAG_RE.search(body)
    if m_tag:
        return (m_tag.group(1) or m_tag.group(2) or "").strip().lower()
    return ""


def _active_synthetic_candidates(
    stations: Dict[str, Any],
    parent_cid: str,
) -> List[Tuple[str, Dict[str, Any]]]:
    cands: List[Tuple[str, Dict[str, Any]]] = []
    for cid, info in stations.items():
        if not cid.startswith("swarm:") or not isinstance(info, dict):
            continue
        if info.get("status", "IDLE") in _INACTIVE_STATUSES:
            continue
        info_parent = str(info.get("parentConversationId") or "")
        if parent_cid and info_parent != parent_cid:
            continue
        if not parent_cid and info_parent:
            continue
        cands.append((cid, info))
    return cands


def _find_exact_synthetic_match(
    synth_cands: List[Tuple[str, Dict[str, Any]]],
    swarm_name: str,
) -> Optional[str]:
    target_cid = f"swarm:{swarm_name}"
    for cid, info in synth_cands:
        rec_name = str(info.get("swarmName") or "").strip().lower()
        if cid.lower() == target_cid or rec_name == swarm_name:
            return cid
    return None


def _is_nonsharded_role_synth_match(cid: str, info: Dict[str, Any], canonical_role: str) -> bool:
    raw_role = str(info.get("canonicalRole") or info.get("role") or "")
    rec_role = normalize_role(raw_role) or raw_role.strip().upper()
    if rec_role != canonical_role:
        return False
    suffix = cid.split(":", 1)[1] if ":" in cid else ""
    rec_name = str(info.get("swarmName") or suffix).strip().lower()
    return not _is_sharded_name(rec_name) and not _is_sharded_name(suffix)


def _find_unique_nonsharded_role_match(
    synth_cands: List[Tuple[str, Dict[str, Any]]],
    canonical_role: str,
) -> Optional[str]:
    matches = [cid for cid, info in synth_cands if _is_nonsharded_role_synth_match(cid, info, canonical_role)]
    return matches[0] if len(matches) == 1 else None


def _find_promotable_synthetic_cid(
    stations: Dict[str, Any],
    canonical_role: str,
    parent_cid: str,
    swarm_name: str,
) -> Optional[str]:
    """Fork-safe selector for a synthetic swarm:<name> ghost eligible for promotion."""
    if canonical_role in EPHEMERAL_GOLDFISH_ROLES:
        return None
    synth_cands = _active_synthetic_candidates(stations, parent_cid)
    if not synth_cands:
        return None
    if swarm_name:
        if not _swarm_name_matches_role(swarm_name, canonical_role):
            return None
        exact = _find_exact_synthetic_match(synth_cands, swarm_name)
        if exact is not None:
            return exact
        if _is_sharded_name(swarm_name):
            return None
    return _find_unique_nonsharded_role_match(synth_cands, canonical_role)


def _sync_brigade_json_promotion(
    cwd: Optional[Union[Path, str]],
    old_cid: str,
    real_cid: str,
    now_iso: str,
) -> None:
    if not cwd or not old_cid:
        return
    brigade_json = to_wsl_path(str(cwd)) / ".edge" / "brigade.json"
    if not brigade_json.is_file():
        return
    try:
        data = json.loads(_read_text_with_retry(brigade_json))
    except Exception:
        return
    stations = data.get("stations") if isinstance(data, dict) else None
    if not isinstance(stations, dict):
        return
    if _rewrite_brigade_station_cid(stations, old_cid, real_cid, now_iso):
        _atomic_write_json(brigade_json, data)


def _rewrite_brigade_station_cid(
    stations: Dict[str, Any],
    old_cid: str,
    real_cid: str,
    now_iso: str,
) -> bool:
    changed = False
    for entry in stations.values():
        if not isinstance(entry, dict):
            continue
        if entry.get("conversation_id") == old_cid or entry.get("conversationId") == old_cid:
            entry["conversation_id"] = real_cid
            entry["conversationId"] = real_cid
            entry["updated_at"] = now_iso
            changed = True
    return changed


def _record_heat_state(info: Dict[str, Any]) -> Tuple[int, str]:
    heat = info.get("tokenHeat") if isinstance(info.get("tokenHeat"), dict) else {}
    tok = int(heat.get("tokens") or 0)
    zone = str(heat.get("heatZone") or heat.get("heat_zone") or "GREEN")
    return tok, zone


def _is_bound_record_unchanged(
    existing: Any,
    transcript_path: str,
    tokens: int,
    heat_zone: str,
    has_token_data: bool,
) -> bool:
    if not isinstance(existing, dict):
        return False
    cur_tok, cur_zone = _record_heat_state(existing)
    eff_tok, eff_zone = (tokens, heat_zone) if has_token_data else (cur_tok, cur_zone)
    eff_status = "EXHAUSTED" if eff_zone == "RED" else str(existing.get("status", "IDLE"))
    return (
        str(existing.get("transcriptPath") or "") == transcript_path
        and cur_tok == eff_tok
        and cur_zone == eff_zone
        and str(existing.get("status", "IDLE")) == eff_status
    )


def _update_session_registered_list(
    env: StationStoreEnvelope,
    parent_cid: str,
    real_cid: str,
    now_iso: str,
    replaced_cid: Optional[str] = None,
) -> None:
    if not parent_cid:
        return
    sess = env.setdefault("sessions", {}).setdefault(
        parent_cid,
        {"parentConversationId": parent_cid, "registeredStations": [], "lastScannedAt": now_iso},
    )
    reg = sess.setdefault("registeredStations", [])
    if replaced_cid and replaced_cid in reg:
        reg[:] = [cid for cid in reg if cid != replaced_cid]
    if real_cid not in reg:
        reg.append(real_cid)
    sess["lastScannedAt"] = now_iso


def _real_record_matches_swarm_name(
    info: Dict[str, Any],
    raw_name: str,
    canonical: str,
    is_sharded: bool,
) -> bool:
    rec_name = str(info.get("swarmName") or "").strip().lower()
    if rec_name:
        return rec_name == raw_name
    if is_sharded:
        return False
    raw_role = str(info.get("canonicalRole") or info.get("role") or "")
    rec_role = normalize_role(raw_role) or raw_role.strip().upper()
    return rec_role == canonical


def _find_active_real_cid_for_swarm_name(
    stations: Dict[str, Any],
    raw_name: str,
    canonical: str,
    parent_cid: str,
) -> Optional[str]:
    is_sharded = _is_sharded_name(raw_name)
    for cid, info in stations.items():
        if cid.startswith("swarm:") or not isinstance(info, dict):
            continue
        if info.get("status", "IDLE") in _INACTIVE_STATUSES:
            continue
        if parent_cid and str(info.get("parentConversationId") or "") != parent_cid:
            continue
        if _real_record_matches_swarm_name(info, raw_name, canonical, is_sharded):
            return cid
    return None


class StationStore:
    """Concurrency-safe atomic JSON backing store for persistent Brigade stations."""

    def __init__(self, store_path: Path):
        self.store_path = Path(store_path)

    def locked(self) -> Iterator[None]:
        return _store_lock(self.store_path)

    def load(self) -> StationStoreEnvelope:
        if not self.store_path.exists():
            env = StationStoreEnvelope()
            self.save(env)
            return env
        try:
            raw_data = json.loads(_read_text_with_retry(self.store_path))
        except Exception:
            raw_data = {}
        raw_dict = raw_data if isinstance(raw_data, dict) else {}
        env = StationStoreEnvelope(raw_dict)
        if "version" not in raw_dict and "stations" not in raw_dict:
            self.save(env)
        return env

    def save(self, envelope: Union[StationStoreEnvelope, Dict[str, Any]]) -> None:
        payload = _normalize_envelope_payload(envelope)
        _atomic_write_json(self.store_path, payload)

    def register(
        self,
        conversation_id: str,
        role: str,
        parent_cid: str = "",
        model: str = "flash",
        swarm_name: str = "",
        transcript_path: str = "",
    ) -> StationRecord:
        if not conversation_id:
            raise ValueError("conversation_id is required")
        canonical = normalize_role(role) or role.strip().upper()
        now_iso = datetime.now(timezone.utc).isoformat()
        record = StationRecord(
            conversation_id,
            role,
            canonical,
            parent_cid,
            model=model or "flash",
            registered_at=now_iso,
            last_active_at=now_iso,
            swarm_name=swarm_name.strip(),
            transcript_path=transcript_path.strip(),
        )
        with self.locked():
            env = self.load()
            env.get_stations()[conversation_id] = record.to_dict()
            _update_session_registered_list(env, parent_cid, conversation_id, now_iso)
            self.save(env)
        return record

    def register_or_enrich_swarm_station(
        self,
        raw_name: str,
        parent_cid: str,
        model: str,
    ) -> str:
        """Enrich an already-bound real CID on reverse-race PostToolUse, else register swarm:<name>."""
        norm_name = raw_name.strip().lower()
        canonical = normalize_role(_strip_shard_suffix(norm_name)) or _strip_shard_suffix(norm_name).upper()
        now_iso = datetime.now(timezone.utc).isoformat()
        with self.locked():
            env = self.load()
            stations = env.get_stations()
            existing_cid = _find_active_real_cid_for_swarm_name(stations, norm_name, canonical, parent_cid)
            if existing_cid is not None:
                rec = stations[existing_cid]
                rec["model"] = model or rec.get("model") or "flash"
                rec["swarmName"] = norm_name
                rec["lastActiveAt"] = now_iso
                self.save(env)
                return existing_cid
            synth_cid = f"swarm:{norm_name}"
            record = StationRecord(
                synth_cid, norm_name, canonical, parent_cid,
                model=model or "flash", registered_at=now_iso, last_active_at=now_iso, swarm_name=norm_name,
            )
            stations[synth_cid] = record.to_dict()
            _update_session_registered_list(env, parent_cid, synth_cid, now_iso)
            self.save(env)
            return synth_cid

    def _set_status(self, conversation_id: str, status: str) -> None:
        with self.locked():
            env = self.load()
            stations = env.get_stations()
            if conversation_id in stations:
                stations[conversation_id]["status"] = status
                stations[conversation_id]["lastActiveAt"] = datetime.now(timezone.utc).isoformat()
                self.save(env)

    def mark_many_exhausted(self, conversation_ids: List[str]) -> None:
        """Atomically mark multiple station records EXHAUSTED under one lock."""
        if not conversation_ids:
            return
        now_iso = datetime.now(timezone.utc).isoformat()
        with self.locked():
            env = self.load()
            stations = env.get_stations()
            changed = False
            for cid in conversation_ids:
                rec = stations.get(cid)
                if isinstance(rec, dict) and rec.get("status") != "EXHAUSTED":
                    rec["status"] = "EXHAUSTED"
                    rec["lastActiveAt"] = now_iso
                    changed = True
            if changed:
                self.save(env)

    def mark_exhausted(self, conversation_id: str) -> None:
        self._set_status(conversation_id, "EXHAUSTED")

    def mark_rotated(self, conversation_id: str) -> None:
        self._set_status(conversation_id, "ROTATED")

    def mark_stale(self, conversation_id: str) -> None:
        self._set_status(conversation_id, "STALE")

    def bind_and_refresh_station(
        self,
        real_cid: str,
        canonical_role: str,
        transcript_path: str,
        *,
        tokens: int = 0,
        heat_zone: str = "GREEN",
        has_token_data: bool = True,
        parent_cid: str = "",
        swarm_name: str = "",
        cwd: Optional[Union[Path, str]] = None,
    ) -> Dict[str, Any]:
        """Bind real UUID/transcriptPath, fork-safely promote synthetic swarm:<name>, and refresh heat."""
        canonical = normalize_role(canonical_role) or canonical_role.strip().upper()
        if self.store_path.exists():
            fast_existing = self.load().get_stations().get(real_cid)
            if _is_bound_record_unchanged(fast_existing, transcript_path, tokens, heat_zone, has_token_data):
                return fast_existing
        hint_parent, hint_swarm = _extract_head_binding_hints(transcript_path)
        eff_parent = parent_cid or hint_parent
        eff_swarm = (swarm_name or hint_swarm).strip().lower()
        return self._commit_bind_and_refresh(
            real_cid, canonical, transcript_path, tokens, heat_zone, has_token_data, eff_parent, eff_swarm, cwd
        )

    def _commit_bind_and_refresh(
        self,
        real_cid: str,
        canonical: str,
        transcript_path: str,
        tokens: int,
        heat_zone: str,
        has_token_data: bool,
        eff_parent: str,
        eff_swarm: str,
        cwd: Optional[Union[Path, str]],
    ) -> Dict[str, Any]:
        now_iso = datetime.now(timezone.utc).isoformat()
        promoted_cid: Optional[str] = None
        with self.locked():
            env = self.load()
            stations = env.get_stations()
            existing = stations.get(real_cid)
            if _is_bound_record_unchanged(existing, transcript_path, tokens, heat_zone, has_token_data):
                return existing
            if isinstance(existing, dict):
                rec = existing
                rec_parent = str(rec.get("parentConversationId") or eff_parent)
            else:
                promoted_cid = _find_promotable_synthetic_cid(stations, canonical, eff_parent, eff_swarm)
                rec, rec_parent = _build_promoted_or_fresh_record(
                    stations, promoted_cid, real_cid, canonical, eff_parent, eff_swarm, now_iso
                )
            _apply_live_binding_fields(rec, real_cid, canonical, transcript_path, tokens, heat_zone, has_token_data, now_iso)
            stations[real_cid] = rec
            _update_session_registered_list(env, rec_parent, real_cid, now_iso, replaced_cid=promoted_cid)
            self.save(env)
        if promoted_cid and cwd:
            _sync_brigade_json_promotion(cwd, promoted_cid, real_cid, now_iso)
        return rec


def _build_promoted_or_fresh_record(
    stations: Dict[str, Any],
    promoted_cid: Optional[str],
    real_cid: str,
    canonical: str,
    eff_parent: str,
    eff_swarm: str,
    now_iso: str,
) -> Tuple[Dict[str, Any], str]:
    if promoted_cid and promoted_cid in stations:
        rec = dict(stations.pop(promoted_cid))
        rec_parent = str(rec.get("parentConversationId") or eff_parent)
        rec["parentConversationId"] = rec_parent
        return rec, rec_parent
    safe_swarm = eff_swarm if _swarm_name_matches_role(eff_swarm, canonical) else ""
    fresh = StationRecord(
        real_cid, canonical, canonical, eff_parent,
        registered_at=now_iso, last_active_at=now_iso, swarm_name=safe_swarm,
    ).to_dict()
    return fresh, eff_parent


def _apply_live_binding_fields(
    rec: Dict[str, Any],
    real_cid: str,
    canonical: str,
    transcript_path: str,
    tokens: int,
    heat_zone: str,
    has_token_data: bool,
    now_iso: str,
) -> None:
    rec["conversationId"] = real_cid
    rec["role"] = canonical
    rec["canonicalRole"] = canonical
    rec["transcriptPath"] = transcript_path
    rec["lastActiveAt"] = now_iso
    if has_token_data:
        rec["tokenHeat"] = TokenHeatRecord(tokens=tokens, heat_zone=heat_zone, last_calculated_at=now_iso).to_dict()
        if heat_zone == "RED":
            rec["status"] = "EXHAUSTED"
    elif "tokenHeat" not in rec:
        rec["tokenHeat"] = TokenHeatRecord(tokens=0, heat_zone="GREEN", last_calculated_at=now_iso).to_dict()


def get_active_stations_path() -> Path:
    """Resolve the active stations JSON path via cross-OS env helper."""
    from tools.common import env as _edge_env

    return _edge_env.get_active_stations_path()


def effective_stations_file() -> Path:
    facade = sys.modules.get("tools.brigade.orchestrator_guard")
    if facade is not None and "ACTIVE_STATIONS_FILE" in facade.__dict__:
        val = facade.__dict__["ACTIVE_STATIONS_FILE"]
        if val is not None:
            return Path(val)
    if "ACTIVE_STATIONS_FILE" in globals():
        val = globals()["ACTIVE_STATIONS_FILE"]
        if val is not None:
            return Path(val)
    return get_active_stations_path()


def __getattr__(name: str) -> Any:
    if name == "ACTIVE_STATIONS_FILE":
        return get_active_stations_path()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def load_active_stations() -> StationStoreEnvelope:
    return StationStore(effective_stations_file()).load()


def save_active_stations(data: Union[StationStoreEnvelope, Dict[str, Any]]) -> None:
    StationStore(effective_stations_file()).save(data)


def register_station(
    conversation_id: str,
    role: str,
    parent_cid: str = "",
    model: str = "flash",
    swarm_name: str = "",
) -> Optional[StationRecord]:
    return (
        StationStore(effective_stations_file()).register(
            conversation_id, role, parent_cid, model=model, swarm_name=swarm_name
        )
        if conversation_id
        else None
    )


def find_active_station(role: str, parent_cid: str = "") -> Optional[Tuple[str, Dict[str, Any]]]:
    canonical = normalize_role(role) or role.strip().upper()
    data = load_active_stations()
    stations = data.get_stations() if isinstance(data, StationStoreEnvelope) else (data.get("stations") if isinstance(data, dict) and "stations" in data else data)
    for cid, info in stations.items():
        if not isinstance(info, dict):
            continue
        st_role = normalize_role(info.get("role", "") or info.get("canonicalRole", "")) or info.get("role", "").upper()
        if st_role == canonical and info.get("status", "IDLE") not in ("EXHAUSTED", "ROTATED", "TERMINATED", "STALE"):
            if not parent_cid or info.get("parentConversationId") == parent_cid:
                return cid, info
    return None
