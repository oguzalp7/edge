"""Pre-tool Bloated-Elephant heat guard for post_message and send_message (stdlib-only)."""

from datetime import datetime, timezone
import os
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from tools.brigade.guard.heat_policy import classify_heat_zone
from tools.brigade.guard.hook_state import (
    clear_message_warnings,
    consume_yellow_message_warnings,
    resolve_hook_state_path,
)
from tools.brigade.guard.role_detection import PERSISTENT_ELEPHANT_ROLES, normalize_role
from tools.brigade.guard.station_candidates import _live_heat, is_auxiliary_tool_agent
from tools.brigade.guard.station_store import StationStore, effective_stations_file
from tools.brigade.guard.transcript_scanner import TranscriptStationScanner

SWARM_STALE_TTL_SECONDS: int = 3600

_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_.-])@([a-z0-9_-]+)(?![A-Za-z0-9_/-])", re.IGNORECASE)
_SHARD_SUFFIX_RE = re.compile(r"-\d+$")
_SYSTEM_HANDLES = frozenset({"all", "coordinator", "orchestrator"})
_DEAD_STATUSES = frozenset({"TERMINATED", "ROTATED", "STALE"})


def _resolve_stale_ttl_seconds() -> int:
    raw = os.environ.get("EDGE_SWARM_STALE_TTL_SECONDS", "").strip()
    if not raw:
        return SWARM_STALE_TTL_SECONDS
    try:
        parsed = int(raw)
        return parsed if parsed > 0 else SWARM_STALE_TTL_SECONDS
    except ValueError:
        return SWARM_STALE_TTL_SECONDS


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


def _extract_unique_mentions(text: str) -> List[str]:
    seen: Set[str] = set()
    handles: List[str] = []
    for match in _MENTION_RE.finditer(text):
        handle = match.group(1).strip().lower()
        if handle and handle not in seen:
            seen.add(handle)
            handles.append(handle)
    return handles


def _caller_excluded_handles(caller_rec: Dict[str, Any], caller_role: str) -> Set[str]:
    excluded: Set[str] = set(_SYSTEM_HANDLES)
    own_swarm = str(caller_rec.get("swarmName") or "").strip().lower()
    if own_swarm:
        excluded.add(own_swarm)
    for raw in (caller_rec.get("canonicalRole"), caller_rec.get("role"), caller_role):
        text = str(raw or "").strip()
        if not text:
            continue
        canonical = normalize_role(text) or text.upper()
        excluded.add(canonical.lower())
    return excluded


def _canonical_record_role(info: Dict[str, Any]) -> str:
    raw = str(info.get("canonicalRole") or info.get("role") or "")
    return normalize_role(raw) or raw.strip().upper()


def _record_matches_handle(cid: str, info: Dict[str, Any], handle: str, canonical: str) -> bool:
    rec_swarm = str(info.get("swarmName") or "").strip().lower()
    if rec_swarm:
        return rec_swarm == handle
    if cid.startswith("swarm:"):
        return cid.lower() == f"swarm:{handle}"
    if _SHARD_SUFFIX_RE.search(handle):
        return False
    return canonical.lower() == handle


def _recency_key(item: Tuple[str, Dict[str, Any]]) -> str:
    return str(item[1].get("lastActiveAt") or item[1].get("registeredAt") or "")


def _is_eligible_elephant_target(
    cid: str,
    info: Any,
    caller_cid: str,
    scope_parent_cid: str,
    now: datetime,
    ttl_seconds: int,
) -> Optional[str]:
    if cid == caller_cid or not isinstance(info, dict):
        return None
    if info.get("status", "IDLE") in _DEAD_STATUSES:
        return None
    if _is_record_stale(info, now, ttl_seconds):
        return None
    info_parent = str(info.get("parentConversationId") or "")
    if scope_parent_cid and info_parent != scope_parent_cid:
        return None
    canonical = _canonical_record_role(info)
    return canonical if canonical in PERSISTENT_ELEPHANT_ROLES else None


def _resolve_handle_target(
    stations: Dict[str, Any],
    handle: str,
    caller_cid: str,
    scope_parent_cid: str,
    now: datetime,
    ttl_seconds: int,
) -> Optional[Tuple[str, str, str, Dict[str, Any]]]:
    active: List[Tuple[str, Dict[str, Any]]] = []
    exhausted: List[Tuple[str, Dict[str, Any]]] = []
    for cid, info in stations.items():
        canonical = _is_eligible_elephant_target(cid, info, caller_cid, scope_parent_cid, now, ttl_seconds)
        if canonical is None or not _record_matches_handle(cid, info, handle, canonical):
            continue
        bucket = exhausted if info.get("status") == "EXHAUSTED" else active
        bucket.append((cid, info))
    pool = active if active else exhausted
    if not pool:
        return None
    chosen_cid, chosen_info = max(pool, key=_recency_key)
    chosen_role = _canonical_record_role(chosen_info)
    return chosen_cid, _resolve_swarm_handle(chosen_cid, chosen_info, chosen_role), chosen_role, chosen_info


def _resolve_post_message_targets(
    stations: Dict[str, Any],
    args: Dict[str, Any],
    caller_rec: Dict[str, Any],
    caller_role: str,
    caller_cid: str,
    scope_parent_cid: str,
    now: datetime,
    ttl_seconds: int,
) -> List[Tuple[str, str, str, Dict[str, Any]]]:
    text = str(args.get("text") or args.get("message") or "")
    excluded = _caller_excluded_handles(caller_rec, caller_role)
    seen_cids: Set[str] = set()
    targets: List[Tuple[str, str, str, Dict[str, Any]]] = []
    for handle in _extract_unique_mentions(text):
        if handle in excluded:
            continue
        resolved = _resolve_handle_target(stations, handle, caller_cid, scope_parent_cid, now, ttl_seconds)
        if resolved is not None and resolved[0] not in seen_cids:
            seen_cids.add(resolved[0])
            targets.append(resolved)
    return targets


def _resolve_send_message_targets(
    stations: Dict[str, Any],
    args: Dict[str, Any],
    caller_cid: str,
    now: datetime,
    ttl_seconds: int,
) -> List[Tuple[str, str, str, Dict[str, Any]]]:
    target_cid = str(args.get("Recipient") or args.get("recipient") or "").strip()
    if not target_cid or target_cid == caller_cid or is_auxiliary_tool_agent(target_cid):
        return []
    info = stations.get(target_cid)
    canonical = _is_eligible_elephant_target(target_cid, info, caller_cid, "", now, ttl_seconds)
    if canonical is None or not isinstance(info, dict):
        return []
    return [(target_cid, _resolve_swarm_handle(target_cid, info, canonical), canonical, info)]


def _evaluate_targets_heat(
    scanner: TranscriptStationScanner,
    targets: List[Tuple[str, str, str, Dict[str, Any]]],
) -> Tuple[List[Tuple[str, str, str, int]], List[Tuple[str, str, str, int]], List[str]]:
    red_list: List[Tuple[str, str, str, int]] = []
    yellow_list: List[Tuple[str, str, str, int]] = []
    green_cids: List[str] = []
    for tcid, handle, canonical, info in targets:
        heat = info.get("tokenHeat") if isinstance(info.get("tokenHeat"), dict) else {}
        stored_tok = int(heat.get("tokens") or 0)
        stored_zone = str(heat.get("heatZone") or heat.get("heat_zone") or "GREEN")
        tok, zone = _live_heat(
            scanner, tcid, stored_tok, stored_zone,
            transcript_path=info.get("transcriptPath"), role=canonical,
        )
        eff_zone = classify_heat_zone(tok, role=canonical) if tok > 0 else zone
        if info.get("status") == "EXHAUSTED" or eff_zone == "RED":
            red_list.append((tcid, handle, canonical, tok))
        elif eff_zone == "YELLOW":
            yellow_list.append((tcid, handle, canonical, tok))
        else:
            green_cids.append(tcid)
    return red_list, yellow_list, green_cids


def _format_red_deny_reason(
    red_targets: List[Tuple[str, str, str, int]],
    tool_name: str,
    is_peer_caller: bool,
) -> str:
    summary = ", ".join(f"@{h} ({tok:,} tokens, RED)" for _, h, _, tok in red_targets)
    if is_peer_caller:
        handles = " ".join(f"@{h}" for _, h, _, _ in red_targets)
        guidance = (
            f'Ask @coordinator to rotate the saturated station(s) via '
            f'`post_message(text="@coordinator Rotate {handles} — context reached RED zone")`.'
        )
    elif tool_name == "post_message":
        first_h = red_targets[0][1]
        guidance = (
            f'Rotate saturated station(s) via `swarm(action="kill", name="{first_h}")` '
            f'and `swarm(action="add", name="{first_h}", ...)` before assigning new work.'
        )
    else:
        guidance = (
            "Rotate saturated station(s) by spawning a fresh worker via `invoke_subagent` "
            "(or `swarm kill` + `swarm add`) before sending new work."
        )
    return f"❌ [EDGE BLOATED-ELEPHANT GUARD — RED]: Target Elephant station(s) {summary} are saturated and marked EXHAUSTED. {guidance}"


def _format_yellow_advisory_reason(yellow_targets: List[Tuple[str, str, str, int]]) -> str:
    summary = ", ".join(f"@{h} ({tok:,} tokens, YELLOW)" for _, h, _, tok in yellow_targets)
    return (
        f"⚠️ [EDGE HEAT ADVISORY — YELLOW]: Target station(s) {summary} are approaching saturation. "
        "Finish current work and plan for cold rotation soon."
    )


def _apply_message_heat_decision(
    store: StationStore,
    state_path: Any,
    red_targets: List[Tuple[str, str, str, int]],
    yellow_targets: List[Tuple[str, str, str, int]],
    tool_name: str,
    is_peer_caller: bool,
) -> Dict[str, Any]:
    if red_targets:
        store.mark_many_exhausted([t[0] for t in red_targets])
        return {"decision": "deny", "reason": _format_red_deny_reason(red_targets, tool_name, is_peer_caller)}
    if yellow_targets:
        fresh_cids = set(consume_yellow_message_warnings(state_path, [t[0] for t in yellow_targets]))
        advised = [t for t in yellow_targets if t[0] in fresh_cids]
        if advised:
            return {"decision": "allow", "reason": _format_yellow_advisory_reason(advised)}
    return {"decision": "allow"}


def _handle_message_heat_guard(
    tool_name: str,
    args: Dict[str, Any],
    caller_role: str,
    caller_cid: str,
    payload: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Enforce Bloated-Elephant heat limits on post_message and send_message dispatches."""
    st_file = effective_stations_file()
    store = StationStore(st_file)
    stations = store.load().get_stations()
    raw_caller = stations.get(caller_cid)
    caller_rec = raw_caller if isinstance(raw_caller, dict) else {}
    scope_parent_cid = str(caller_rec.get("parentConversationId") or "") or caller_cid
    norm_caller = normalize_role(caller_role) or caller_role.strip().upper()
    is_peer_caller = bool(caller_rec.get("parentConversationId")) and norm_caller != "ORCHESTRATOR"

    now = datetime.now(timezone.utc)
    ttl_seconds = _resolve_stale_ttl_seconds()
    targets = (
        _resolve_post_message_targets(stations, args, caller_rec, caller_role, caller_cid, scope_parent_cid, now, ttl_seconds)
        if tool_name == "post_message"
        else _resolve_send_message_targets(stations, args, caller_cid, now, ttl_seconds)
    )
    if not targets:
        return {"decision": "allow"}

    scanner = TranscriptStationScanner(st_file.parent / "brain")
    red_targets, yellow_targets, green_cids = _evaluate_targets_heat(scanner, targets)
    state_path = resolve_hook_state_path(payload or {}, caller_cid)
    clear_message_warnings(state_path, green_cids)
    return _apply_message_heat_decision(store, state_path, red_targets, yellow_targets, tool_name, is_peer_caller)
