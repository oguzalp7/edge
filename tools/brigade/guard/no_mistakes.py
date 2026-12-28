"""Headless no-mistakes worker exemption detector (stdlib-only)."""

import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

_NO_MISTAKES_ENV_VARS: Tuple[str, ...] = ("NO_MISTAKES", "NO_MISTAKES_RUN", "NO_MISTAKES_STEP")
_NO_MISTAKES_MARKERS: Tuple[str, ...] = ("no-mistakes", "pipeline-attestation", "return json only", "## what changed", "scenariocontract")


def _find_marker_in_text(text: str) -> Optional[str]:
    low = text.lower()
    return next((m for m in _NO_MISTAKES_MARKERS if m in low), None)


def _check_no_mistakes_env() -> Optional[str]:
    for key in _NO_MISTAKES_ENV_VARS:
        val = str(os.environ.get(key, "")).strip().lower()
        if val and val not in ("0", "false", "no"):
            return f"env:{key}"
    return None


def _check_no_mistakes_payload_text(payload: Dict[str, Any]) -> Optional[str]:
    parts: List[str] = [str(payload[k]) for k in ("prompt", "userMessage", "message") if payload.get(k)]
    if not parts:
        return None
    marker = _find_marker_in_text("\n".join(parts))
    return f"payload:{marker}" if marker else None


def _is_prompt_transcript_step(obj: Dict[str, Any]) -> bool:
    return obj.get("source") in ("USER_EXPLICIT", "SYSTEM") or obj.get("type") in (
        "USER_INPUT",
        "SYSTEM_MESSAGE",
    )


def _extract_prompt_step_content(line: str) -> Optional[str]:
    stripped = line.strip()
    if not stripped:
        return None
    try:
        obj = json.loads(stripped)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(obj, dict) or not _is_prompt_transcript_step(obj):
        return None
    return str(obj.get("content") or "")


def _scan_transcript_head_for_marker(t_path: Path) -> Optional[str]:
    with open(t_path, "r", encoding="utf-8-sig", errors="ignore") as f:
        for idx, line in enumerate(f):
            if idx >= 25:
                break
            content = _extract_prompt_step_content(line)
            if not content:
                continue
            marker = _find_marker_in_text(content)
            if marker:
                return f"transcript:{marker}"
    return None


def _check_no_mistakes_transcript(payload: Dict[str, Any]) -> Optional[str]:
    t_path_raw = payload.get("transcriptPath")
    if not t_path_raw:
        return None
    facade = sys.modules.get("tools.brigade.orchestrator_guard")
    resolver = getattr(facade, "to_wsl_path", None) if facade else None
    if resolver is None:
        from tools.brigade.guard.tool_args import to_wsl_path as resolver
    t_path = resolver(str(t_path_raw))
    if not t_path or not t_path.is_file():
        return None
    try:
        return _scan_transcript_head_for_marker(t_path)
    except (OSError, UnicodeError):
        return None


def _safe_cid_filename(cid: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", cid).strip("_")


def _has_session_marker(cid: str) -> bool:
    safe_cid = _safe_cid_filename(cid)
    if not safe_cid:
        return False
    from tools.common.env import get_active_sessions_dir

    return (get_active_sessions_dir() / f"{safe_cid}.json").is_file()


def _get_active_stations_path() -> Path:
    facade = sys.modules.get("tools.brigade.orchestrator_guard")
    if facade is not None and "ACTIVE_STATIONS_FILE" in facade.__dict__:
        return Path(facade.__dict__["ACTIVE_STATIONS_FILE"])
    from tools.common.env import get_active_stations_path

    return get_active_stations_path()


def _is_registered_station(cid: str) -> bool:
    stations_path = _get_active_stations_path()
    if not stations_path.is_file():
        return False
    try:
        data = json.loads(stations_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    stations = data.get("stations")
    if isinstance(stations, dict):
        return cid in stations
    return cid in data and cid not in ("version", "initializedAt", "sessions", "stations")


def _is_armed_session(payload: Dict[str, Any]) -> bool:
    cid = str(payload.get("conversationId") or "").strip()
    if not cid:
        return False
    return _has_session_marker(cid) or _is_registered_station(cid)


def is_no_mistakes_invocation(payload: Dict[str, Any]) -> Tuple[bool, str]:
    """Detect headless no-mistakes worker invocations via env, payload, or transcript."""
    env_hit = _check_no_mistakes_env()
    if env_hit:
        return True, env_hit
    if not isinstance(payload, dict):
        return False, ""
    if _is_armed_session(payload):
        return False, ""
    hit = _check_no_mistakes_payload_text(payload) or _check_no_mistakes_transcript(payload)
    return (True, hit) if hit else (False, "")
