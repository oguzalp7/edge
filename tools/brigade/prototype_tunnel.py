#!/usr/bin/env python3
"""
Tunnel lifecycle and status enrichment helpers for Lavish prototype bridge.
@intent Enrich serve/poll/stop/status outputs with ref-counted quick tunnel state
@concepts cross-os-visual-bridge, atomic-state-store, managed-lavish-tunnel
@invariants [INV-BRIGADE-MANAGED-TUNNEL]
"""

import json
import os
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from tools.brigade import tunnel as _tunnel
from tools.brigade import tunnel_registry
from tools.common.env import load_machine_config
from tools.common.paths import to_wsl_path


def _normalize_session_file(raw_path: str) -> str:
    return to_wsl_path(raw_path) if raw_path else ""


def resolve_tunnel_enabled(
    tunnel_override: Optional[bool],
    auto_tunnel: Optional[bool] = None,
) -> bool:
    """Resolve effective quick tunnel policy from CLI override or MachineConfig."""
    if tunnel_override is not None:
        return bool(tunnel_override)
    if auto_tunnel is not None:
        return bool(auto_tunnel)
    return bool(load_machine_config().auto_tunnel)


def _parse_session_url(url: str) -> Tuple[Optional[int], Optional[str]]:
    if not url:
        return None, None
    parsed = urlsplit(url)
    port = parsed.port
    parts = [seg for seg in parsed.path.split("/") if seg]
    session_key: Optional[str] = None
    if len(parts) >= 2 and parts[0] == "session":
        session_key = parts[1]
    return port, session_key


def _safe_json_dict(raw: str) -> Optional[Dict[str, Any]]:
    try:
        parsed = json.loads(raw)
    except Exception:
        return None
    return parsed if isinstance(parsed, dict) else None


def _enrich_serve_payload(
    data: Dict[str, Any],
    res: _tunnel.TunnelResult,
    fallback_local_url: str,
) -> str:
    data["local_url"] = res.local_url or fallback_local_url
    data["tunnel_status"] = res.tunnel_status
    if res.tunnel_status == "active" and res.public_url:
        data["public_url"] = res.public_url
        data["public_preview_label"] = res.public_preview_label or _tunnel.PUBLIC_PREVIEW_LABEL
    if res.warning:
        data["tunnel_warning"] = res.warning
    return json.dumps(data, indent=2)


def handle_serve_tunnel(
    out: str,
    html_file: Optional[str],
    tunnel_enabled: bool,
) -> str:
    """Attach local_url, tunnel_status, and [PUBLIC PREVIEW] public_url on serve."""
    data = _safe_json_dict(out)
    if data is None:
        return out
    session = data.get("session") if isinstance(data.get("session"), dict) else data
    local_url = str(session.get("url") or data.get("local_url") or "")
    port, session_key = _parse_session_url(local_url)
    if port is None or not session_key:
        return out
    file_path = _normalize_session_file(str(session.get("file") or html_file or ""))
    res = _tunnel.ensure_tunnel_for_session(
        port=port,
        session_key=session_key,
        file_path=file_path,
        local_url=local_url,
        tunnel_enabled=tunnel_enabled,
    )
    return _enrich_serve_payload(data, res, local_url)


def post_process_prototype_output(
    action: str,
    rc: int,
    out: str,
    html_file: Optional[str],
    tunnel_override: Optional[bool],
) -> str:
    """Apply S2 tunnel lifecycle hooks after lavish-axi subprocess execution."""
    if rc == 0 and action == "serve":
        return handle_serve_tunnel(out, html_file, resolve_tunnel_enabled(tunnel_override))
    if rc == 0 and action == "poll":
        return handle_poll_tunnel(out, html_file)
    if action == "stop":
        handle_stop_tunnel()
    return out


def _is_poll_ended(data: Dict[str, Any], session: Dict[str, Any]) -> bool:
    return (
        session.get("session_ended") is True
        or data.get("session_ended") is True
        or session.get("status") == "ended"
        or data.get("status") == "ended"
    )


def handle_poll_tunnel(out: str, html_file: Optional[str]) -> str:
    """Release tunnel session ref when poll reports session_ended or status=ended."""
    data = _safe_json_dict(out)
    if data is None:
        return out
    session = data.get("session") if isinstance(data.get("session"), dict) else data
    if not _is_poll_ended(data, session):
        return out
    url = str(session.get("url") or data.get("local_url") or "")
    port, session_key = _parse_session_url(url)
    file_path = _normalize_session_file(str(session.get("file") or html_file or ""))
    try:
        _tunnel.release_tunnel_session(
            port=port,
            session_key=session_key,
            file_path=file_path or None,
        )
    except Exception:
        pass
    return out


def handle_stop_tunnel() -> None:
    """Tear down tunnel for LAVISH_AXI_PORT or default 4387."""
    raw_port = os.environ.get("LAVISH_AXI_PORT", "4387").strip()
    try:
        port = int(raw_port) if raw_port else 4387
    except ValueError:
        port = 4387
    try:
        _tunnel.stop_tunnel_for_port(port)
    except Exception:
        pass


def _find_entry_for_session(
    entries: Dict[str, tunnel_registry.TunnelEntry],
    sid: str,
    file_path: str,
) -> Optional[tunnel_registry.TunnelEntry]:
    for entry in entries.values():
        if sid and sid in entry.sessions:
            return entry
    norm_file = _normalize_session_file(file_path)
    if norm_file:
        for entry in entries.values():
            if any(_normalize_session_file(val) == norm_file for val in entry.sessions.values()):
                return entry
    return None


def enrich_status_sessions(sessions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Reap dead tunnel entries and attach optional tunnel metadata to active sessions."""
    def _reap_and_copy(
        entries: Dict[str, tunnel_registry.TunnelEntry],
    ) -> Dict[str, tunnel_registry.TunnelEntry]:
        tunnel_registry.reap_dead_entries(
            entries,
            pid_checker=tunnel_registry.is_pid_alive,
            health_checker=tunnel_registry.check_proxy_health,
        )
        return dict(entries)

    try:
        live_entries = tunnel_registry.locked_update(_reap_and_copy)
    except Exception:
        live_entries = {}

    for item in sessions:
        if item.get("status") == "ended":
            continue
        sid = str(item.get("id") or "")
        file_path = str(item.get("file") or "")
        entry = _find_entry_for_session(live_entries, sid, file_path)
        if entry is not None and sid:
            item["tunnel"] = {
                "public_url": f"{entry.public_base_url.rstrip('/')}/session/{sid}",
                "public_base_url": entry.public_base_url,
                "public_preview_label": _tunnel.PUBLIC_PREVIEW_LABEL,
                "tunnel_status": "active",
            }
    return sessions
