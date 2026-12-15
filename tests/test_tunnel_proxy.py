#!/usr/bin/env python3
"""
Hermetic RED Contract Tests for tools/brigade/tunnel_proxy_guard.py and
tools/brigade/tunnel_proxy.py (Issue #22 S1):
Real loopback asyncio tests against a local stub HTTP/SSE upstream server (zero network).
"""

import asyncio
import importlib
import io
import json
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional, Tuple

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

ALLOWED_HOST = "demo-slug.trycloudflare.com"
CONTROL_TOKEN = "secret-control-token-42"


def _load_guard():
    return importlib.import_module("tools.brigade.tunnel_proxy_guard")


def _load_proxy():
    return importlib.import_module("tools.brigade.tunnel_proxy")


# ---------------------------------------------------------------------------
# Local Loopback Stub HTTP/SSE Upstream Server & Raw HTTP Client
# ---------------------------------------------------------------------------


async def _read_http_head(reader: asyncio.StreamReader) -> Tuple[str, Dict[str, str]]:
    raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=3.0)
    lines = raw.decode("iso-8859-1").split("\r\n")
    request_line = lines[0]
    headers: Dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return request_line, headers


async def _read_chunked_body(reader: asyncio.StreamReader) -> bytes:
    chunks: List[bytes] = []
    while True:
        size_line = await asyncio.wait_for(reader.readline(), timeout=3.0)
        size = int(size_line.strip().split(b";", 1)[0], 16)
        if size == 0:
            await asyncio.wait_for(reader.readline(), timeout=3.0)
            break
        chunks.append(await asyncio.wait_for(reader.readexactly(size), timeout=3.0))
        await asyncio.wait_for(reader.readexactly(2), timeout=3.0)
    return b"".join(chunks)


async def _read_http_body(reader: asyncio.StreamReader, headers: Dict[str, str]) -> bytes:
    if "chunked" in headers.get("transfer-encoding", "").lower():
        return await _read_chunked_body(reader)
    length = int(headers.get("content-length", "0") or "0")
    if length > 0:
        return await asyncio.wait_for(reader.readexactly(length), timeout=3.0)
    return b""


class _StubUpstreamServer:
    """Minimal loopback HTTP/1.1 + SSE upstream server for hermetic proxy tests."""

    def __init__(self) -> None:
        self.server: Optional[asyncio.base_events.Server] = None
        self.port: int = 0
        self.captured: List[Dict[str, Any]] = []
        self.release_second_sse = asyncio.Event()
        self.sse_disconnected = asyncio.Event()

    async def start(self) -> int:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        sock = self.server.sockets[0]
        self.port = int(sock.getsockname()[1])
        return self.port

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()
            self.server = None

    async def _handle_sse(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        writer.write(
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: text/event-stream\r\n"
            b"Cache-Control: no-cache\r\n"
            b"Connection: keep-alive\r\n\r\n"
        )
        writer.write(b"data: chunk-1\n\n")
        await writer.drain()
        await asyncio.wait_for(self.release_second_sse.wait(), timeout=3.0)
        writer.write(b"data: chunk-2\n\n")
        await writer.drain()
        try:
            while True:
                data = await asyncio.wait_for(reader.read(16), timeout=3.0)
                if not data:
                    break
        except (asyncio.TimeoutError, ConnectionError):
            pass
        finally:
            self.sse_disconnected.set()

    async def _handle_chunked(
        self, writer: asyncio.StreamWriter, body: bytes
    ) -> None:
        part1 = b"echo:"
        part2 = body
        writer.write(
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: text/plain\r\n"
            b"Transfer-Encoding: chunked\r\n"
            b"Connection: close\r\n\r\n"
            + f"{len(part1):x}\r\n".encode("ascii") + part1 + b"\r\n"
            + f"{len(part2):x}\r\n".encode("ascii") + part2 + b"\r\n"
            + b"0\r\n\r\n"
        )
        await writer.drain()

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            req_line, headers = await _read_http_head(reader)
            parts = req_line.split(" ")
            method, path = parts[0], parts[1]
            if path.startswith("/events/"):
                await self._handle_sse(reader, writer)
                return
            body = await _read_http_body(reader, headers)
            record = {"method": method, "path": path, "headers": headers, "body": body.decode("utf-8", "replace")}
            self.captured.append(record)
            if path == "/chunked":
                await self._handle_chunked(writer, body)
                return
            payload = json.dumps(record).encode("utf-8")
            writer.write(
                f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode("ascii")
                + payload
            )
            await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass


async def _send_raw_http(
    port: int,
    method: str,
    path: str,
    headers: Dict[str, str],
    body: bytes = b"",
    *,
    raw_body_override: Optional[bytes] = None,
) -> Tuple[int, Dict[str, str], bytes]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        req_lines = [f"{method} {path} HTTP/1.1"]
        for k, v in headers.items():
            req_lines.append(f"{k}: {v}")
        if raw_body_override is None and body and "Content-Length" not in headers:
            req_lines.append(f"Content-Length: {len(body)}")
        wire = ("\r\n".join(req_lines) + "\r\n\r\n").encode("iso-8859-1")
        wire += raw_body_override if raw_body_override is not None else body
        writer.write(wire)
        await writer.drain()

        status_line, resp_headers = await _read_http_head(reader)
        status_code = int(status_line.split(" ", 2)[1])
        if "chunked" in resp_headers.get("transfer-encoding", "").lower():
            resp_body = await _read_chunked_body(reader)
        elif "content-length" in resp_headers:
            resp_body = await asyncio.wait_for(
                reader.readexactly(int(resp_headers["content-length"])), timeout=3.0
            )
        else:
            resp_body = await asyncio.wait_for(reader.read(), timeout=3.0)
        return status_code, resp_headers, resp_body
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 1. Stdin Control Token (Never Argv) & 127.0.0.1:0 Bind
# ---------------------------------------------------------------------------


def test_proxy_token_from_stdin_and_never_in_argv() -> None:
    proxy_mod = _load_proxy()
    argv = proxy_mod.build_proxy_argv(target_port=4387)
    joined = " ".join(argv)
    assert "4387" in argv
    assert "token" not in joined.lower()
    assert CONTROL_TOKEN not in joined

    parsed_token = proxy_mod.read_control_token_from_stdin(io.StringIO(f"{CONTROL_TOKEN}\n"))
    assert parsed_token == CONTROL_TOKEN


# ---------------------------------------------------------------------------
# 2. Pre-Lock 503, Local /_edge_health & /_edge_lock One-Shot Semantics
# ---------------------------------------------------------------------------


def test_prelock_503_health_local_host_isolation_and_one_shot_lock() -> None:
    proxy_mod = _load_proxy()

    async def _run() -> None:
        upstream = _StubUpstreamServer()
        target_port = await upstream.start()
        proxy = proxy_mod.TunnelLoopbackProxy(target_port=target_port, control_token=CONTROL_TOKEN)
        proxy_port = await proxy.start()
        try:
            assert proxy.bound_host == "127.0.0.1"
            assert proxy_port > 0

            # Pre-lock: /_edge_health returns 200 locked=False
            code, _, body = await _send_raw_http(
                proxy_port, "GET", "/_edge_health", {"Host": f"127.0.0.1:{proxy_port}"}
            )
            assert code == 200
            assert json.loads(body) == {"ok": True, "locked": False}

            # Pre-lock: external host receives 503
            code, _, _ = await _send_raw_http(
                proxy_port, "GET", "/session/abc", {"Host": ALLOWED_HOST}
            )
            assert code == 503

            # Local host hitting non-control route receives 403
            code, _, _ = await _send_raw_http(
                proxy_port, "GET", "/session/abc", {"Host": f"127.0.0.1:{proxy_port}"}
            )
            assert code == 403

            # Lock with bad token -> 403
            lock_payload = json.dumps({"allowed_host": ALLOWED_HOST}).encode("utf-8")
            code, _, _ = await _send_raw_http(
                proxy_port,
                "POST",
                "/_edge_lock",
                {"Host": f"127.0.0.1:{proxy_port}", "X-Edge-Control-Token": "wrong-token"},
                lock_payload,
            )
            assert code == 403

            # Lock with wildcard '*' -> 400
            bad_wildcard = json.dumps({"allowed_host": "*"}).encode("utf-8")
            code, _, _ = await _send_raw_http(
                proxy_port,
                "POST",
                "/_edge_lock",
                {"Host": f"127.0.0.1:{proxy_port}", "X-Edge-Control-Token": CONTROL_TOKEN},
                bad_wildcard,
            )
            assert code == 400

            # Valid first lock -> 200
            code, _, body = await _send_raw_http(
                proxy_port,
                "POST",
                "/_edge_lock",
                {"Host": f"127.0.0.1:{proxy_port}", "X-Edge-Control-Token": CONTROL_TOKEN},
                lock_payload,
            )
            assert code == 200
            assert json.loads(body)["allowed_host"] == ALLOWED_HOST

            # Second lock -> 409 conflict
            code, _, _ = await _send_raw_http(
                proxy_port,
                "POST",
                "/_edge_lock",
                {"Host": f"127.0.0.1:{proxy_port}", "X-Edge-Control-Token": CONTROL_TOKEN},
                lock_payload,
            )
            assert code == 409

            # Post-lock /_edge_health reports locked=True
            code, _, body = await _send_raw_http(
                proxy_port, "GET", "/_edge_health", {"Host": f"127.0.0.1:{proxy_port}"}
            )
            assert code == 200
            assert json.loads(body) == {"ok": True, "locked": True}

            # Local host STILL blocked from non-control path after lock
            code, _, _ = await _send_raw_http(
                proxy_port, "GET", "/session/abc", {"Host": f"127.0.0.1:{proxy_port}"}
            )
            assert code == 403
        finally:
            await proxy.stop()
            await upstream.stop()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 3. Valid Rewrite, Foreign Host/Origin/Referer 403, WS 501, 413 & Chunked
# ---------------------------------------------------------------------------


def test_valid_rewrite_and_security_rejections_and_chunked() -> None:
    proxy_mod = _load_proxy()

    async def _run() -> None:
        upstream = _StubUpstreamServer()
        target_port = await upstream.start()
        proxy = proxy_mod.TunnelLoopbackProxy(
            target_port=target_port, control_token=CONTROL_TOKEN, max_body_bytes=128
        )
        proxy_port = await proxy.start()
        try:
            lock_body = json.dumps({"allowed_host": ALLOWED_HOST}).encode("utf-8")
            code, _, _ = await _send_raw_http(
                proxy_port,
                "POST",
                "/_edge_lock",
                {"Host": f"127.0.0.1:{proxy_port}", "X-Edge-Control-Token": CONTROL_TOKEN},
                lock_body,
            )
            assert code == 200

            # Valid request: rewritten Host/Origin/Referer, stripped X-Forwarded-*, Connection: close
            code, resp_headers, body = await _send_raw_http(
                proxy_port,
                "POST",
                "/session/abc",
                {
                    "Host": ALLOWED_HOST,
                    "Origin": f"https://{ALLOWED_HOST}",
                    "Referer": f"https://{ALLOWED_HOST}/session/abc?v=1",
                    "X-Forwarded-Host": "spoofed.example.com",
                    "X-Forwarded-Proto": "https",
                    "X-Forwarded-For": "203.0.113.10",
                    "Connection": "keep-alive",
                },
                b'{"hello": true}',
            )
            assert code == 200
            assert resp_headers.get("connection", "").lower() == "close"
            echoed = json.loads(body)
            hdrs = echoed["headers"]
            assert hdrs["host"] == f"127.0.0.1:{target_port}"
            assert hdrs["origin"] == f"http://127.0.0.1:{target_port}"
            assert hdrs["referer"] == f"http://127.0.0.1:{target_port}/session/abc?v=1"
            assert hdrs.get("connection", "").lower() == "close"
            assert not any(k.startswith("x-forwarded-") for k in hdrs)

            # Foreign Host -> 403
            code, _, _ = await _send_raw_http(
                proxy_port, "GET", "/session/abc", {"Host": "other.trycloudflare.com"}
            )
            assert code == 403

            # Foreign Origin -> 403
            code, _, _ = await _send_raw_http(
                proxy_port,
                "POST",
                "/session/abc",
                {"Host": ALLOWED_HOST, "Origin": "https://evil.com"},
                b"{}",
            )
            assert code == 403

            # Foreign Referer on POST -> 403
            code, _, _ = await _send_raw_http(
                proxy_port,
                "POST",
                "/session/abc",
                {"Host": ALLOWED_HOST, "Referer": "https://evil.com/csrf"},
                b"{}",
            )
            assert code == 403

            # WebSocket Upgrade -> 501
            code, _, _ = await _send_raw_http(
                proxy_port,
                "GET",
                "/session/abc",
                {"Host": ALLOWED_HOST, "Upgrade": "websocket", "Connection": "Upgrade"},
            )
            assert code == 501

            # Oversized body (> 128 bytes cap) -> 413
            code, _, _ = await _send_raw_http(
                proxy_port,
                "POST",
                "/session/abc",
                {"Host": ALLOWED_HOST, "Origin": f"https://{ALLOWED_HOST}"},
                b"x" * 200,
            )
            assert code == 413

            # Chunked request & chunked response passthrough
            chunked_wire = b"5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n"
            code, _, body = await _send_raw_http(
                proxy_port,
                "POST",
                "/chunked",
                {
                    "Host": ALLOWED_HOST,
                    "Origin": f"https://{ALLOWED_HOST}",
                    "Transfer-Encoding": "chunked",
                },
                raw_body_override=chunked_wire,
            )
            assert code == 200
            assert body == b"echo:hello world"
        finally:
            await proxy.stop()
            await upstream.stop()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 4. Unbuffered SSE Incremental Streaming & Disconnect Cleanup
# ---------------------------------------------------------------------------


def test_unbuffered_sse_streams_incrementally_and_cleans_up_on_disconnect() -> None:
    proxy_mod = _load_proxy()

    async def _run() -> None:
        upstream = _StubUpstreamServer()
        target_port = await upstream.start()
        proxy = proxy_mod.TunnelLoopbackProxy(target_port=target_port, control_token=CONTROL_TOKEN)
        proxy_port = await proxy.start()
        try:
            lock_body = json.dumps({"allowed_host": ALLOWED_HOST}).encode("utf-8")
            code, _, _ = await _send_raw_http(
                proxy_port,
                "POST",
                "/_edge_lock",
                {"Host": f"127.0.0.1:{proxy_port}", "X-Edge-Control-Token": CONTROL_TOKEN},
                lock_body,
            )
            assert code == 200

            reader, writer = await asyncio.open_connection("127.0.0.1", proxy_port)
            try:
                writer.write(
                    f"GET /events/key-1 HTTP/1.1\r\nHost: {ALLOWED_HOST}\r\nAccept: text/event-stream\r\n\r\n".encode(
                        "ascii"
                    )
                )
                await writer.drain()

                status_line, resp_headers = await _read_http_head(reader)
                assert status_line.startswith("HTTP/1.1 200")
                assert "text/event-stream" in resp_headers.get("content-type", "").lower()

                # First SSE event must arrive BEFORE second chunk is released (unbuffered!)
                first_chunk = await asyncio.wait_for(reader.readuntil(b"\n\n"), timeout=2.0)
                assert b"data: chunk-1" in first_chunk

                upstream.release_second_sse.set()
                second_chunk = await asyncio.wait_for(reader.readuntil(b"\n\n"), timeout=2.0)
                assert b"data: chunk-2" in second_chunk
            finally:
                writer.close()
                await writer.wait_closed()

            # Closing client connection must propagate disconnect to upstream SSE handler
            await asyncio.wait_for(upstream.sse_disconnected.wait(), timeout=2.0)
        finally:
            await proxy.stop()
            await upstream.stop()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 5. Target-Liveness Watchdog Detects Dead Target, Kills Cloudflared, Exits
# ---------------------------------------------------------------------------


def test_target_liveness_watchdog_triggers_cleanup_and_exits() -> None:
    guard_mod = _load_guard()
    proxy_mod = _load_proxy()

    async def _run() -> None:
        # Unit check on guard watchdog seam
        checks = [True, False, False]
        dead_events: List[str] = []

        async def _probe(_port: int) -> bool:
            return checks.pop(0) if checks else False

        triggered = await guard_mod.run_target_watchdog(
            target_port=4387,
            is_target_alive=_probe,
            on_target_dead=lambda: dead_events.append("dead"),
            interval=0.01,
            failure_threshold=2,
        )
        assert triggered is True
        assert dead_events == ["dead"]

        # Integration check: proxy stops and triggers cleanup callback with cloudflared_pid when target dies
        upstream = _StubUpstreamServer()
        target_port = await upstream.start()
        cleanup_fired = asyncio.Event()
        killed_pids: List[int] = []

        def _on_dead() -> None:
            if proxy.state.cloudflared_pid is not None:
                killed_pids.append(proxy.state.cloudflared_pid)
            cleanup_fired.set()

        proxy = proxy_mod.TunnelLoopbackProxy(
            target_port=target_port,
            control_token=CONTROL_TOKEN,
            watchdog_interval=0.04,
            watchdog_failures=2,
            on_target_dead=_on_dead,
            cloudflared_pid=77889,
        )
        await proxy.start()
        try:
            await asyncio.sleep(0.06)
            assert not cleanup_fired.is_set()
            # Kill target listener -> watchdog must detect dead target and clean up
            await upstream.stop()
            await asyncio.wait_for(cleanup_fired.wait(), timeout=2.0)
            assert killed_pids == [77889]
            await asyncio.sleep(0.05)
            assert proxy.is_running is False
        finally:
            await proxy.stop()
            await upstream.stop()

    asyncio.run(_run())
