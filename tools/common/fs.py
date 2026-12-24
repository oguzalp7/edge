"""
Shared filesystem primitives for Edge Tools.

Provides worktree-aware primary repository root resolution and atomic file writes
using sibling temporary files (`tempfile.mkstemp`) and `os.replace`.
"""

from contextlib import contextmanager
import json
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Optional, Union

from .paths import normalize_target_path

_PROCESS_LOCKS_GUARD = threading.Lock()
_PROCESS_LOCKS: Dict[str, threading.RLock] = {}


def _get_process_lock(lock_path: Path) -> threading.RLock:
    key = str(lock_path.resolve())
    with _PROCESS_LOCKS_GUARD:
        lock = _PROCESS_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PROCESS_LOCKS[key] = lock
        return lock


def reap_stale_lock(lock_path: Path, stale_ttl: float) -> bool:
    """Remove ``lock_path`` if missing or older than ``stale_ttl`` seconds."""
    try:
        age = time.time() - lock_path.stat().st_mtime
        if age > stale_ttl:
            os.unlink(lock_path)
            return True
    except OSError:
        return True
    return False


def _create_lock_exclusive(lock_path: Path) -> bool:
    fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        os.write(fd, str(os.getpid()).encode("ascii", errors="ignore"))
    finally:
        os.close(fd)
    return True


def acquire_lockfile(lock_path: Path, stale_ttl: float = 5.0, timeout: float = 0.05) -> bool:
    """Acquire an atomic ``O_CREAT | O_EXCL`` lockfile, reaping stale locks up to ``timeout``."""
    target = Path(lock_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        try:
            return _create_lock_exclusive(target)
        except FileExistsError:
            if reap_stale_lock(target, stale_ttl):
                continue
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.001)
        except OSError:
            return False


@contextmanager
def file_lock(lock_path: Path, stale_ttl: float = 5.0, timeout: float = 5.0) -> Iterator[bool]:
    """Context manager combining an in-process RLock and cross-process atomic lockfile."""
    target = Path(lock_path)
    proc_lock = _get_process_lock(target)
    with proc_lock:
        acquired = acquire_lockfile(target, stale_ttl=stale_ttl, timeout=timeout)
        try:
            yield acquired
        finally:
            if acquired:
                try:
                    os.unlink(target)
                except OSError:
                    pass


def _read_json_dict(path: Path, default: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not path.is_file():
        return dict(default) if default is not None else {}
    parsed = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(parsed, dict):
        return parsed
    return dict(default) if default is not None else {}


def locked_update_json(
    target_path: Path,
    updater: Callable[[Dict[str, Any]], Dict[str, Any]],
    *,
    lock_path: Optional[Path] = None,
    default: Optional[Dict[str, Any]] = None,
    stale_ttl: float = 5.0,
    timeout: float = 5.0,
) -> Dict[str, Any]:
    """Perform locked raw-dict read-modify-write preserving unknown keys."""
    target = Path(target_path)
    eff_lock = Path(lock_path) if lock_path is not None else target.with_name(f".{target.name}.lock")
    with file_lock(eff_lock, stale_ttl=stale_ttl, timeout=timeout) as acquired:
        if not acquired:
            raise TimeoutError(f"Failed to acquire lockfile: {eff_lock}")
        raw = _read_json_dict(target, default)
        updated = updater(raw)
        if not isinstance(updated, dict):
            raise TypeError("locked_update_json updater must return a dict")
        atomic_write_json(target, updated)
        return updated


def resolve_target_repo_root(path: Union[str, Path]) -> Path:
    """Resolve the primary repository root from a checkout or git worktree.

    Normalizes ``path`` via ``normalize_target_path`` and inspects
    ``git rev-parse --git-common-dir`` so leased worktrees anchor back to the
    primary repository root. Falls back to the normalized path outside git.
    """
    norm = normalize_target_path(path)
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=str(norm),
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            raw_common = Path(proc.stdout.strip())
            common_path = raw_common if raw_common.is_absolute() else (norm / raw_common)
            return common_path.resolve().parent
    except Exception:
        pass
    return norm.resolve()


def atomic_write_text(path: Path, content: str) -> None:
    """Atomically write UTF-8 text via sibling ``mkstemp`` and ``os.replace``.

    Creates parent directories if missing, writes exact UTF-8 bytes without
    newline translation, closes the descriptor before ``os.replace``, and
    unlinks any temporary file on failure.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.tmp.")
    tmp_path = Path(tmp_name)
    fd_closed = False
    try:
        with os.fdopen(fd, "wb") as handle:
            fd_closed = True
            handle.write(content.encode("utf-8"))
        os.replace(tmp_path, target)
    finally:
        if not fd_closed:
            os.close(fd)
        tmp_path.unlink(missing_ok=True)


def atomic_write_json(path: Path, payload: Any, indent: int = 2) -> None:
    """Atomically serialize ``payload`` as UTF-8 JSON with a trailing newline."""
    serialized = json.dumps(payload, indent=indent, ensure_ascii=False) + "\n"
    atomic_write_text(path, serialized)
