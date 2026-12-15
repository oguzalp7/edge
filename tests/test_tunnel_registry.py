#!/usr/bin/env python3
"""
Hermetic RED Contract Tests for tools/brigade/tunnel_registry.py (Issue #22 S1):
TunnelEntry roundtrip, cross-OS locked atomic updates, lock timeout, corrupt JSON
reset, multi-port isolation, session ref-counting + file fallback, and dead-entry reaping.
"""

from contextlib import contextmanager
import importlib
import json
import os
from pathlib import Path
import sys
from typing import Dict, Iterator

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _load_registry():
    return importlib.import_module("tools.brigade.tunnel_registry")


def _sample_entry(
    port: int = 4387,
    proxy_port: int = 51001,
    proxy_pid: int = 1111,
    cloudflared_pid: int = 2222,
    slug: str = "alpha-slug",
    sessions: Dict[str, str] | None = None,
):
    reg = _load_registry()
    host = f"{slug}.trycloudflare.com"
    return reg.TunnelEntry(
        port=port,
        proxy_port=proxy_port,
        proxy_pid=proxy_pid,
        cloudflared_pid=cloudflared_pid,
        public_base_url=f"https://{host}",
        allowed_host=host,
        sessions=dict(sessions or {}),
        created_at="2026-12-15T10:00:00Z",
        updated_at="2026-12-15T10:00:00Z",
    )


@contextmanager
def _hold_external_lock(lock_file: Path) -> Iterator[None]:
    """Acquire an OS-level exclusive lock on lock_file to simulate contention."""
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_file, "a+b")
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            fh.write(b"0")
            fh.flush()
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        fh.close()


def test_tunnel_entry_dataclass_roundtrip() -> None:
    reg = _load_registry()
    entry = _sample_entry(
        port=4387,
        proxy_port=52010,
        proxy_pid=4010,
        cloudflared_pid=4011,
        slug="brisk-otter",
        sessions={"sess-a": "/tmp/a.html", "sess-b": "/tmp/b.html"},
    )
    payload = entry.to_dict()
    assert payload["port"] == 4387
    assert payload["proxy_port"] == 52010
    assert payload["proxy_pid"] == 4010
    assert payload["cloudflared_pid"] == 4011
    assert payload["public_base_url"] == "https://brisk-otter.trycloudflare.com"
    assert payload["allowed_host"] == "brisk-otter.trycloudflare.com"
    assert payload["sessions"] == {"sess-a": "/tmp/a.html", "sess-b": "/tmp/b.html"}
    assert payload["created_at"] == "2026-12-15T10:00:00Z"
    assert payload["updated_at"] == "2026-12-15T10:00:00Z"

    restored = reg.TunnelEntry.from_dict(payload)
    assert restored == entry


def test_locked_update_atomic_persistence_and_rollback_on_error(tmp_path: Path) -> None:
    reg = _load_registry()
    reg_path = tmp_path / "tunnels.json"

    def _add(entries: Dict[str, object]) -> str:
        entries["4387"] = _sample_entry(port=4387, sessions={"k1": "/tmp/v1.html"})
        return "added"

    assert reg.locked_update(_add, registry_path=reg_path) == "added"
    raw = json.loads(reg_path.read_text(encoding="utf-8"))
    assert "4387" in raw
    assert raw["4387"]["sessions"] == {"k1": "/tmp/v1.html"}

    # Failure rollback: mutator exception must NOT overwrite on-disk state
    def _failing_mutator(entries: Dict[str, object]) -> None:
        entries.clear()
        raise RuntimeError("simulated mid-transaction failure")

    with pytest.raises(RuntimeError, match="simulated mid-transaction failure"):
        reg.locked_update(_failing_mutator, registry_path=reg_path)

    after_fail = reg.load_registry(reg_path)
    assert "4387" in after_fail
    assert after_fail["4387"].sessions == {"k1": "/tmp/v1.html"}


def test_locked_update_raises_tunnel_lock_timeout_error(tmp_path: Path) -> None:
    reg = _load_registry()
    reg_path = tmp_path / "tunnels.json"
    lock_file = Path(f"{reg_path}.lock")

    with _hold_external_lock(lock_file):
        with pytest.raises(reg.TunnelLockTimeoutError):
            reg.locked_update(
                lambda entries: entries,
                registry_path=reg_path,
                lock_timeout=0.15,
                poll_interval=0.02,
            )


def test_corrupt_json_resets_atomically_without_raising(tmp_path: Path) -> None:
    reg = _load_registry()
    reg_path = tmp_path / "tunnels.json"
    reg_path.write_text("{not valid json!!!", encoding="utf-8")

    loaded = reg.load_registry(reg_path)
    assert loaded == {}
    assert json.loads(reg_path.read_text(encoding="utf-8")) == {}

    # Non-dict JSON also resets atomically inside locked_update
    reg_path.write_text('["unexpected", "list"]', encoding="utf-8")
    seen_keys = reg.locked_update(lambda entries: list(entries.keys()), registry_path=reg_path)
    assert seen_keys == []
    assert json.loads(reg_path.read_text(encoding="utf-8")) == {}


def test_multi_port_isolation_idempotent_sessions_and_file_fallback(tmp_path: Path) -> None:
    reg = _load_registry()
    reg_path = tmp_path / "tunnels.json"

    def _populate(entries: Dict[str, object]) -> None:
        e1 = _sample_entry(port=4387, proxy_port=51001, slug="port-one")
        e2 = _sample_entry(port=4388, proxy_port=51002, slug="port-two")
        reg.upsert_session(entries, e1, "sess-1", "/work/a.html")
        # Idempotent duplicate call for same key updates without duplicating
        reg.upsert_session(entries, e1, "sess-1", "/work/a.html")
        reg.upsert_session(entries, e1, "sess-2", "/work/b.html")
        reg.upsert_session(entries, e2, "sess-9", "/work/c.html")

    reg.locked_update(_populate, registry_path=reg_path)
    loaded = reg.load_registry(reg_path)
    assert set(loaded.keys()) == {"4387", "4388"}
    assert loaded["4387"].sessions == {"sess-1": "/work/a.html", "sess-2": "/work/b.html"}
    assert loaded["4388"].sessions == {"sess-9": "/work/c.html"}

    # Remove one of two sessions by explicit key -> keeps 4387 alive
    matched, should_teardown = reg.remove_session(loaded, port=4387, session_key="sess-1")
    assert matched is not None
    assert should_teardown is False
    assert loaded["4387"].sessions == {"sess-2": "/work/b.html"}
    assert "4388" in loaded

    # Remove last session on 4387 using file fallback (session_key omitted, port omitted)
    matched2, should_teardown2 = reg.remove_session(loaded, file_path="/work/b.html")
    assert matched2 is not None
    assert matched2.port == 4387
    assert should_teardown2 is True
    assert "4387" not in loaded
    # Independent port 4388 remains untouched
    assert "4388" in loaded

    # Repeat removal is an idempotent no-op
    matched3, should_teardown3 = reg.remove_session(loaded, port=4387, session_key="sess-2")
    assert matched3 is None
    assert should_teardown3 is False


def test_reap_dead_entries_checks_proxy_pid_cloudflared_pid_and_health() -> None:
    reg = _load_registry()
    entries = {
        "4387": _sample_entry(port=4387, proxy_port=51001, proxy_pid=101, cloudflared_pid=102),
        "4388": _sample_entry(port=4388, proxy_port=51002, proxy_pid=201, cloudflared_pid=202),
        "4389": _sample_entry(port=4389, proxy_port=51003, proxy_pid=301, cloudflared_pid=302),
        "4390": _sample_entry(port=4390, proxy_port=51004, proxy_pid=401, cloudflared_pid=402),
    }

    alive_pids = {101, 102, 202, 301, 401, 402}
    # 4387: both PIDs alive + healthy -> survives
    # 4388: proxy_pid 201 dead -> reaped
    # 4389: cloudflared_pid 302 dead -> reaped
    # 4390: both PIDs alive, /_edge_health fails -> reaped
    healthy_ports = {51001, 51002, 51003}

    removed = reg.reap_dead_entries(
        entries,
        pid_checker=lambda pid: pid in alive_pids,
        health_checker=lambda port: port in healthy_ports,
    )
    removed_ports = {entry.port for entry in removed}
    assert removed_ports == {4388, 4389, 4390}
    assert list(entries.keys()) == ["4387"]
