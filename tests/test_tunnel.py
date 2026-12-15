#!/usr/bin/env python3
"""
Hermetic RED Contract Tests for tools/brigade/tunnel.py (Issue #22 S1):
cloudflared binary discovery, fail-open policies, 429 retry backoff, zero-leak
proxy teardown on startup failure, happy path + session ref-counting reuse,
release_tunnel_session (explicit key + file fallback), stop_tunnel_for_port,
and lock-timeout fail-open.
"""

from contextlib import contextmanager
import importlib
import io
import os
from pathlib import Path
import sys
from typing import Any, Dict, Iterator, List, Optional, Tuple

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _load_tunnel():
    return importlib.import_module("tools.brigade.tunnel")


def _load_registry():
    return importlib.import_module("tools.brigade.tunnel_registry")


class _FakeCloudflaredProc:
    """Minimal Popen double supporting both text=True and binary stderr reads."""

    def __init__(
        self,
        pid: int,
        stderr_text: str,
        *,
        exit_code: Optional[int] = None,
        text_mode: bool = True,
    ) -> None:
        self.pid = pid
        self._exit_code = exit_code
        self.returncode: Optional[int] = exit_code
        if text_mode:
            self.stderr = io.StringIO(stderr_text)
        else:
            self.stderr = io.BytesIO(stderr_text.encode("utf-8"))
        self.stdout = io.StringIO("") if text_mode else io.BytesIO(b"")
        self.terminated = False

    def poll(self) -> Optional[int]:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        if self.returncode is None:
            self.returncode = -15

    def kill(self) -> None:
        self.terminated = True
        if self.returncode is None:
            self.returncode = -9


@contextmanager
def _hold_external_lock(lock_file: Path) -> Iterator[None]:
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


# ---------------------------------------------------------------------------
# 1. resolve_cloudflared_binary Discovery
# ---------------------------------------------------------------------------


def test_resolve_cloudflared_binary_which_local_bin_and_absent(tmp_path: Path) -> None:
    tunnel = _load_tunnel()

    # 1) Found via PATH / shutil.which
    assert (
        tunnel.resolve_cloudflared_binary(which_fn=lambda _name: "/usr/local/bin/cloudflared", home_dir=tmp_path)
        == "/usr/local/bin/cloudflared"
    )

    # 2) Fallback to ~/.local/bin/cloudflared
    local_bin = tmp_path / ".local" / "bin"
    local_bin.mkdir(parents=True)
    unix_bin = local_bin / "cloudflared"
    unix_bin.write_text("bin", encoding="utf-8")
    assert tunnel.resolve_cloudflared_binary(which_fn=lambda _name: None, home_dir=tmp_path) == str(unix_bin)

    # 3) Fallback to ~/.local/bin/cloudflared.exe when unix binary absent
    unix_bin.unlink()
    exe_bin = local_bin / "cloudflared.exe"
    exe_bin.write_text("exe", encoding="utf-8")
    assert tunnel.resolve_cloudflared_binary(which_fn=lambda _name: None, home_dir=tmp_path) == str(exe_bin)

    # 4) Absent everywhere -> returns None
    exe_bin.unlink()
    assert tunnel.resolve_cloudflared_binary(which_fn=lambda _name: None, home_dir=tmp_path) is None


# ---------------------------------------------------------------------------
# 2. Disabled & Missing Binary Fail-Open Policies
# ---------------------------------------------------------------------------


def test_ensure_tunnel_disabled_and_missing_binary_fail_open(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tunnel = _load_tunnel()
    reg_path = tmp_path / "tunnels.json"
    local_url = "http://127.0.0.1:4387/session/k1"

    # Disabled policy -> immediate disabled result, zero spawns
    disabled = tunnel.ensure_tunnel_for_session(
        port=4387,
        session_key="k1",
        file_path="/work/a.html",
        local_url=local_url,
        tunnel_enabled=False,
        registry_path=reg_path,
    )
    assert disabled.tunnel_status == "disabled"
    assert disabled.public_url is None
    assert disabled.local_url == local_url

    # Missing cloudflared binary -> fail-open unavailable (no exception)
    monkeypatch.setattr(tunnel, "resolve_cloudflared_binary", lambda: None)
    unavail = tunnel.ensure_tunnel_for_session(
        port=4387,
        session_key="k1",
        file_path="/work/a.html",
        local_url=local_url,
        tunnel_enabled=True,
        registry_path=reg_path,
    )
    assert unavail.tunnel_status == "unavailable"
    assert unavail.public_url is None
    assert unavail.local_url == local_url


# ---------------------------------------------------------------------------
# 3. 429 Retry Backoff (2 Retries) & Startup Failure Kill Proxy Tree
# ---------------------------------------------------------------------------


def test_ensure_tunnel_429_retries_twice_fails_open_and_kills_proxy_tree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tunnel = _load_tunnel()
    reg = _load_registry()
    reg_path = tmp_path / "tunnels.json"

    spawn_attempts: List[List[str]] = []
    sleeps: List[float] = []
    killed_pids: List[int] = []

    monkeypatch.setattr(tunnel, "resolve_cloudflared_binary", lambda: "/usr/bin/cloudflared")
    monkeypatch.setattr(tunnel, "start_proxy_process", lambda _port, _tok: (7001, 55001))
    monkeypatch.setattr(tunnel, "kill_process_tree", lambda pid: killed_pids.append(pid))

    def _fake_popen(argv: List[str], **kwargs: Any) -> _FakeCloudflaredProc:
        spawn_attempts.append(list(argv))
        is_text = bool(kwargs.get("text") or kwargs.get("encoding"))
        return _FakeCloudflaredProc(
            pid=8000 + len(spawn_attempts),
            stderr_text="ERR failed to request quick Tunnel: 429 Too Many Requests\n",
            exit_code=1,
            text_mode=is_text,
        )

    monkeypatch.setattr(tunnel.subprocess, "Popen", _fake_popen)

    res = tunnel.ensure_tunnel_for_session(
        port=4387,
        session_key="k1",
        file_path="/work/a.html",
        local_url="http://127.0.0.1:4387/session/k1",
        registry_path=reg_path,
        sleep_fn=lambda delay: sleeps.append(delay),
    )

    assert res.tunnel_status == "rate_limited"
    assert res.public_url is None
    # Initial attempt + 2 retries = 3 total attempts; 2 backoff sleeps in [3, 5]s range
    assert len(spawn_attempts) == 3
    assert len(sleeps) == 2
    assert all(3.0 <= d <= 5.0 for d in sleeps)
    # Started proxy tree MUST be killed (zero leaked proxy PID)
    assert 7001 in killed_pids
    assert reg.load_registry(reg_path) == {}


def test_ensure_tunnel_startup_failure_kills_proxy_tree_immediately(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tunnel = _load_tunnel()
    reg = _load_registry()
    reg_path = tmp_path / "tunnels.json"
    killed_pids: List[int] = []

    monkeypatch.setattr(tunnel, "resolve_cloudflared_binary", lambda: "/usr/bin/cloudflared")
    monkeypatch.setattr(tunnel, "start_proxy_process", lambda _port, _tok: (7101, 55101))
    monkeypatch.setattr(tunnel, "kill_process_tree", lambda pid: killed_pids.append(pid))

    def _fake_popen(argv: List[str], **kwargs: Any) -> _FakeCloudflaredProc:
        is_text = bool(kwargs.get("text") or kwargs.get("encoding"))
        return _FakeCloudflaredProc(
            pid=8101,
            stderr_text="ERR connection refused before tunnel URL emitted\n",
            exit_code=1,
            text_mode=is_text,
        )

    monkeypatch.setattr(tunnel.subprocess, "Popen", _fake_popen)

    res = tunnel.ensure_tunnel_for_session(
        port=4387,
        session_key="k1",
        file_path="/work/a.html",
        local_url="http://127.0.0.1:4387/session/k1",
        registry_path=reg_path,
    )

    assert res.tunnel_status == "error"
    assert res.public_url is None
    assert 7101 in killed_pids
    assert reg.load_registry(reg_path) == {}


# ---------------------------------------------------------------------------
# 4. Happy Path, Idempotent Reuse & Ref-Counted Teardown
# ---------------------------------------------------------------------------


def test_happy_path_idempotent_reuse_and_release_teardown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tunnel = _load_tunnel()
    reg = _load_registry()
    reg_path = tmp_path / "tunnels.json"

    proxy_starts: List[Tuple[int, str]] = []
    cf_spawns: List[List[str]] = []
    locked_calls: List[Tuple[int, str, str]] = []
    killed_pids: List[int] = []

    monkeypatch.setattr(tunnel, "resolve_cloudflared_binary", lambda: "/usr/bin/cloudflared")

    def _start_proxy(port: int, token: str) -> Tuple[int, int]:
        proxy_starts.append((port, token))
        return (9001, 56001)

    def _fake_popen(argv: List[str], **kwargs: Any) -> _FakeCloudflaredProc:
        cf_spawns.append(list(argv))
        is_text = bool(kwargs.get("text") or kwargs.get("encoding"))
        banner = (
            "INF +------------------------------------------------------------------+\n"
            "INF |  Your quick Tunnel has been created! Visit it at:                |\n"
            "INF |  https://swift-falcon.trycloudflare.com                          |\n"
            "INF +------------------------------------------------------------------+\n"
        )
        return _FakeCloudflaredProc(pid=9002, stderr_text=banner, exit_code=None, text_mode=is_text)

    def _lock_host(proxy_port: int, token: str, allowed_host: str, cloudflared_pid: Optional[int] = None) -> bool:
        locked_calls.append((proxy_port, token, allowed_host))
        return True

    monkeypatch.setattr(tunnel, "start_proxy_process", _start_proxy)
    monkeypatch.setattr(tunnel.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(tunnel, "lock_proxy_host", _lock_host)
    monkeypatch.setattr(tunnel, "kill_process_tree", lambda pid: killed_pids.append(pid))
    monkeypatch.setattr(reg, "is_pid_alive", lambda pid: pid in {9001, 9002})
    monkeypatch.setattr(reg, "check_proxy_health", lambda port: port == 56001)

    # First session spawns proxy + cloudflared and locks allowed_host
    res1 = tunnel.ensure_tunnel_for_session(
        port=4387,
        session_key="sess-1",
        file_path="/work/one.html",
        local_url="http://127.0.0.1:4387/session/sess-1",
        registry_path=reg_path,
    )
    assert res1.tunnel_status == "active"
    assert res1.public_url == "https://swift-falcon.trycloudflare.com/session/sess-1"
    assert res1.public_preview_label == "[PUBLIC PREVIEW]"
    assert len(proxy_starts) == 1
    assert len(cf_spawns) == 1
    assert len(locked_calls) == 1
    assert locked_calls[0][2] == "swift-falcon.trycloudflare.com"

    # Second session on same port reuses live tunnel (zero second cloudflared spawn!)
    res2 = tunnel.ensure_tunnel_for_session(
        port=4387,
        session_key="sess-2",
        file_path="/work/two.html",
        local_url="http://127.0.0.1:4387/session/sess-2",
        registry_path=reg_path,
    )
    assert res2.tunnel_status == "active"
    assert res2.public_url == "https://swift-falcon.trycloudflare.com/session/sess-2"
    assert res2.public_preview_label == "[PUBLIC PREVIEW]"
    assert len(proxy_starts) == 1
    assert len(cf_spawns) == 1
    entries = reg.load_registry(reg_path)
    assert len(entries["4387"].sessions) == 2

    # Dropping 1 of 2 sessions keeps tunnel alive
    torn_down_1 = tunnel.release_tunnel_session(
        port=4387, session_key="sess-1", registry_path=reg_path
    )
    assert torn_down_1 is False
    assert killed_pids == []
    assert list(reg.load_registry(reg_path)["4387"].sessions.keys()) == ["sess-2"]

    # Dropping last session via file fallback kills proxy + cloudflared trees and removes entry
    torn_down_2 = tunnel.release_tunnel_session(
        file_path="/work/two.html", registry_path=reg_path
    )
    assert torn_down_2 is True
    assert set(killed_pids) == {9001, 9002}
    assert reg.load_registry(reg_path) == {}

    # Repeat release is an idempotent no-op
    killed_pids.clear()
    assert tunnel.release_tunnel_session(port=4387, session_key="sess-2", registry_path=reg_path) is False
    assert killed_pids == []


# ---------------------------------------------------------------------------
# 5. stop_tunnel_for_port & Lock-Timeout Fail-Open
# ---------------------------------------------------------------------------


def test_stop_tunnel_for_port_and_lock_timeout_fail_open(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tunnel = _load_tunnel()
    reg = _load_registry()
    reg_path = tmp_path / "tunnels.json"
    killed_pids: List[int] = []

    monkeypatch.setattr(tunnel, "kill_process_tree", lambda pid: killed_pids.append(pid))

    entry = reg.TunnelEntry(
        port=4387,
        proxy_port=57001,
        proxy_pid=6101,
        cloudflared_pid=6102,
        public_base_url="https://calm-river.trycloudflare.com",
        allowed_host="calm-river.trycloudflare.com",
        sessions={"k1": "/work/a.html"},
        created_at="2026-12-15T10:00:00Z",
        updated_at="2026-12-15T10:00:00Z",
    )
    reg.save_registry({"4387": entry}, reg_path)

    assert tunnel.stop_tunnel_for_port(4387, registry_path=reg_path) is True
    assert set(killed_pids) == {6101, 6102}
    assert reg.load_registry(reg_path) == {}
    # Idempotent repeat stop
    assert tunnel.stop_tunnel_for_port(4387, registry_path=reg_path) is False

    # Lock timeout in ensure_tunnel_for_session fails open with tunnel_status="error"
    monkeypatch.setattr(tunnel, "resolve_cloudflared_binary", lambda: "/usr/bin/cloudflared")
    lock_file = Path(f"{reg_path}.lock")
    with _hold_external_lock(lock_file):
        res = tunnel.ensure_tunnel_for_session(
            port=4387,
            session_key="k9",
            file_path="/work/z.html",
            local_url="http://127.0.0.1:4387/session/k9",
            registry_path=reg_path,
            lock_timeout=0.12,
        )
    assert res.tunnel_status == "error"
    assert res.public_url is None
    assert res.local_url == "http://127.0.0.1:4387/session/k9"
