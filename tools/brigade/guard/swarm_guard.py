"""Unified Swarm daemon ban, Anti-Graveyard reuse guard, and post-tool station sync (stdlib-only)."""

from datetime import datetime, timezone
from pathlib import Path
import re
import sys
from typing import Any, Dict, Iterable, List, Optional, Tuple

from tools.brigade.guard.heat_policy import classify_heat_zone, resolve_heat_thresholds
from tools.brigade.guard.message_guard import (
    SWARM_STALE_TTL_SECONDS,
    _handle_message_heat_guard,
    _is_record_stale,
    _resolve_stale_ttl_seconds,
    _resolve_swarm_handle,
)
from tools.brigade.guard.role_detection import EPHEMERAL_GOLDFISH_ROLES, attach_station_token, normalize_role
from tools.brigade.guard.station_candidates import _live_heat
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

_SHARD_SUFFIX_RE = re.compile(r"-\d+$")
_DEAD_STATUSES = frozenset({"ROTATED", "TERMINATED", "STALE"})
_NON_ACTIVE_STATUSES = frozenset({"EXHAUSTED", "ROTATED", "TERMINATED", "STALE"})


def allocate_goldfish_handle(role_slug: str, existing_handles: Iterable[str]) -> str:
    """Allocate a collision-free monotonic handle for ephemeral Goldfish roles."""
    base = _SHARD_SUFFIX_RE.sub("", str(role_slug or "").strip().lower())
    used = {str(h or "").strip().lower() for h in existing_handles if str(h or "").strip()}
    if not base or base not in used:
        return base
    idx = 2
    while f"{base}-{idx}" in used:
        idx += 1
    return f"{base}-{idx}"


def _collect_non_terminated_handles(stations: Dict[str, Any], parent_cid: str) -> List[str]:
    handles: List[str] = []
    for cid, info in stations.items():
        if not isinstance(info, dict):
            continue
        if parent_cid and str(info.get("parentConversationId") or "") != parent_cid:
            continue
        if str(info.get("status") or "").upper() == "TERMINATED":
            continue
        rec_name = str(info.get("swarmName") or "").strip().lower()
        if rec_name:
            handles.append(rec_name)
        elif cid.startswith("swarm:"):
            handles.append(cid[6:].strip().lower())
    return handles


def _is_sharded_swarm_add(raw_name: str, args: Dict[str, Any]) -> bool:
    if _SHARD_SUFFIX_RE.search(raw_name):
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
        if info.get("status", "IDLE") in _NON_ACTIVE_STATUSES:
            continue
        matches.append((cid, info))
    return matches


def _extract_candidate_heat(
    scanner: TranscriptStationScanner,
    cid: str,
    info: Dict[str, Any],
    canonical: str = "",
) -> Tuple[int, str]:
    heat = info.get("tokenHeat") if isinstance(info.get("tokenHeat"), dict) else {}
    stored_tok = int(heat.get("tokens") or 0)
    stored_zone = str(heat.get("heatZone") or heat.get("heat_zone") or "GREEN")
    return _live_heat(
        scanner,
        cid,
        stored_tok,
        stored_zone,
        transcript_path=info.get("transcriptPath"),
        role=canonical,
    )


def _check_elephant_candidates(
    store: StationStore,
    st_file: Path,
    matches: List[Tuple[str, Dict[str, Any]]],
    canonical: str,
) -> Optional[Dict[str, Any]]:
    now = datetime.now(timezone.utc)
    ttl_seconds = _resolve_stale_ttl_seconds()
    thresholds = resolve_heat_thresholds(canonical)
    scanner = TranscriptStationScanner(st_file.parent / "brain")
    green_candidates: List[Tuple[int, str, Dict[str, Any]]] = []
    for cid, info in matches:
        if _is_record_stale(info, now, ttl_seconds):
            store.mark_stale(cid)
            continue
        tok, zone = _extract_candidate_heat(scanner, cid, info, canonical=canonical)
        if classify_heat_zone(tok, role=canonical, thresholds=thresholds) != "GREEN" or zone != "GREEN":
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
    if not canonical:
        return None
    is_goldfish = canonical in EPHEMERAL_GOLDFISH_ROLES
    if not is_goldfish and _is_sharded_swarm_add(raw_name, args):
        return None
    st_file = effective_stations_file()
    store = StationStore(st_file)
    matches = _matching_active_swarm_records(store.load().get_stations(), canonical, parent_cid)
    if not matches:
        return None
    if is_goldfish:
        for cid, _ in matches:
            store.mark_rotated(cid)
        return None
    return _check_elephant_candidates(store, st_file, matches, canonical)


def _rewrite_colliding_goldfish_name(raw_name: str, canonical: str, parent_cid: str) -> str:
    if canonical not in EPHEMERAL_GOLDFISH_ROLES or not raw_name:
        return raw_name
    stations = StationStore(effective_stations_file()).load().get_stations()
    used_handles = _collect_non_terminated_handles(stations, parent_cid)
    if raw_name not in set(used_handles):
        return raw_name
    return allocate_goldfish_handle(raw_name, used_handles)


def _build_swarm_allow_response(
    raw_name: str, canonical: str, args: Dict[str, Any], parent_cid: str
) -> Dict[str, Any]:
    effective_name = _rewrite_colliding_goldfish_name(raw_name, canonical, parent_cid)
    overwritten = _resolve_swarm_ssot_preload(raw_name, args)
    if effective_name != raw_name:
        merged = dict(overwritten) if overwritten is not None else dict(args)
        merged["name"] = effective_name
        overwritten = merged
    if "brief" in args and canonical:
        merged = dict(overwritten) if overwritten is not None else dict(args)
        merged["brief"] = attach_station_token(str(merged.get("brief") or ""), canonical)
        return {"decision": "allow", "overwrite": merged}
    return {"decision": "allow", "overwrite": overwritten} if overwritten is not None else {"decision": "allow"}


def _handle_swarm_guard(args: Dict[str, Any], parent_cid: str) -> Optional[Dict[str, Any]]:
    """Deny narrator/monitor daemons, enforce Swarm Anti-Graveyard reuse, and auto-preload SSOT station config."""
    if str(args.get("action", "")).strip().lower() != "add":
        return {"decision": "allow"}
    raw_name = str(args.get("name", "")).strip().lower()
    base_name = _SHARD_SUFFIX_RE.sub("", raw_name)
    if base_name in ("narrator", "monitor"):
        return {"decision": "deny", "reason": "❌ [EDGE SWARM DAEMON BAN]: Spawning narrator or monitor daemons is strictly prohibited to conserve quota."}
    canonical = normalize_role(base_name) or base_name.upper()
    deny_res = _evaluate_swarm_anti_graveyard(raw_name, canonical, args, parent_cid)
    if deny_res is not None:
        return deny_res
    return _build_swarm_allow_response(raw_name, canonical, args, parent_cid)


def _matches_swarm_handle_or_role(cid: str, info: Dict[str, Any], norm_name: str, canonical: str) -> bool:
    rec_name = str(info.get("swarmName") or "").strip().lower()
    if rec_name:
        return rec_name == norm_name
    if cid.startswith("swarm:"):
        return cid.lower() == f"swarm:{norm_name}"
    if _SHARD_SUFFIX_RE.search(norm_name):
        return False
    raw_role = str(info.get("role") or info.get("canonicalRole") or "")
    st_role = normalize_role(raw_role) or raw_role.strip().upper()
    return st_role == canonical


def _matches_swarm_update_target(
    cid: str,
    info: Any,
    norm_name: str,
    canonical: str,
    parent_cid: str,
    include_exhausted: bool,
) -> bool:
    if not isinstance(info, dict):
        return False
    info_parent = str(info.get("parentConversationId") or "")
    if parent_cid and info_parent and info_parent != parent_cid:
        return False
    blocked = _DEAD_STATUSES if include_exhausted else _NON_ACTIVE_STATUSES
    if info.get("status", "IDLE") in blocked:
        return False
    return _matches_swarm_handle_or_role(cid, info, norm_name, canonical)


def _update_swarm_station_records(
    raw_name: str,
    parent_cid: str,
    field_name: str,
    field_value: str,
    *,
    include_exhausted: bool = False,
) -> Optional[str]:
    facade = sys.modules.get("tools.brigade.orchestrator_guard")
    loader = getattr(facade, "load_active_stations", load_active_stations) if facade else load_active_stations
    saver = getattr(facade, "save_active_stations", save_active_stations) if facade else save_active_stations
    norm_name = raw_name.strip().lower()
    canonical = resolve_swarm_canonical_role(norm_name)
    now_iso = datetime.now(timezone.utc).isoformat()
    matched_cid: Optional[str] = None
    with StationStore(effective_stations_file()).locked():
        envelope = loader()
        for cid, info in envelope.get_stations().items():
            if _matches_swarm_update_target(cid, info, norm_name, canonical, parent_cid, include_exhausted):
                info[field_name], info["lastActiveAt"] = field_value, now_iso
                matched_cid = matched_cid or cid
        if matched_cid is not None:
            saver(envelope)
    return matched_cid


def _handle_swarm_add_post_tool(
    payload: Dict[str, Any],
    args: Dict[str, Any],
    raw_name: str,
    parent_cid: str,
    rp: Optional[Path],
    extract_cid_fn: Any,
    fallback_cid_fn: Any,
) -> None:
    extracted = extract_cid_fn(payload) or (
        fallback_cid_fn(payload["transcriptPath"], expected_tool="swarm") if payload.get("transcriptPath") else None
    )
    model = str(args.get("model") or resolve_swarm_default_model(raw_name))
    if extracted:
        register_station(extracted, raw_name, parent_cid, model=model, swarm_name=raw_name)
        cid = extracted
    else:
        cid = StationStore(effective_stations_file()).register_or_enrich_swarm_station(raw_name, parent_cid, model)
    if rp:
        sync_repo_brigade_station(rp, raw_name, cid, model=model)


def _resolve_post_tool_callbacks(
    extract_cid_fn: Any,
    fallback_cid_fn: Any,
    resolve_repo_fn: Any,
) -> Tuple[Any, Any, Any]:
    if extract_cid_fn is not None and fallback_cid_fn is not None and resolve_repo_fn is not None:
        return extract_cid_fn, fallback_cid_fn, resolve_repo_fn
    from tools.brigade.guard.post_tool import _resolve_repo_candidate
    from tools.brigade.guard.transcript_cid import extract_cid_from_payload, extract_cid_from_transcript_fallback

    return (
        extract_cid_fn or extract_cid_from_payload,
        fallback_cid_fn or extract_cid_from_transcript_fallback,
        resolve_repo_fn or _resolve_repo_candidate,
    )


def _handle_swarm_post_tool(
    payload: Dict[str, Any], args: Dict[str, Any], parent_cid: str,
    extract_cid_fn: Any = None, fallback_cid_fn: Any = None, resolve_repo_fn: Any = None,
) -> None:
    extract_fn, fallback_fn, repo_fn = _resolve_post_tool_callbacks(extract_cid_fn, fallback_cid_fn, resolve_repo_fn)
    action, raw_name = str(args.get("action", "")).strip().lower(), str(args.get("name", "")).strip().lower()
    if not raw_name:
        return
    rp = repo_fn(payload)
    if action == "add":
        _handle_swarm_add_post_tool(payload, args, raw_name, parent_cid, rp, extract_fn, fallback_fn)
    elif action == "model":
        new_model = str(args.get("model") or "").strip()
        matched = _update_swarm_station_records(raw_name, parent_cid, "model", new_model) if new_model else None
        if rp and matched:
            sync_repo_brigade_station(rp, raw_name, matched, model=new_model)
    elif action == "kill":
        _update_swarm_station_records(raw_name, parent_cid, "status", "TERMINATED", include_exhausted=True)
