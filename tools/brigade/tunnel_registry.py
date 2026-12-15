#!/usr/bin/env python3
"""
Port-keyed tunnel registry with cross-OS file locking and atomic JSON persistence.
@intent Manage ref-counted quick tunnel state in ~/.edge/tunnels.json
@concepts cross-os-visual-bridge, atomic-state-store, managed-lavish-tunnel
@invariants [INV-BRIGADE-MANAGED-TUNNEL]
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import http.client
import json
import os
from pathlib import Path
import time
from typing import Any, Callable, Dict, List, Optional, Tuple, TypeVar

from tools.common.env import atomic_write_text, get_tunnels_registry_path

T = TypeVar("T")


class TunnelLockTimeoutError(TimeoutError):
    """Raised when acquiring the tunnels.json lock file exceeds lock_timeout."""


@dataclass
class TunnelEntry:
    """Active quick tunnel metadata keyed by target lavish_port."""

    port: int
    proxy_port: int
    proxy_pid: int
    cloudflared_pid: int
    public_base_url: str
    allowed_host: str
    sessions: Dict[str, str] = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "port": self.port,
            "proxy_port": self.proxy_port,
            "proxy_pid": self.proxy_pid,
            "cloudflared_pid": self.cloudflared_pid,
            "public_base_url": self.public_base_url,
            "allowed_host": self.allowed_host,
            "sessions": dict(self.sessions),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "TunnelEntry":
        if not isinstance(data, dict):
            raise ValueError("TunnelEntry payload must be a dict")
        raw_sessions = data.get("sessions")
        sessions: Dict[str, str] = {}
        if isinstance(raw_sessions, dict):
            sessions = {str(k): str(v) for k, v in raw_sessions.items()}
        return cls(
            port=int(data.get("port", 0)),
            proxy_port=int(data.get("proxy_port", 0)),
            proxy_pid=int(data.get("proxy_pid", 0)),
            cloudflared_pid=int(data.get("cloudflared_pid", 0)),
            public_base_url=str(data.get("public_base_url", "")),
            allowed_host=str(data.get("allowed_host", "")),
            sessions=sessions,
            created_at=str(data.get("created_at", "")),
            updated_at=str(data.get("updated_at", "")),
        )


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _resolve_registry_path(registry_path: Optional[Path]) -> Path:
    return registry_path if registry_path is not None else get_tunnels_registry_path()


def load_registry(registry_path: Optional[Path] = None) -> Dict[str, TunnelEntry]:
    """Load tunnels.json; reset corrupt or non-dict JSON atomically to {}."""
    target = _resolve_registry_path(registry_path)
    if not target.exists():
        return {}
    try:
        raw = target.read_text(encoding="utf-8")
        parsed = json.loads(raw)
    except Exception:
        atomic_write_text(target, "{}\n")
        return {}
    if not isinstance(parsed, dict):
        atomic_write_text(target, "{}\n")
        return {}
    entries: Dict[str, TunnelEntry] = {}
    for key, val in parsed.items():
        try:
            entries[str(key)] = TunnelEntry.from_dict(val)
        except Exception:
            continue
    return entries


def save_registry(
    entries: Dict[str, TunnelEntry], registry_path: Optional[Path] = None
) -> Path:
    """Persist tunnel registry atomically via atomic_write_text."""
    target = _resolve_registry_path(registry_path)
    payload = {str(k): v.to_dict() for k, v in entries.items()}
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    return atomic_write_text(target, text)


def _acquire_file_lock(fh: Any) -> bool:
    if os.name == "nt":
        import msvcrt

        fh.seek(0, os.SEEK_END)
        if fh.tell() == 0:
            fh.write(b"0")
            fh.flush()
        fh.seek(0)
        try:
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    import fcntl

    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _release_file_lock(fh: Any) -> None:
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


def _open_and_lock(lock_file: Path, lock_timeout: float, poll_interval: float) -> Any:
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_file, "a+b")
    deadline = time.monotonic() + max(0.0, lock_timeout)
    while True:
        if _acquire_file_lock(fh):
            return fh
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            fh.close()
            raise TunnelLockTimeoutError(f"Timed out waiting for lock: {lock_file}")
        time.sleep(min(max(0.005, poll_interval), remaining))


def locked_update(
    mutator: Callable[[Dict[str, TunnelEntry]], T],
    registry_path: Optional[Path] = None,
    lock_timeout: float = 5.0,
    poll_interval: float = 0.05,
) -> T:
    """Execute mutator under exclusive OS file lock and persist atomically on success."""
    target = _resolve_registry_path(registry_path)
    lock_file = Path(f"{target}.lock")
    fh = _open_and_lock(lock_file, lock_timeout, poll_interval)
    try:
        entries = load_registry(target)
        result = mutator(entries)
        save_registry(entries, target)
        return result
    finally:
        _release_file_lock(fh)
        fh.close()


def upsert_session(
    entries: Dict[str, TunnelEntry],
    entry: TunnelEntry,
    session_key: str,
    file_path: str,
) -> TunnelEntry:
    """Insert or idempotently update session_key -> file_path for entry.port."""
    port_key = str(entry.port)
    now = _utc_now_iso()
    existing = entries.get(port_key)
    if existing is not None:
        existing.sessions[session_key] = file_path
        existing.updated_at = now
        return existing
    entry.sessions[session_key] = file_path
    if not entry.created_at:
        entry.created_at = now
    entry.updated_at = now
    entries[port_key] = entry
    return entry


def _match_session_key(
    entry: TunnelEntry,
    session_key: Optional[str],
    file_path: Optional[str],
) -> Optional[str]:
    if session_key and session_key in entry.sessions:
        return session_key
    if file_path:
        for key, val in entry.sessions.items():
            if val == file_path:
                return key
    return None


def remove_session(
    entries: Dict[str, TunnelEntry],
    port: Optional[int] = None,
    session_key: Optional[str] = None,
    file_path: Optional[str] = None,
) -> Tuple[Optional[TunnelEntry], bool]:
    """Remove session by key or file fallback; return (entry, should_teardown)."""
    candidates = [str(port)] if port is not None else list(entries.keys())
    for port_key in candidates:
        entry = entries.get(port_key)
        if entry is None:
            continue
        matched_key = _match_session_key(entry, session_key, file_path)
        if matched_key is None:
            continue
        entry.sessions.pop(matched_key, None)
        entry.updated_at = _utc_now_iso()
        if not entry.sessions:
            entries.pop(port_key, None)
            return entry, True
        return entry, False
    return None, False


def _is_windows_pid_alive(pid: int) -> bool:
    import ctypes

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    handle = kernel32.OpenProcess(0x1000, False, int(pid))
    if not handle:
        return False
    try:
        exit_code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return False
        return exit_code.value == 259
    finally:
        kernel32.CloseHandle(handle)


def is_pid_alive(pid: int) -> bool:
    """Return True when OS process pid is currently running."""
    if pid <= 0:
        return False
    if os.name == "nt":
        return _is_windows_pid_alive(pid)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def check_proxy_health(proxy_port: int, timeout: float = 1.0) -> bool:
    """Verify loopback proxy responds 200 ok=True on GET /_edge_health."""
    if proxy_port <= 0:
        return False
    conn: Optional[http.client.HTTPConnection] = None
    try:
        conn = http.client.HTTPConnection("127.0.0.1", proxy_port, timeout=timeout)
        conn.request("GET", "/_edge_health", headers={"Host": f"127.0.0.1:{proxy_port}"})
        resp = conn.getresponse()
        if resp.status != 200:
            return False
        data = json.loads(resp.read().decode("utf-8"))
        return bool(isinstance(data, dict) and data.get("ok"))
    except Exception:
        return False
    finally:
        if conn is not None:
            conn.close()


def is_entry_alive(
    entry: TunnelEntry,
    pid_checker: Callable[[int], bool] = is_pid_alive,
    health_checker: Callable[[int], bool] = check_proxy_health,
) -> bool:
    """Return True if proxy PID, cloudflared PID, and /_edge_health are all live."""
    return (
        pid_checker(entry.proxy_pid)
        and pid_checker(entry.cloudflared_pid)
        and health_checker(entry.proxy_port)
    )


def reap_dead_entries(
    entries: Dict[str, TunnelEntry],
    pid_checker: Callable[[int], bool] = is_pid_alive,
    health_checker: Callable[[int], bool] = check_proxy_health,
) -> List[TunnelEntry]:
    """Remove and return entries whose processes or proxy health check failed."""
    dead_keys = [
        key
        for key, entry in entries.items()
        if not is_entry_alive(entry, pid_checker=pid_checker, health_checker=health_checker)
    ]
    return [entries.pop(key) for key in dead_keys]
