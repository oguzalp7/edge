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


def _unquote_toon_value(val: str) -> str:
    stripped = val.strip()
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in ('"', "'"):
        return stripped[1:-1]
    return stripped


def _parse_toon_session(raw: str) -> Optional[Dict[str, str]]:
    """Extract indented key: value pairs from a top-level `session:` TOON block."""
    in_section = False
    fields: Dict[str, str] = {}
    for line in raw.splitlines():
        if not in_section:
            if not line.startswith((" ", "\t")) and line.strip() == "session:":
                in_section = True
            continue
        if not line.strip():
            continue
        if not line.startswith((" ", "\t")):
            break
        stripped = line.strip()
        if ":" in stripped:
            key, val = stripped.split(":", 1)
            fields[key.strip()] = _unquote_toon_value(val)
    return fields if in_section else None


def _append_toon_tunnel_block(
    out: str,
    res: _tunnel.TunnelResult,
    fallback_local_url: str,
) -> str:
    """Preserve original TOON stdout verbatim and append a top-level `tunnel:` block."""
    lines: List[str] = [
        "tunnel:",
        f"  local_url: {res.local_url or fallback_local_url}",
    ]
    if res.tunnel_status == "active" and res.public_url:
        label = res.public_preview_label or _tunnel.PUBLIC_PREVIEW_LABEL
        lines.append(f"  public_url: {res.public_url}")
        lines.append(f'  public_preview_label: "{label}"')
    lines.append(f"  tunnel_status: {res.tunnel_status}")
    if res.warning:
        lines.append(f"  tunnel_warning: {res.warning}")
    prefix = "" if out.endswith("\n") else "\n"
    return out + prefix + "\n".join(lines) + "\n"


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


def _extract_json_serve_fields(
    data: Dict[str, Any],
    html_file: Optional[str],
) -> Tuple[str, str]:
    session = data.get("session") if isinstance(data.get("session"), dict) else data
    local_url = str(session.get("url") or data.get("local_url") or "")
    raw_file = str(session.get("file") or html_file or "")
    return local_url, raw_file


def _extract_serve_session_fields(
    out: str,
    html_file: Optional[str],
) -> Optional[Tuple[Optional[Dict[str, Any]], str, int, str, str]]:
    """Extract (json_data_or_none, local_url, port, session_key, file_path) from JSON or TOON."""
    data = _safe_json_dict(out)
    if data is not None:
        local_url, raw_file = _extract_json_serve_fields(data, html_file)
    else:
        toon_session = _parse_toon_session(out)
        if toon_session is None:
            return None
        local_url = toon_session.get("url", "")
        raw_file = toon_session.get("file") or html_file or ""
    port, session_key = _parse_session_url(local_url)
    if port is None or not session_key:
        return None
    return data, local_url, port, session_key, _normalize_session_file(raw_file)


def handle_serve_tunnel(
    out: str,
    html_file: Optional[str],
    tunnel_enabled: bool,
) -> str:
    """Attach local_url, tunnel_status, and [PUBLIC PREVIEW] public_url on serve."""
    extracted = _extract_serve_session_fields(out, html_file)
    if extracted is None:
        return out
    data, local_url, port, session_key, file_path = extracted
    res = _tunnel.ensure_tunnel_for_session(
        port=port,
        session_key=session_key,
        file_path=file_path,
        local_url=local_url,
        tunnel_enabled=tunnel_enabled,
    )
    if data is not None:
        return _enrich_serve_payload(data, res, local_url)
    return _append_toon_tunnel_block(out, res, local_url)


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


def _is_toon_poll_ended(session: Dict[str, str]) -> bool:
    ended_val = session.get("session_ended", "").strip().lower()
    status_val = session.get("status", "").strip().lower()
    return ended_val == "true" or status_val == "ended"


def _extract_json_ended_poll_fields(
    data: Dict[str, Any],
    html_file: Optional[str],
) -> Optional[Tuple[str, str]]:
    session = data.get("session") if isinstance(data.get("session"), dict) else data
    if not _is_poll_ended(data, session):
        return None
    url = str(session.get("url") or data.get("local_url") or "")
    raw_file = str(session.get("file") or html_file or "")
    return url, raw_file


def _extract_ended_poll_fields(
    out: str,
    html_file: Optional[str],
) -> Optional[Tuple[Optional[int], Optional[str], str]]:
    """Return (port, session_key, file_path) if JSON or TOON poll output indicates session end."""
    data = _safe_json_dict(out)
    if data is not None:
        json_fields = _extract_json_ended_poll_fields(data, html_file)
        if json_fields is None:
            return None
        url, raw_file = json_fields
    else:
        toon_session = _parse_toon_session(out)
        if toon_session is None or not _is_toon_poll_ended(toon_session):
            return None
        url = toon_session.get("url", "")
        raw_file = toon_session.get("file") or html_file or ""
    port, session_key = _parse_session_url(url)
    return port, session_key, _normalize_session_file(raw_file)


def handle_poll_tunnel(out: str, html_file: Optional[str]) -> str:
    """Release tunnel session ref when poll reports session_ended or status=ended."""
    extracted = _extract_ended_poll_fields(out, html_file)
    if extracted is None:
        return out
    port, session_key, file_path = extracted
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
