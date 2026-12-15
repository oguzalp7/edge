#!/usr/bin/env python3
"""
Validating-rewrite loopback asyncio HTTP/SSE proxy for Lavish quick tunnels.
@intent Bind 127.0.0.1:0, enforce TunnelProxyGuard rules, and stream HTTP/SSE
@concepts cross-os-visual-bridge, atomic-state-store, managed-lavish-tunnel
@invariants [INV-BRIGADE-MANAGED-TUNNEL]
"""

import argparse
import asyncio
import json
import os
import signal
import subprocess
import sys
from typing import Any, Callable, Dict, List, Optional, TextIO, Tuple

from tools.brigade.tunnel_proxy_guard import (
    MAX_BODY_BYTES,
    MAX_HEADER_BYTES,
    ProxyGuardState,
    is_local_host,
    lock_host,
    rewrite_upstream_headers,
    run_target_watchdog,
    validate_proxy_request,
)


def build_proxy_argv(target_port: int) -> List[str]:
    """Build subprocess argv for proxy worker without placing control token in argv."""
    return [
        sys.executable,
        "-m",
        "tools.brigade.tunnel_proxy",
        "--target-port",
        str(int(target_port)),
    ]


def read_control_token_from_stdin(stdin_stream: Optional[TextIO] = None) -> str:
    """Read control token from stdin pipe so secrets never appear in process argv."""
    stream = stdin_stream if stdin_stream is not None else sys.stdin
    token = stream.readline().strip()
    if not token:
        raise ValueError("Control token missing on stdin")
    return token


async def _tcp_target_alive(port: int) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), timeout=0.5)
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        return True
    except Exception:
        return False


def _parse_header_block(raw_head: bytes) -> Tuple[str, List[Tuple[str, str]], Dict[str, str]]:
    text = raw_head.decode("iso-8859-1")
    lines = text.split("\r\n")
    first_line = lines[0]
    headers: List[Tuple[str, str]] = []
    lower_map: Dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            key, val = line.split(":", 1)
            k_clean, v_clean = key.strip(), val.strip()
            headers.append((k_clean, v_clean))
            lower_map[k_clean.lower()] = v_clean
    return first_line, headers, lower_map


def _parse_request_line(first_line: str) -> Tuple[str, str, str]:
    parts = first_line.split(" ", 2)
    method = parts[0] if len(parts) > 0 else ""
    path = parts[1] if len(parts) > 1 else "/"
    version = parts[2] if len(parts) > 2 else "HTTP/1.1"
    return method, path, version


async def _read_head_bytes(reader: asyncio.StreamReader, max_bytes: int) -> Optional[bytes]:
    try:
        raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10.0)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError):
        return None
    if len(raw) > max_bytes:
        return None
    return raw[:-4]


async def _send_json_response(
    writer: asyncio.StreamWriter, status: int, payload: Dict[str, Any]
) -> None:
    body = json.dumps(payload).encode("utf-8")
    reason = {200: "OK", 400: "Bad Request", 403: "Forbidden", 409: "Conflict"}.get(status, "Error")
    head = (
        f"HTTP/1.1 {status} {reason}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii")
    writer.write(head + body)
    await writer.drain()


async def _send_text_error(writer: asyncio.StreamWriter, status: int, message: str) -> None:
    body = message.encode("utf-8")
    head = (
        f"HTTP/1.1 {status} Error\r\n"
        f"Content-Type: text/plain\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii")
    writer.write(head + body)
    await writer.drain()


async def _read_chunked_wire(
    reader: asyncio.StreamReader, max_body_bytes: int
) -> Optional[bytes]:
    wire_parts: List[bytes] = []
    decoded_len = 0
    while True:
        size_line = await reader.readline()
        wire_parts.append(size_line)
        size = int(size_line.strip().split(b";", 1)[0], 16)
        if size == 0:
            trailer = await reader.readline()
            wire_parts.append(trailer)
            return b"".join(wire_parts)
        decoded_len += size
        if decoded_len > max_body_bytes:
            return None
        chunk = await reader.readexactly(size)
        crlf = await reader.readexactly(2)
        wire_parts.extend((chunk, crlf))


async def _read_request_body(
    reader: asyncio.StreamReader,
    lower_headers: Dict[str, str],
    max_body_bytes: int,
) -> Tuple[bool, bytes]:
    if "chunked" in lower_headers.get("transfer-encoding", "").lower():
        wire = await _read_chunked_wire(reader, max_body_bytes)
        return (wire is not None), (wire or b"")
    raw_len = lower_headers.get("content-length", "0") or "0"
    length = int(raw_len)
    if length < 0 or length > max_body_bytes:
        return False, b""
    if length == 0:
        return True, b""
    return True, await reader.readexactly(length)


def _format_http_head(
    first_line: str, headers: List[Tuple[str, str]], force_close: bool
) -> bytes:
    lines = [first_line]
    for key, val in headers:
        if force_close and key.lower() == "connection":
            continue
        lines.append(f"{key}: {val}")
    if force_close:
        lines.append("Connection: close")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("iso-8859-1")


async def _pump_sse_stream(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    up_reader: asyncio.StreamReader,
) -> None:
    async def _forward_upstream() -> None:
        while True:
            chunk = await up_reader.read(4096)
            if not chunk:
                break
            client_writer.write(chunk)
            await client_writer.drain()

    async def _watch_client_close() -> None:
        while True:
            data = await client_reader.read(16)
            if not data:
                break

    tasks = [
        asyncio.create_task(_forward_upstream()),
        asyncio.create_task(_watch_client_close()),
    ]
    _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for task in pending:
        task.cancel()


async def _forward_standard_body(
    client_writer: asyncio.StreamWriter,
    up_reader: asyncio.StreamReader,
    resp_headers: Dict[str, str],
) -> None:
    if "chunked" in resp_headers.get("transfer-encoding", "").lower():
        wire = await _read_chunked_wire(up_reader, MAX_BODY_BYTES)
        if wire:
            client_writer.write(wire)
            await client_writer.drain()
        return
    if "content-length" in resp_headers:
        remaining = int(resp_headers["content-length"])
        while remaining > 0:
            chunk = await up_reader.read(min(16384, remaining))
            if not chunk:
                break
            client_writer.write(chunk)
            await client_writer.drain()
            remaining -= len(chunk)
        return
    while True:
        chunk = await up_reader.read(16384)
        if not chunk:
            break
        client_writer.write(chunk)
        await client_writer.drain()


class TunnelLoopbackProxy:
    """Asyncio loopback proxy bound to 127.0.0.1:0 enforcing TunnelProxyGuard."""

    def __init__(
        self,
        target_port: int,
        control_token: str,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        max_header_bytes: int = MAX_HEADER_BYTES,
        max_body_bytes: int = MAX_BODY_BYTES,
        watchdog_interval: Optional[float] = None,
        watchdog_failures: int = 2,
        on_target_dead: Optional[Callable[[], Any]] = None,
        cloudflared_pid: Optional[int] = None,
    ) -> None:
        self.bound_host = host
        self.bound_port = port
        self.max_header_bytes = max_header_bytes
        self.max_body_bytes = max_body_bytes
        self.watchdog_interval = watchdog_interval
        self.watchdog_failures = watchdog_failures
        self._on_target_dead = on_target_dead
        self.state = ProxyGuardState(
            control_token=control_token,
            target_port=target_port,
            cloudflared_pid=cloudflared_pid,
        )
        self.is_running = False
        self._server: Optional[asyncio.base_events.Server] = None
        self._stop_event = asyncio.Event()
        self._watchdog_task: Optional[asyncio.Task[bool]] = None

    async def start(self) -> int:
        """Start listening on loopback and return bound ephemeral port."""
        self._stop_event.clear()
        self._server = await asyncio.start_server(
            self._handle_client,
            self.bound_host,
            self.bound_port,
            limit=self.max_header_bytes,
        )
        sock = self._server.sockets[0]
        self.bound_port = int(sock.getsockname()[1])
        self.is_running = True
        if self.watchdog_interval is not None:
            self._watchdog_task = asyncio.create_task(self._run_watchdog())
        return self.bound_port

    async def stop(self) -> None:
        """Stop proxy server and cancel target-liveness watchdog."""
        self.is_running = False
        self._stop_event.set()
        if self._watchdog_task is not None and not self._watchdog_task.done():
            if asyncio.current_task() is not self._watchdog_task:
                self._watchdog_task.cancel()
                try:
                    await self._watchdog_task
                except asyncio.CancelledError:
                    pass
        if self._server is not None:
            self._server.close()
            try:
                await self._server.wait_closed()
            except Exception:
                pass
            self._server = None

    async def _run_watchdog(self) -> bool:
        async def _handle_dead() -> None:
            if self._on_target_dead is not None:
                res = self._on_target_dead()
                if asyncio.iscoroutine(res):
                    await res
            self.is_running = False
            self._stop_event.set()
            if self._server is not None:
                self._server.close()

        return await run_target_watchdog(
            target_port=self.state.target_port,
            is_target_alive=_tcp_target_alive,
            on_target_dead=_handle_dead,
            interval=self.watchdog_interval or 2.0,
            failure_threshold=self.watchdog_failures,
            stop_event=self._stop_event,
        )

    async def _handle_control_route(
        self,
        method: str,
        path: str,
        lower_headers: Dict[str, str],
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> bool:
        if path == "/_edge_health" and method == "GET":
            await _send_json_response(
                writer, 200, {"ok": True, "locked": self.state.allowed_host is not None}
            )
            return True
        if path == "/_edge_lock" and method == "POST":
            ok, body = await _read_request_body(reader, lower_headers, self.max_body_bytes)
            if not ok:
                await _send_text_error(writer, 413, "Payload too large")
                return True
            try:
                parsed = json.loads(body.decode("utf-8") or "{}")
            except Exception:
                await _send_json_response(writer, 400, {"error": "invalid_json"})
                return True
            token = lower_headers.get("x-edge-control-token", "")
            status, resp = lock_host(
                self.state,
                token,
                str(parsed.get("allowed_host", "")),
                parsed.get("cloudflared_pid"),
            )
            await _send_json_response(writer, status, resp)
            return True
        return False

    async def _forward_to_upstream(
        self,
        method: str,
        path: str,
        version: str,
        raw_headers: List[Tuple[str, str]],
        lower_headers: Dict[str, str],
        body: bytes,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> None:
        is_sse_req = path.startswith("/events/") or "text/event-stream" in lower_headers.get(
            "accept", ""
        ).lower()
        rewritten = rewrite_upstream_headers(raw_headers, self.state.target_port, is_sse=is_sse_req)
        up_reader, up_writer = await asyncio.open_connection("127.0.0.1", self.state.target_port)
        try:
            up_writer.write(_format_http_head(f"{method} {path} {version}", rewritten, False) + body)
            await up_writer.drain()
            raw_resp_head = await _read_head_bytes(up_reader, self.max_header_bytes)
            if raw_resp_head is None:
                await _send_text_error(client_writer, 502, "Bad gateway")
                return
            status_line, resp_headers, resp_lower = _parse_header_block(raw_resp_head)
            is_sse_resp = "text/event-stream" in resp_lower.get("content-type", "").lower()
            client_writer.write(_format_http_head(status_line, resp_headers, force_close=not is_sse_resp))
            await client_writer.drain()
            if is_sse_resp:
                await _pump_sse_stream(client_reader, client_writer, up_reader)
            else:
                await _forward_standard_body(client_writer, up_reader, resp_lower)
        finally:
            up_writer.close()
            try:
                await up_writer.wait_closed()
            except Exception:
                pass

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            raw_head = await _read_head_bytes(reader, self.max_header_bytes)
            if raw_head is None:
                return
            first_line, raw_headers, lower_headers = _parse_header_block(raw_head)
            method, path, version = _parse_request_line(first_line)
            if is_local_host(lower_headers.get("host", "")):
                if await self._handle_control_route(method, path, lower_headers, reader, writer):
                    return
            rejection = validate_proxy_request(self.state, method, path, lower_headers)
            if rejection is not None:
                await _send_text_error(writer, rejection[0], rejection[1])
                return
            ok, body = await _read_request_body(reader, lower_headers, self.max_body_bytes)
            if not ok:
                await _send_text_error(writer, 413, "Payload too large")
                return
            await self._forward_to_upstream(
                method, path, version, raw_headers, lower_headers, body, reader, writer
            )
        except Exception:
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass


def _kill_pid_tree(pid: Optional[int]) -> None:
    if pid is None or pid <= 0:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
        return
    try:
        os.killpg(pid, signal.SIGTERM)
    except OSError:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


def main() -> int:
    """CLI entrypoint for standalone proxy worker reading control token from stdin."""
    parser = argparse.ArgumentParser(description="Lavish loopback validating-rewrite proxy")
    parser.add_argument("--target-port", type=int, required=True)
    args = parser.parse_args()
    token = read_control_token_from_stdin()
    proxy_holder: List[TunnelLoopbackProxy] = []

    def _on_target_dead() -> None:
        if proxy_holder:
            _kill_pid_tree(proxy_holder[0].state.cloudflared_pid)

    proxy = TunnelLoopbackProxy(
        target_port=args.target_port,
        control_token=token,
        watchdog_interval=5.0,
        on_target_dead=_on_target_dead,
    )
    proxy_holder.append(proxy)

    async def _serve() -> None:
        port = await proxy.start()
        sys.stdout.write(json.dumps({"proxy_port": port, "pid": os.getpid()}) + "\n")
        sys.stdout.flush()
        await proxy._stop_event.wait()

    asyncio.run(_serve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
