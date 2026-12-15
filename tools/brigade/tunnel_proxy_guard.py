#!/usr/bin/env python3
"""
Security guard, header rewriter, and target-liveness watchdog for loopback tunnel proxy.
@intent Enforce one-shot host locking, origin/host validation, and upstream header rewriting
@concepts cross-os-visual-bridge, atomic-state-store, managed-lavish-tunnel
@invariants [INV-BRIGADE-MANAGED-TUNNEL]
"""

import asyncio
from dataclasses import dataclass
import hmac
import inspect
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

MAX_HEADER_BYTES = 65536
MAX_BODY_BYTES = 10 * 1024 * 1024

_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})
_STRIPPED_HEADERS = frozenset({"host", "origin", "referer", "connection", "proxy-connection"})


@dataclass
class ProxyGuardState:
    """Mutable security state for a single TunnelLoopbackProxy instance."""

    control_token: str
    allowed_host: Optional[str] = None
    target_port: int = 4387
    cloudflared_pid: Optional[int] = None


def extract_hostname(host_header: str) -> str:
    """Extract lowercase hostname without port from an HTTP Host header."""
    cleaned = (host_header or "").strip().lower()
    if not cleaned:
        return ""
    if cleaned.startswith("["):
        end = cleaned.find("]")
        return cleaned[: end + 1] if end != -1 else cleaned
    return cleaned.split(":", 1)[0]


def is_local_host(host_header: str) -> bool:
    """Return True when Host header targets loopback."""
    return extract_hostname(host_header) in _LOCAL_HOSTS


def _is_valid_allowed_host(host: str) -> bool:
    if not host or "*" in host:
        return False
    return not any(ch in host for ch in (" ", "\t", "/", ":", "@"))


def lock_host(
    state: ProxyGuardState,
    token: str,
    allowed_host: str,
    cloudflared_pid: Optional[int] = None,
) -> Tuple[int, Dict[str, Any]]:
    """Perform one-shot allowed_host locking authenticated by control_token."""
    if not hmac.compare_digest(token or "", state.control_token):
        return 403, {"error": "forbidden"}
    if state.allowed_host is not None:
        return 409, {"error": "already_locked"}
    normalized = (allowed_host or "").strip().lower()
    if not _is_valid_allowed_host(normalized):
        return 400, {"error": "invalid_allowed_host"}
    state.allowed_host = normalized
    if cloudflared_pid is not None:
        state.cloudflared_pid = int(cloudflared_pid)
    return 200, {"ok": True, "allowed_host": state.allowed_host}


def _validate_origin_and_referer(
    headers: Dict[str, str], allowed_host: str
) -> Optional[Tuple[int, str]]:
    expected_origin = f"https://{allowed_host}"
    origin = headers.get("origin", "").strip()
    if origin and origin.lower() != expected_origin:
        return 403, "Forbidden origin"
    referer = headers.get("referer", "").strip()
    if referer:
        parsed = urlsplit(referer)
        ref_host = (parsed.hostname or "").lower()
        if parsed.scheme.lower() != "https" or ref_host != allowed_host:
            return 403, "Forbidden referer"
    return None


def validate_proxy_request(
    state: ProxyGuardState,
    method: str,
    path: str,
    headers: Dict[str, str],
) -> Optional[Tuple[int, str]]:
    """Validate inbound request against host lock, origin/referer, and upgrade rules."""
    del method, path
    lower_headers = {k.lower(): v for k, v in headers.items()}
    host_val = lower_headers.get("host", "")
    if is_local_host(host_val):
        return 403, "Local host restricted to control routes"
    if state.allowed_host is None:
        return 503, "Tunnel host not locked"
    if "websocket" in lower_headers.get("upgrade", "").lower():
        return 501, "WebSocket upgrade not supported"
    if extract_hostname(host_val) != state.allowed_host:
        return 403, "Forbidden host"
    return _validate_origin_and_referer(lower_headers, state.allowed_host)


def _rewrite_referer_value(raw_referer: str, target_origin: str) -> str:
    parsed = urlsplit(raw_referer)
    path = parsed.path or "/"
    query = f"?{parsed.query}" if parsed.query else ""
    frag = f"#{parsed.fragment}" if parsed.fragment else ""
    return f"{target_origin}{path}{query}{frag}"


def rewrite_upstream_headers(
    headers: List[Tuple[str, str]],
    target_port: int,
    is_sse: bool = False,
) -> List[Tuple[str, str]]:
    """Rewrite Host/Origin/Referer to local target, strip X-Forwarded-*, and set Connection."""
    target_host = f"127.0.0.1:{target_port}"
    target_origin = f"http://{target_host}"
    rewritten: List[Tuple[str, str]] = []
    has_origin = False
    referer_val: Optional[str] = None

    for key, val in headers:
        low = key.lower()
        if low.startswith("x-forwarded-") or low in _STRIPPED_HEADERS:
            if low == "origin":
                has_origin = True
            elif low == "referer":
                referer_val = val
            continue
        rewritten.append((key, val))

    rewritten.append(("Host", target_host))
    if has_origin:
        rewritten.append(("Origin", target_origin))
    if referer_val is not None:
        rewritten.append(("Referer", _rewrite_referer_value(referer_val, target_origin)))
    rewritten.append(("Connection", "keep-alive" if is_sse else "close"))
    return rewritten


async def _sleep_or_stop(interval: float, stop_event: Optional[asyncio.Event]) -> bool:
    if stop_event is None:
        await asyncio.sleep(interval)
        return False
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=interval)
        return True
    except asyncio.TimeoutError:
        return False


async def run_target_watchdog(
    target_port: int,
    is_target_alive: Callable[[int], Awaitable[bool]],
    on_target_dead: Callable[[], Any],
    interval: float = 2.0,
    failure_threshold: int = 2,
    stop_event: Optional[asyncio.Event] = None,
) -> bool:
    """Poll target_port liveness and trigger on_target_dead after consecutive failures."""
    failures = 0
    while stop_event is None or not stop_event.is_set():
        stopped = await _sleep_or_stop(interval, stop_event)
        if stopped:
            return False
        alive = await is_target_alive(target_port)
        if alive:
            failures = 0
            continue
        failures += 1
        if failures >= max(1, failure_threshold):
            outcome = on_target_dead()
            if inspect.isawaitable(outcome):
                await outcome
            return True
    return False
