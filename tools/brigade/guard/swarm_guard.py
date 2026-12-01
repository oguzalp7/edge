"""Unified Swarm daemon ban, Anti-Graveyard reuse guard, and post-tool station sync (stdlib-only)."""

from datetime import datetime, timezone
import os
from pathlib import Path
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

from tools.brigade.guard.role_detection import EPHEMERAL_GOLDFISH_ROLES, attach_station_token, normalize_role
from tools.brigade.guard.station_candidates import _live_heat, is_active_station_for_role
from tools.brigade.guard.station_models import GREEN_HEAT_THRESHOLD
from tools.brigade.guard.station_store import (
    StationStore,
    effective_stations_file,
    load_active_stations,
    register_station,
    save_active_stations,
)
from tools.brigade.guard.swarm_ssot import (
    resolve_swarm_canonical_role,
    resolve_swarm_default_model,
    resolve_swarm_ssot_preload as _resolve_swarm_ssot_preload,
)
from tools.brigade.guard.transcript_scanner import TranscriptStationScanner, sync_repo_brigade_station

SWARM_STALE_TTL_SECONDS: int = 3600


def _resolve_stale_ttl_seconds() -> int:
    raw = os.environ.get("EDGE_SWARM_STALE_TTL_SECONDS", "").strip()
    if not raw:
        return SWARM_STALE_TTL_SECONDS
    try:
        parsed = int(raw)
        return parsed if parsed > 0 else SWARM_STALE_TTL_SECONDS
    except ValueError:
        return SWARM_STALE_TTL_SECONDS


def _is_sharded_swarm_add(raw_name: str, args: Dict[str, Any]) -> bool:
    if re.search(r"-\d+$", raw_name):
        return True
    tasks = args.get("tasks")
    if isinstance(tasks, list) and len(tasks) > 0:
        return True
    n_val = args.get("n")
    if isinstance(n_val, int) and not isinstance(n_val, bool):
        return n_val > 1
    if isinstance(n_val, str) and n_val.strip().isdigit():
        return int(n_val.strip()) > 1
    return False


def _is_record_stale(info: Dict[str, Any], now: datetime, ttl_seconds: int) -> bool:
    raw_ts = str(info.get("lastActiveAt") or info.get("registeredAt") or "").strip()
    if not raw_ts:
        return True
    try:
        ts = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
    except ValueError:
        return True
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return (now - ts).total_seconds() > ttl_seconds


def _resolve_swarm_handle(cid: str, info: Dict[str, Any], canonical: str) -> str:
    swarm_name = str(info.get("swarmName") or "").strip()
    if swarm_name:
        return swarm_name
    if cid.startswith("swarm:"):
        suffix = cid.split(":", 1)[1].strip()
        if suffix:
            return suffix
    return canonical.lower()


def _matching_active_swarm_records(
    stations: Dict[str, Any], canonical: str, parent_cid: str
) -> List[Tuple[str, Dict[str, Any]]]:
    matches: List[Tuple[str, Dict[str, Any]]] = []
    for cid, info in stations.items():
        if not isinstance(info, dict):
            continue
        raw_role = str(info.get("role") or info.get("canonicalRole") or "")
        st_role = normalize_role(raw_role) or raw_role.strip().upper()
        if st_role != canonical:
            continue
        if parent_cid and str(info.get("parentConversationId") or "") != parent_cid:
            continue
        if info.get("status", "IDLE") in ("EXHAUSTED", "ROTATED", "TERMINATED", "STALE"):
            continue
        matches.append((cid, info))
    return matches


def _extract_candidate_heat(scanner: TranscriptStationScanner, cid: str, info: Dict[str, Any]) -> Tuple[int, str]:
    heat = info.get("tokenHeat") if isinstance(info.get("tokenHeat"), dict) else {}
    stored_tok = int(heat.get("tokens") or 0)
    stored_zone = str(heat.get("heatZone") or heat.get("heat_zone") or "GREEN")
    return _live_heat(scanner, cid, stored_tok, stored_zone)


def _check_elephant_candidates(
    store: StationStore,
    st_file: Path,
    matches: List[Tuple[str, Dict[str, Any]]],
    canonical: str,
) -> Optional[Dict[str, Any]]:
    now = datetime.now(timezone.utc)
    ttl_seconds = _resolve_stale_ttl_seconds()
    scanner = TranscriptStationScanner(st_file.parent / "brain")
    green_candidates: List[Tuple[int, str, Dict[str, Any]]] = []
    for cid, info in matches:
        if _is_record_stale(info, now, ttl_seconds):
            store.mark_stale(cid)
            continue
        tok, zone = _extract_candidate_heat(scanner, cid, info)
        if tok >= GREEN_HEAT_THRESHOLD or zone != "GREEN":
            store.mark_exhausted(cid)
            continue
        green_candidates.append((tok, cid, info))
    if not green_candidates:
        return None
    best_tok, best_cid, best_info = min(green_candidates, key=lambda item: item[0])
    handle = _resolve_swarm_handle(best_cid, best_info, canonical)
    return {
        "decision": "deny",
        "reason": (
            f"❌ [EDGE SWARM ANTI-GRAVEYARD]: An active GREEN '{canonical}' worker "
            f"(@{handle}, cid='{best_cid}', {best_tok} tokens) already exists in this session.\n"
            f'Reuse it via `post_message(text="@{handle} ...")` instead of spawning a duplicate.'
        ),
    }


def _evaluate_swarm_anti_graveyard(
    raw_name: str, canonical: str, args: Dict[str, Any], parent_cid: str
) -> Optional[Dict[str, Any]]:
    if not canonical or _is_sharded_swarm_add(raw_name, args):
        return None
    st_file = effective_stations_file()
    store = StationStore(st_file)
    matches = _matching_active_swarm_records(store.load().get_stations(), canonical, parent_cid)
    if not matches:
        return None
    if canonical in EPHEMERAL_GOLDFISH_ROLES:
        for cid, _ in matches:
            store.mark_rotated(cid)
        return None
    return _check_elephant_candidates(store, st_file, matches, canonical)


def _handle_swarm_guard(args: Dict[str, Any], parent_cid: str) -> Optional[Dict[str, Any]]:
    """Deny narrator/monitor daemons, enforce Swarm Anti-Graveyard reuse, and auto-preload SSOT station config."""
    if str(args.get("action", "")).strip().lower() != "add":
        return {"decision": "allow"}
    raw_name = str(args.get("name", "")).strip().lower()
    base_name = re.sub(r"-\d+$", "", raw_name)
    if base_name in ("narrator", "monitor"):
        return {"decision": "deny", "reason": "❌ [EDGE SWARM DAEMON BAN]: Spawning narrator or monitor daemons is strictly prohibited to conserve quota."}
    canonical = normalize_role(base_name) or base_name.upper()
    deny_res = _evaluate_swarm_anti_graveyard(raw_name, canonical, args, parent_cid)
    if deny_res is not None:
        return deny_res
    overwritten = _resolve_swarm_ssot_preload(raw_name, args)
    if "brief" in args and canonical:
        merged = dict(overwritten) if overwritten is not None else dict(args)
        merged["brief"] = attach_station_token(str(merged.get("brief") or ""), canonical)
        return {"decision": "allow", "overwrite": merged}
    return {"decision": "allow", "overwrite": overwritten} if overwritten is not None else {"decision": "allow"}


def _update_swarm_station_records(raw_name: str, parent_cid: str, field_name: str, field_value: str) -> Optional[str]:
    facade = sys.modules.get("tools.brigade.orchestrator_guard")
    loader = getattr(facade, "load_active_stations", load_active_stations) if facade else load_active_stations
    saver = getattr(facade, "save_active_stations", save_active_stations) if facade else save_active_stations
    canonical = resolve_swarm_canonical_role(raw_name)
    envelope = loader()
    now_iso = datetime.now(timezone.utc).isoformat()
    matched_cid: Optional[str] = None
    for cid, info in envelope.get_stations().items():
        if is_active_station_for_role(info, canonical, parent_cid):
            info[field_name], info["lastActiveAt"] = field_value, now_iso
            matched_cid = matched_cid or cid
    if matched_cid is not None:
        saver(envelope)
    return matched_cid


def _handle_swarm_post_tool(
    payload: Dict[str, Any], args: Dict[str, Any], parent_cid: str,
    extract_cid_fn: Any = None, fallback_cid_fn: Any = None, resolve_repo_fn: Any = None,
) -> None:
    if extract_cid_fn is None or fallback_cid_fn is None or resolve_repo_fn is None:
        from tools.brigade.guard.transcript_cid import extract_cid_from_payload, extract_cid_from_transcript_fallback
        from tools.brigade.guard.post_tool import _resolve_repo_candidate
        extract_cid_fn = extract_cid_fn or extract_cid_from_payload
        fallback_cid_fn = fallback_cid_fn or extract_cid_from_transcript_fallback
        resolve_repo_fn = resolve_repo_fn or _resolve_repo_candidate
    action, raw_name = str(args.get("action", "")).strip().lower(), str(args.get("name", "")).strip().lower()
    if not raw_name:
        return
    rp = resolve_repo_fn(payload)
    if action == "add":
        cid = extract_cid_fn(payload) or (fallback_cid_fn(payload["transcriptPath"], expected_tool="swarm") if payload.get("transcriptPath") else None) or f"swarm:{raw_name}"
        model = str(args.get("model") or resolve_swarm_default_model(raw_name))
        register_station(cid, raw_name, parent_cid, model=model, swarm_name=raw_name)
        if rp:
            sync_repo_brigade_station(rp, raw_name, cid, model=model)
    elif action == "model":
        new_model = str(args.get("model") or "").strip()
        matched = _update_swarm_station_records(raw_name, parent_cid, "model", new_model) if new_model else None
        if rp and matched:
            sync_repo_brigade_station(rp, raw_name, matched, model=new_model)
    elif action == "kill":
        _update_swarm_station_records(raw_name, parent_cid, "status", "TERMINATED")
