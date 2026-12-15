#!/usr/bin/env python3
"""
Ref-counted Cloudflare Quick Tunnel lifecycle manager for Lavish prototype sessions.
@intent Manage cloudflared discovery, 429 retry backoff, loopback proxy wiring, and teardown
@concepts cross-os-visual-bridge, atomic-state-store, managed-lavish-tunnel
@invariants [INV-BRIGADE-MANAGED-TUNNEL]
"""

from dataclasses import dataclass
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import tempfile
import time
from typing import Callable, Optional, Tuple
from urllib.parse import urlsplit

from tools.brigade import tunnel_registry
from tools.brigade.tunnel_proxy import build_proxy_argv

PUBLIC_PREVIEW_LABEL = "[PUBLIC PREVIEW]"

_TRYCLOUDFLARE_RE = re.compile(r"https://([a-z0-9-]+)\.trycloudflare\.com", re.IGNORECASE)
_BACKOFF_DELAYS = (3.5, 4.5)


class CloudflaredRateLimitError(RuntimeError):
    """Raised when Cloudflare Quick Tunnel API returns 429 Too Many Requests."""


@dataclass
class TunnelResult:
    """Outcome of ensure_tunnel_for_session for a Lavish prototype session."""

    tunnel_status: str
    local_url: str = ""
    public_url: Optional[str] = None
    public_preview_label: Optional[str] = None
    warning: Optional[str] = None
    port: Optional[int] = None
    proxy_port: Optional[int] = None


def resolve_cloudflared_binary(
    which_fn: Callable[[str], Optional[str]] = shutil.which,
    home_dir: Optional[Path] = None,
) -> Optional[str]:
    """Locate cloudflared on PATH or under ~/.local/bin/cloudflared[.exe]."""
    found = which_fn("cloudflared")
    if found:
        return found
    base = home_dir if home_dir is not None else Path.home()
    local_bin = base / ".local" / "bin"
    for name in ("cloudflared", "cloudflared.exe"):
        candidate = local_bin / name
        if candidate.is_file():
            return str(candidate)
    return None


def kill_process_tree(pid: int) -> None:
    """Terminate a process and its child tree across Windows and POSIX."""
    if pid <= 0:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            check=False,
        )
        return
    try:
        os.killpg(pid, signal.SIGTERM)
    except OSError:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


def start_proxy_process(target_port: int, control_token: str) -> Tuple[int, int]:
    """Spawn detached loopback proxy passing control_token via stdin pipe."""
    proc = subprocess.Popen(
        build_proxy_argv(target_port),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        start_new_session=(os.name != "nt"),
    )
    if proc.stdin is not None:
        proc.stdin.write(f"{control_token}\n")
        proc.stdin.flush()
        proc.stdin.close()
    raw_line = proc.stdout.readline().strip() if proc.stdout is not None else ""
    if not raw_line:
        kill_process_tree(proc.pid)
        raise RuntimeError("Loopback proxy failed to emit startup port")
    info = json.loads(raw_line)
    return int(proc.pid), int(info["proxy_port"])


def lock_proxy_host(
    proxy_port: int,
    control_token: str,
    allowed_host: str,
    cloudflared_pid: Optional[int] = None,
) -> bool:
    """Send one-shot POST /_edge_lock to bind allowed_host on the loopback proxy."""
    conn = http.client.HTTPConnection("127.0.0.1", proxy_port, timeout=3.0)
    try:
        payload = json.dumps(
            {"allowed_host": allowed_host, "cloudflared_pid": cloudflared_pid}
        ).encode("utf-8")
        headers = {
            "Host": f"127.0.0.1:{proxy_port}",
            "Content-Type": "application/json",
            "Content-Length": str(len(payload)),
            "X-Edge-Control-Token": control_token,
        }
        conn.request("POST", "/_edge_lock", body=payload, headers=headers)
        resp = conn.getresponse()
        resp.read()
        return resp.status == 200
    finally:
        conn.close()


def _read_stream_until_url(proc: object, deadline: float) -> Tuple[Optional[str], str]:
    stderr = getattr(proc, "stderr", None)
    collected: list[str] = []
    while time.monotonic() < deadline and stderr is not None:
        raw = stderr.readline()
        if not raw:
            break
        line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        collected.append(line)
        match = _TRYCLOUDFLARE_RE.search(line)
        if match:
            return f"https://{match.group(1).lower()}.trycloudflare.com", "".join(collected)
    return None, "".join(collected)


def _poll_log_until_url(proc: object, log_path: Path, deadline: float) -> Tuple[Optional[str], str]:
    offset = 0
    collected: list[str] = []
    while True:
        if log_path.exists():
            text = log_path.read_text(encoding="utf-8", errors="replace")
            if len(text) > offset:
                chunk = text[offset:]
                offset = len(text)
                collected.append(chunk)
                match = _TRYCLOUDFLARE_RE.search(chunk)
                if match:
                    return f"https://{match.group(1).lower()}.trycloudflare.com", "".join(collected)
        if getattr(proc, "poll")() is not None or time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    return None, "".join(collected)


def _raise_cloudflared_error(stderr_text: str) -> None:
    lowered = stderr_text.lower()
    if "429" in lowered or "too many requests" in lowered:
        raise CloudflaredRateLimitError("Cloudflare Quick Tunnel rate limited (429)")
    raise RuntimeError(f"cloudflared startup failed: {stderr_text.strip()[:200]}")


def spawn_cloudflared_process(
    binary: str,
    proxy_port: int,
    timeout: float = 15.0,
) -> Tuple[int, str]:
    """Spawn cloudflared quick tunnel targeting proxy_port and return (pid, base_url)."""
    log_fh = tempfile.NamedTemporaryFile(
        mode="w+", encoding="utf-8", prefix="edge-cloudflared-", suffix=".log", delete=False
    )
    log_path = Path(log_fh.name)
    try:
        proc = subprocess.Popen(
            [binary, "tunnel", "--url", f"http://127.0.0.1:{proxy_port}", "--no-autoupdate"],
            stdout=subprocess.DEVNULL,
            stderr=log_fh,
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=(os.name != "nt"),
        )
    finally:
        log_fh.close()

    deadline = time.monotonic() + max(0.1, timeout)
    if getattr(proc, "stderr", None) is not None:
        base_url, collected = _read_stream_until_url(proc, deadline)
    else:
        base_url, collected = _poll_log_until_url(proc, log_path, deadline)

    if base_url is not None:
        return int(proc.pid), base_url
    kill_process_tree(proc.pid)
    _raise_cloudflared_error(collected)
    raise RuntimeError("unreachable")


def _spawn_with_429_backoff(
    binary: str,
    proxy_port: int,
    startup_timeout: float,
    sleep_fn: Callable[[float], None],
) -> Tuple[int, str]:
    for attempt in range(3):
        try:
            return spawn_cloudflared_process(binary, proxy_port, timeout=startup_timeout)
        except CloudflaredRateLimitError:
            if attempt >= len(_BACKOFF_DELAYS):
                raise
            sleep_fn(_BACKOFF_DELAYS[attempt])
    raise CloudflaredRateLimitError("Cloudflare Quick Tunnel rate limited (429)")


def _build_session_public_url(public_base_url: str, session_key: str) -> str:
    return f"{public_base_url.rstrip('/')}/session/{session_key}"


def _active_result(entry: tunnel_registry.TunnelEntry, session_key: str, local_url: str) -> TunnelResult:
    return TunnelResult(
        tunnel_status="active",
        local_url=local_url,
        public_url=_build_session_public_url(entry.public_base_url, session_key),
        public_preview_label=PUBLIC_PREVIEW_LABEL,
        port=entry.port,
        proxy_port=entry.proxy_port,
    )


def _try_reuse_existing(
    port: int,
    session_key: str,
    file_path: str,
    registry_path: Optional[Path],
    lock_timeout: float,
) -> Optional[tunnel_registry.TunnelEntry]:
    def _mutator(entries: dict[str, tunnel_registry.TunnelEntry]) -> Optional[tunnel_registry.TunnelEntry]:
        tunnel_registry.reap_dead_entries(
            entries,
            pid_checker=tunnel_registry.is_pid_alive,
            health_checker=tunnel_registry.check_proxy_health,
        )
        existing = entries.get(str(port))
        if existing is None:
            return None
        return tunnel_registry.upsert_session(entries, existing, session_key, file_path)

    return tunnel_registry.locked_update(
        _mutator, registry_path=registry_path, lock_timeout=lock_timeout
    )


def _register_new_entry(
    entry: tunnel_registry.TunnelEntry,
    session_key: str,
    file_path: str,
    registry_path: Optional[Path],
    lock_timeout: float,
) -> tunnel_registry.TunnelEntry:
    def _mutator(entries: dict[str, tunnel_registry.TunnelEntry]) -> tunnel_registry.TunnelEntry:
        return tunnel_registry.upsert_session(entries, entry, session_key, file_path)

    return tunnel_registry.locked_update(
        _mutator, registry_path=registry_path, lock_timeout=lock_timeout
    )


def _cleanup_processes(*pids: Optional[int]) -> None:
    for pid in pids:
        if pid is not None and pid > 0:
            kill_process_tree(pid)


def ensure_tunnel_for_session(
    port: int,
    session_key: str,
    file_path: str = "",
    *,
    local_url: str = "",
    tunnel_enabled: bool = True,
    registry_path: Optional[Path] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    lock_timeout: float = 5.0,
    startup_timeout: float = 15.0,
) -> TunnelResult:
    """Ensure a ref-counted quick tunnel exists for port; fail open on errors."""
    if not tunnel_enabled:
        return TunnelResult(tunnel_status="disabled", local_url=local_url, port=port)
    binary = resolve_cloudflared_binary()
    if binary is None:
        return TunnelResult(
            tunnel_status="unavailable",
            local_url=local_url,
            warning="cloudflared binary not found",
            port=port,
        )
    try:
        reused = _try_reuse_existing(port, session_key, file_path, registry_path, lock_timeout)
        if reused is not None:
            return _active_result(reused, session_key, local_url)
    except tunnel_registry.TunnelLockTimeoutError as exc:
        return TunnelResult(tunnel_status="error", local_url=local_url, warning=str(exc), port=port)

    control_token = secrets.token_urlsafe(32)
    proxy_pid: Optional[int] = None
    cf_pid: Optional[int] = None
    try:
        proxy_pid, proxy_port = start_proxy_process(port, control_token)
        cf_pid, public_base_url = _spawn_with_429_backoff(
            binary, proxy_port, startup_timeout, sleep_fn
        )
        allowed_host = urlsplit(public_base_url).hostname or ""
        if not lock_proxy_host(proxy_port, control_token, allowed_host, cloudflared_pid=cf_pid):
            raise RuntimeError("Failed to lock proxy allowed_host")
        entry = tunnel_registry.TunnelEntry(
            port=port,
            proxy_port=proxy_port,
            proxy_pid=proxy_pid,
            cloudflared_pid=cf_pid,
            public_base_url=public_base_url,
            allowed_host=allowed_host,
        )
        saved = _register_new_entry(entry, session_key, file_path, registry_path, lock_timeout)
        if saved.proxy_pid != proxy_pid:
            _cleanup_processes(cf_pid, proxy_pid)
        return _active_result(saved, session_key, local_url)
    except CloudflaredRateLimitError as exc:
        _cleanup_processes(cf_pid, proxy_pid)
        return TunnelResult(
            tunnel_status="rate_limited", local_url=local_url, warning=str(exc), port=port
        )
    except Exception as exc:
        _cleanup_processes(cf_pid, proxy_pid)
        return TunnelResult(tunnel_status="error", local_url=local_url, warning=str(exc), port=port)


def release_tunnel_session(
    port: Optional[int] = None,
    session_key: Optional[str] = None,
    file_path: Optional[str] = None,
    *,
    registry_path: Optional[Path] = None,
    lock_timeout: float = 5.0,
) -> bool:
    """Decrement session ref-count and tear down tunnel processes when last ref exits."""
    def _mutator(
        entries: dict[str, tunnel_registry.TunnelEntry],
    ) -> Tuple[Optional[tunnel_registry.TunnelEntry], bool]:
        return tunnel_registry.remove_session(
            entries, port=port, session_key=session_key, file_path=file_path
        )

    matched, should_teardown = tunnel_registry.locked_update(
        _mutator, registry_path=registry_path, lock_timeout=lock_timeout
    )
    if should_teardown and matched is not None:
        _cleanup_processes(matched.cloudflared_pid, matched.proxy_pid)
        return True
    return False


def stop_tunnel_for_port(
    port: int = 4387,
    *,
    registry_path: Optional[Path] = None,
    lock_timeout: float = 5.0,
) -> bool:
    """Unconditionally tear down the active quick tunnel for port."""
    def _mutator(
        entries: dict[str, tunnel_registry.TunnelEntry],
    ) -> Optional[tunnel_registry.TunnelEntry]:
        return entries.pop(str(port), None)

    removed = tunnel_registry.locked_update(
        _mutator, registry_path=registry_path, lock_timeout=lock_timeout
    )
    if removed is None:
        return False
    _cleanup_processes(removed.cloudflared_pid, removed.proxy_pid)
    return True
