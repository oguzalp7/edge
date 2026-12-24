"""Self-healing stdlib file locks for concurrent Brigade slices."""

from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time
from typing import Any, Dict, Optional

from tools.common import fs as common_fs

LOCKS_DIR_REL = Path(".edge") / "locks"
MERGE_LOCK_TTL_SECONDS: float = 60.0
MERGE_LOCK_DEFAULT_WAIT_SECONDS: float = 20.0
QA_LOCK_TTL_SECONDS: float = 1800.0
_LOCK_POLL_INTERVAL_SECONDS: float = 0.01


@dataclass
class LockAcquireResult:
    """Result of attempting to acquire a Brigade lockfile."""

    acquired: bool
    lock_path: Path
    holder: Optional[Dict[str, Any]] = None
    reclaimed: bool = False
    reason: str = ""


def brigade_lock_path(repo_root: Path) -> Path:
    return Path(repo_root) / LOCKS_DIR_REL / "brigade.lock"


def admission_lock_path(repo_root: Path) -> Path:
    return Path(repo_root) / LOCKS_DIR_REL / "admission.lock"


def merge_lock_path(repo_root: Path) -> Path:
    return Path(repo_root) / LOCKS_DIR_REL / "merge.lock"


def qa_lock_path(repo_root: Path) -> Path:
    return Path(repo_root) / LOCKS_DIR_REL / "qa.lock"


def brigade_lock(repo_root: Path, *, stale_ttl: float = 5.0, timeout: float = 5.0) -> AbstractContextManager[bool]:
    """Acquire shared brigade.json lock via tools.common.fs.file_lock."""
    return common_fs.file_lock(brigade_lock_path(repo_root), stale_ttl=stale_ttl, timeout=timeout)


def admission_lock(repo_root: Path, *, stale_ttl: float = 5.0, timeout: float = 5.0) -> AbstractContextManager[bool]:
    """Acquire shared admission lock via tools.common.fs.file_lock."""
    return common_fs.file_lock(admission_lock_path(repo_root), stale_ttl=stale_ttl, timeout=timeout)


def _read_lock_meta(lock_path: Path) -> Optional[Dict[str, Any]]:
    try:
        parsed = json.loads(lock_path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _is_windows_pid_alive(pid: int) -> bool:
    import ctypes

    process_query_limited = 0x1000
    error_access_denied = 5
    still_active = 259
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(process_query_limited, False, pid)
    if not handle:
        return ctypes.get_last_error() == error_access_denied
    try:
        exit_code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return True
        return exit_code.value == still_active
    finally:
        kernel32.CloseHandle(handle)


def _is_pid_alive(pid: Any) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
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


def _lock_age_seconds(lock_path: Path) -> float:
    try:
        return max(0.0, time.time() - lock_path.stat().st_mtime)
    except OSError:
        return 0.0


def _write_lock_exclusive(lock_path: Path, meta: Dict[str, Any]) -> bool:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(meta, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)
    return True


def _reclaim_merge_lock(lock_path: Path, ttl_seconds: float) -> bool:
    if not lock_path.exists():
        return True
    meta = _read_lock_meta(lock_path)
    pid = meta.get("pid") if isinstance(meta, dict) else None
    is_dead = pid is not None and not _is_pid_alive(pid)
    if is_dead or _lock_age_seconds(lock_path) > ttl_seconds:
        try:
            lock_path.unlink(missing_ok=True)
            return True
        except OSError:
            return False
    return False


def acquire_merge_lock(
    repo_root: Path,
    slice_id: str,
    *,
    wait_seconds: float = MERGE_LOCK_DEFAULT_WAIT_SECONDS,
    ttl_seconds: float = MERGE_LOCK_TTL_SECONDS,
) -> LockAcquireResult:
    """Acquire merge.lock with bounded wait, 60s TTL, and immediate dead-PID reclaim."""
    path = merge_lock_path(repo_root)
    deadline = time.monotonic() + max(0.0, wait_seconds)
    reclaimed = False
    meta = {"slice_id": slice_id, "pid": os.getpid(), "acquired_at": datetime.now(timezone.utc).isoformat()}
    while True:
        if _write_lock_exclusive(path, meta):
            return LockAcquireResult(acquired=True, lock_path=path, holder=meta, reclaimed=reclaimed)
        if _reclaim_merge_lock(path, ttl_seconds):
            reclaimed = True
            continue
        if time.monotonic() >= deadline:
            holder = _read_lock_meta(path)
            h_sid = (holder or {}).get("slice_id") or "unknown"
            return LockAcquireResult(
                acquired=False, lock_path=path, holder=holder, reclaimed=reclaimed,
                reason=f"merge.lock is held by slice '{h_sid}' after waiting {wait_seconds:.2f}s.",
            )
        time.sleep(_LOCK_POLL_INTERVAL_SECONDS)


def release_merge_lock(repo_root: Path, slice_id: str, *, pid: Optional[int] = None) -> bool:
    """Release merge.lock only when owned by matching slice_id and PID."""
    path = merge_lock_path(repo_root)
    if not path.is_file():
        return False
    meta = _read_lock_meta(path)
    expected_pid = os.getpid() if pid is None else pid
    if not isinstance(meta, dict):
        return False
    if meta.get("slice_id") != slice_id or meta.get("pid") != expected_pid:
        return False
    path.unlink(missing_ok=True)
    return True


def _qa_holder_is_active(repo_root: Path, holder_sid: str) -> bool:
    if not holder_sid:
        return False
    sfile = Path(repo_root) / ".edge" / "slices" / f"{holder_sid}.json"
    if not sfile.is_file():
        return False
    data = _read_lock_meta(sfile)
    return isinstance(data, dict) and str(data.get("current_state") or "").upper() == "QA"


def _reclaim_qa_lock(repo_root: Path, lock_path: Path, ttl_seconds: float) -> bool:
    if not lock_path.exists():
        return True
    meta = _read_lock_meta(lock_path)
    holder_sid = str((meta or {}).get("slice_id") or "")
    if not _qa_holder_is_active(repo_root, holder_sid) or _lock_age_seconds(lock_path) > ttl_seconds:
        try:
            lock_path.unlink(missing_ok=True)
            return True
        except OSError:
            return False
    return False


def acquire_qa_lock(
    repo_root: Path,
    slice_id: str,
    *,
    ttl_seconds: float = QA_LOCK_TTL_SECONDS,
) -> LockAcquireResult:
    """Acquire exclusive qa.lock strictly keyed by slice_id (no PID liveness check)."""
    path = qa_lock_path(repo_root)
    meta = {"slice_id": slice_id, "pid": os.getpid(), "acquired_at": datetime.now(timezone.utc).isoformat()}
    if _write_lock_exclusive(path, meta):
        return LockAcquireResult(acquired=True, lock_path=path, holder=meta)
    reclaimed = _reclaim_qa_lock(repo_root, path, ttl_seconds)
    if reclaimed and _write_lock_exclusive(path, meta):
        return LockAcquireResult(acquired=True, lock_path=path, holder=meta, reclaimed=True)
    holder = _read_lock_meta(path)
    h_sid = (holder or {}).get("slice_id") or "unknown"
    return LockAcquireResult(
        acquired=False, lock_path=path, holder=holder, reclaimed=reclaimed,
        reason=f"QA slot is currently held by slice '{h_sid}'. Pass --allow-parallel-qa to bypass.",
    )


def release_qa_lock(repo_root: Path, slice_id: str) -> bool:
    """Release qa.lock only when owned by matching slice_id (no PID check)."""
    path = qa_lock_path(repo_root)
    if not path.is_file():
        return False
    meta = _read_lock_meta(path)
    if not isinstance(meta, dict) or meta.get("slice_id") != slice_id:
        return False
    path.unlink(missing_ok=True)
    return True


def read_active_locks(repo_root: Path) -> Dict[str, Dict[str, Any]]:
    """Read currently held lockfiles under .edge/locks/ strictly read-only."""
    locks_map = {
        "merge": merge_lock_path(repo_root),
        "qa": qa_lock_path(repo_root),
        "brigade": brigade_lock_path(repo_root),
        "admission": admission_lock_path(repo_root),
    }
    active: Dict[str, Dict[str, Any]] = {}
    for name, path in locks_map.items():
        if not path.is_file():
            continue
        meta = _read_lock_meta(path)
        if meta is not None:
            active[name] = meta
        else:
            active[name] = {"path": str(path)}
    return active
