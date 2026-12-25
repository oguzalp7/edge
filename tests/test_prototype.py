#!/usr/bin/env python3
"""
Hermetic RED Contract Tests for Session 3 — Slice 2.3:
Cross-OS lavish-axi prototype bridge (tools/brigade/prototype.py),
Windows .cmd/.bat node shim unwrapping (BatBadBut prevention),
npx/HTML artifact fallback, pure-Python session state reading, and CLI wiring.
"""

import argparse
import ast
import importlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


# ---------------------------------------------------------------------------
# Hermetic Helpers
# ---------------------------------------------------------------------------


def _load_prototype():
    return importlib.import_module("tools.brigade.prototype")


def _same_path(actual: str, expected: Path) -> bool:
    return os.path.normcase(os.path.realpath(actual)) == os.path.normcase(os.path.realpath(str(expected)))


def _make_fake_windows_npm_shim(tmp_path: Path, name: str, rel_script: str) -> Dict[str, Path]:
    bin_dir = tmp_path / "npm_bin"
    script_path = bin_dir / rel_script
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text("console.log('ok');\n", encoding="utf-8")

    node_exe = bin_dir / "node.exe"
    node_exe.write_text("fake-node", encoding="utf-8")

    cmd_path = bin_dir / f"{name}.cmd"
    win_rel = rel_script.replace("/", "\\")
    cmd_path.write_text(
        "@ECHO off\r\n"
        "GOTO :start\r\n"
        ":start\r\n"
        f'"%~dp0\\node.exe" "%~dp0\\{win_rel}" %*\r\n',
        encoding="utf-8",
    )
    return {"bin_dir": bin_dir, "cmd": cmd_path, "script": script_path, "node": node_exe}


# ---------------------------------------------------------------------------
# 1. Windows .cmd/.bat Node Shim Unwrapping (BatBadBut Prevention)
# ---------------------------------------------------------------------------


def test_resolve_safe_node_argv_unwraps_windows_cmd_and_bat_shims(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    proto = _load_prototype()
    shim = _make_fake_windows_npm_shim(tmp_path, "lavish-axi", "node_modules/lavish-axi/bin/cli.js")
    npx_shim = _make_fake_windows_npm_shim(tmp_path, "npx", "node_modules/npm/bin/npx-cli.js")

    # POSIX returns binary as-is
    with monkeypatch.context() as mp:
        mp.setattr(proto.os, "name", "posix")
        assert proto.resolve_safe_node_argv("/usr/local/bin/lavish-axi") == ["/usr/local/bin/lavish-axi"]
        assert proto.resolve_safe_node_argv(str(shim["cmd"])) == [str(shim["cmd"])]

    # Windows unwraps .cmd / .bat into [node.exe, target_script.js]
    with monkeypatch.context() as mp:
        mp.setattr(proto.os, "name", "nt")
        unwrapped = proto.resolve_safe_node_argv(str(shim["cmd"]), which_fn=lambda _n: str(shim["node"]))
        assert _same_path(unwrapped[0], shim["node"])
        assert _same_path(unwrapped[1], shim["script"])

        # .bat variant referencing %dp0% without tilde also unwraps cleanly
        bat_path = shim["bin_dir"] / "custom.bat"
        bat_path.write_text(
            '@echo off\r\n"%_prog%" "%dp0%\\node_modules\\npm\\bin\\npx-cli.js" %*\r\n',
            encoding="utf-8",
        )
        unwrapped_bat = proto.resolve_safe_node_argv(str(bat_path), which_fn=lambda _n: str(shim["node"]))
        assert _same_path(unwrapped_bat[0], shim["node"])
        assert _same_path(unwrapped_bat[1], npx_shim["script"])

        # Unresolvable .cmd without target script degrades safely to [cmd_path]
        broken_cmd = tmp_path / "broken.cmd"
        broken_cmd.write_text("@echo off\r\necho missing\r\n", encoding="utf-8")
        assert proto.resolve_safe_node_argv(str(broken_cmd), which_fn=lambda _n: str(shim["node"])) == [str(broken_cmd)]


# ---------------------------------------------------------------------------
# 2. Command Resolution Chain (lavish-axi -> npx -> artifact) & Path Formatting
# ---------------------------------------------------------------------------


def test_resolve_lavish_command_precedence_and_path_formatting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    proto = _load_prototype()
    shim = _make_fake_windows_npm_shim(tmp_path, "lavish-axi", "node_modules/lavish-axi/bin/cli.js")
    npx_shim = _make_fake_windows_npm_shim(tmp_path, "npx", "node_modules/npm/bin/npx-cli.js")

    # 1. Direct lavish-axi CLI found (unwrapped on Windows) + fallback to npx
    with monkeypatch.context() as mp:
        mp.setattr(proto.os, "name", "nt")
        mode_cli, argv_cli = proto.resolve_lavish_command(
            which_fn=lambda name: str(shim["cmd"]) if name == "lavish-axi" else (str(shim["node"]) if name == "node" else None)
        )
        assert mode_cli == "cli"
        assert _same_path(argv_cli[0], shim["node"])
        assert _same_path(argv_cli[1], shim["script"])

        # 2. Fallback to npx --yes lavish-axi
        mode_npx, argv_npx = proto.resolve_lavish_command(
            which_fn=lambda name: str(npx_shim["cmd"]) if name == "npx" else (str(npx_shim["node"]) if name == "node" else None)
        )
        assert mode_npx == "npx"
        assert argv_npx[-2:] == ["--yes", "lavish-axi"]
        assert _same_path(argv_npx[0], npx_shim["node"])

    # 3. Neither lavish-axi nor npx -> artifact fallback
    mode_art, argv_art = proto.resolve_lavish_command(which_fn=lambda _name: None)
    assert mode_art == "artifact"
    assert argv_art == []

    # 4. format_prototype_cli_arg keeps native paths on Windows/macOS/Linux and translates UNC WSL paths on Windows
    monkeypatch.setattr(proto, "detect_os_mode", lambda: "windows")
    win_html = "C:/work/app/.lavish/login.html"
    assert proto.format_prototype_cli_arg(win_html) == win_html
    assert proto.format_prototype_cli_arg("//wsl.localhost/Ubuntu/home/alice/app/.lavish/login.html") == (
        "/home/alice/app/.lavish/login.html"
    )

    monkeypatch.setattr(proto, "detect_os_mode", lambda: "macos")
    mac_html = tmp_path / ".lavish" / "login.html"
    assert proto.format_prototype_cli_arg(mac_html) == str(mac_html)


# ---------------------------------------------------------------------------
# 3. execute_prototype_action, Pure-Python State Reader & CLI Wiring
# ---------------------------------------------------------------------------


def test_execute_prototype_action_shell_false_metachar_safety_and_artifact_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    proto = _load_prototype()
    repo = tmp_path / "repo"
    lavish_dir = repo / ".lavish"
    lavish_dir.mkdir(parents=True)
    html_file = lavish_dir / "dashboard.html"
    html_file.write_text("<h1>Dashboard</h1>", encoding="utf-8")

    # 1. Missing / nonexistent file errors preserved (TestBrigadeCLIPrototype parity)
    rc_miss, _, err_miss = proto.execute_prototype_action(repo, "serve", None)
    assert rc_miss == 1 and err_miss
    rc_nofile, _, err_nofile = proto.execute_prototype_action(repo, "serve", ".lavish/missing.html")
    assert rc_nofile == 1 and err_nofile
    rc_poll_miss, _, _ = proto.execute_prototype_action(repo, "poll", None)
    assert rc_poll_miss == 1

    # 2. With Windows .cmd shim: list-form args, shell=False, metacharacters in --agent-reply intact
    shim = _make_fake_windows_npm_shim(tmp_path, "lavish-axi", "node_modules/lavish-axi/bin/cli.js")
    captured: List[Dict[str, Any]] = []

    def fake_subprocess_run(cmd, **kwargs):
        captured.append({"cmd": cmd, "kwargs": kwargs})
        return subprocess.CompletedProcess(cmd, 0, '{"session_ended": false}', "")

    with monkeypatch.context() as mp:
        mp.setattr(proto.os, "name", "nt")
        mp.setattr(proto, "detect_os_mode", lambda: "windows")
        mp.setattr(
            shutil,
            "which",
            lambda name: str(shim["cmd"]) if name == "lavish-axi" else (str(shim["node"]) if name == "node" else None),
        )
        mp.setattr(subprocess, "run", fake_subprocess_run)

        reply_payload = "Updated spacing && borders | contrast > 4.5 ^ 100% done"
        rc_poll, out_poll, _ = proto.execute_prototype_action(repo, "poll", ".lavish/dashboard.html", reply_payload)
        assert rc_poll == 0
        assert "session_ended" in out_poll
        assert len(captured) == 1
        invoked_cmd = captured[0]["cmd"]
        assert isinstance(invoked_cmd, list), "Prototype execution must use list-form argv, never shell strings"
        assert not captured[0]["kwargs"].get("shell", False)
        assert _same_path(invoked_cmd[0], shim["node"])
        assert "--agent-reply" in invoked_cmd
        reply_idx = invoked_cmd.index("--agent-reply") + 1
        assert invoked_cmd[reply_idx] == reply_payload

    # 3. Artifact fallback when neither lavish-axi nor npx exists (exit 0, file:// URI + human approval guidance)
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    captured.clear()

    rc_art, out_art, err_art = proto.execute_prototype_action(repo, "serve", ".lavish/dashboard.html")
    assert rc_art == 0, err_art
    assert captured == [], "Artifact fallback must not spawn subprocesses"
    assert "file://" in out_art
    assert "ask_question" in out_art.lower() or "approval" in out_art.lower()

    rc_art_stop, _, _ = proto.execute_prototype_action(repo, "stop")
    assert rc_art_stop == 0

    # 4. cmd_prototype CLI delegation works seamlessly
    brigade_cli = importlib.import_module("tools.brigade.cli")
    rc_cli = brigade_cli.cmd_prototype(
        argparse.Namespace(repo=str(repo), action="serve", file=".lavish/dashboard.html", agent_reply=None)
    )
    assert rc_cli == 0


def test_read_lavish_sessions_pure_python_without_subprocess(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    proto = _load_prototype()
    state_dir = tmp_path / ".lavish-axi"
    state_dir.mkdir(parents=True)
    state_file = state_dir / "state.json"

    assert proto.read_lavish_sessions(state_file) == []

    state_file.write_text(
        json.dumps(
            {
                "sessions": {
                    "sess-1": {
                        "file": "/work/.lavish/ui.html",
                        "status": "ended",
                        "endedAt": "2026-11-25T10:00:00Z",
                        "endedBy": "user",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    sessions = proto.read_lavish_sessions(state_file)
    assert len(sessions) == 1
    assert sessions[0]["id"] == "sess-1"
    assert sessions[0]["status"] == "ended"
    assert sessions[0]["endedBy"] == "user"

    # action="status" via execute_prototype_action reads Path.home()/.lavish-axi/state.json with 0 subprocess spawns
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("status action must not spawn python3 -c")),
    )
    rc_st, out_st, _ = proto.execute_prototype_action(tmp_path, "status")
    assert rc_st == 0
    parsed = json.loads(out_st)
    assert len(parsed) == 1 and parsed[0]["id"] == "sess-1"


# ---------------------------------------------------------------------------
# 4. Module Hygiene & Complexity Gate
# ---------------------------------------------------------------------------


def test_prototype_module_hygiene_sloc_cc_and_ontology_header() -> None:
    from tools.gate_cc import compute_source_max_cc, count_source_sloc

    proto_path = REPO_ROOT / "tools" / "brigade" / "prototype.py"
    assert proto_path.is_file(), "Missing tools/brigade/prototype.py"
    src = proto_path.read_text(encoding="utf-8")

    assert count_source_sloc(src, ".py") <= 180
    max_cc, fn_name = compute_source_max_cc(src, ".py")
    assert max_cc <= 10, f"prototype.py max CC exceeded 10: {fn_name}={max_cc}"

    top_30 = "\n".join(src.splitlines()[:30])
    for tag in ("@intent", "@concepts", "@invariants"):
        assert tag in top_30, f"prototype.py missing {tag} in top 30 lines"

    stdlib_names = sys.stdlib_module_names
    tree = ast.parse(src, filename=str(proto_path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                assert top in stdlib_names or top == "tools"
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            top = node.module.split(".")[0]
            assert top in stdlib_names or top == "tools"


# ---------------------------------------------------------------------------
# 5. S2 Contracts — CLI Flags, Dual-URL Policy, Fail-Open, Ref-Count, Stop, Status & WSL
# ---------------------------------------------------------------------------


def test_cli_prototype_tunnel_flags_and_cmd_dispatch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    parser_mod = importlib.import_module("tools.brigade.cli_ops.parser")
    qa_cmds = importlib.import_module("tools.brigade.cli_ops.qa_tier_cmds")

    parser = parser_mod.build_parser()

    ns_default = parser.parse_args(["prototype", str(tmp_path), "--action", "serve", "--file", ".lavish/a.html"])
    assert ns_default.tunnel is None

    ns_on = parser.parse_args(["prototype", str(tmp_path), "--action", "serve", "--file", ".lavish/a.html", "--tunnel"])
    assert ns_on.tunnel is True

    ns_off = parser.parse_args(
        ["prototype", str(tmp_path), "--action", "serve", "--file", ".lavish/a.html", "--no-tunnel"]
    )
    assert ns_off.tunnel is False

    # Mutually exclusive flags must fail-fast
    with pytest.raises(SystemExit):
        parser.parse_args(
            ["prototype", str(tmp_path), "--action", "serve", "--file", ".lavish/a.html", "--tunnel", "--no-tunnel"]
        )

    # cmd_prototype forwards tunnel_override to execute_prototype_action
    forwarded: List[Dict[str, Any]] = []

    def _fake_exec(**kwargs: Any):
        forwarded.append(kwargs)
        return 0, "{}", ""

    monkeypatch.setattr(qa_cmds, "execute_prototype_action", _fake_exec)
    assert qa_cmds.cmd_prototype(ns_on) == 0
    assert qa_cmds.cmd_prototype(ns_off) == 0
    assert qa_cmds.cmd_prototype(ns_default) == 0
    assert [call["tunnel_override"] for call in forwarded] == [True, False, None]


def test_serve_dual_url_policy_override_never_wildcard_and_artifact_no_tunnel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    proto = _load_prototype()
    tunnel_mod = importlib.import_module("tools.brigade.tunnel")
    env_mod = importlib.import_module("tools.common.env")

    repo = tmp_path / "repo"
    html = repo / ".lavish" / "card.html"
    html.parent.mkdir(parents=True)
    html.write_text("<h1>Card</h1>", encoding="utf-8")

    # Policy helper: CLI overrides MachineConfig.auto_tunnel
    monkeypatch.setenv("EDGE_HOME", str(tmp_path / "edge_home"))
    env_mod.save_machine_config(env_mod.MachineConfig(auto_tunnel=False))
    assert proto.resolve_tunnel_enabled(None) is False
    assert proto.resolve_tunnel_enabled(True) is True
    env_mod.save_machine_config(env_mod.MachineConfig(auto_tunnel=True))
    assert proto.resolve_tunnel_enabled(None) is True
    assert proto.resolve_tunnel_enabled(False) is False

    captured_env: List[Any] = []
    ensure_calls: List[Dict[str, Any]] = []

    def _fake_run(cmd, **kwargs):
        captured_env.append(kwargs.get("env"))
        payload = {
            "session": {
                "file": str(html),
                "url": "http://127.0.0.1:4387/session/key-xyz",
                "status": "open",
            },
            "next_step": "poll",
        }
        return subprocess.CompletedProcess(cmd, 0, json.dumps(payload), "")

    def _fake_ensure(port: int, session_key: str, file_path: str = "", **kwargs: Any):
        ensure_calls.append({"port": port, "session_key": session_key, "file_path": file_path, **kwargs})
        return tunnel_mod.TunnelResult(
            tunnel_status="active",
            local_url=kwargs.get("local_url", ""),
            public_url=f"https://quick-fox.trycloudflare.com/session/{session_key}",
            public_preview_label="[PUBLIC PREVIEW]",
            port=port,
            proxy_port=52000,
        )

    monkeypatch.setattr(proto, "resolve_lavish_command", lambda *_a, **_kw: ("cli", ["/usr/bin/lavish-axi"]))
    monkeypatch.setattr(subprocess, "run", _fake_run)
    monkeypatch.setattr(tunnel_mod, "ensure_tunnel_for_session", _fake_ensure)

    rc, out, err = proto.execute_prototype_action(repo, "serve", ".lavish/card.html", tunnel_override=True)
    assert rc == 0, err
    data = json.loads(out)
    assert data["local_url"] == "http://127.0.0.1:4387/session/key-xyz"
    assert data["public_url"] == "https://quick-fox.trycloudflare.com/session/key-xyz"
    assert data["public_preview_label"] == "[PUBLIC PREVIEW]"
    assert data["tunnel_status"] == "active"
    assert ensure_calls[0]["port"] == 4387
    assert ensure_calls[0]["session_key"] == "key-xyz"
    assert ensure_calls[0]["tunnel_enabled"] is True
    # Security invariant: NEVER set LAVISH_AXI_ALLOWED_HOSTS=*
    for env_dict in captured_env:
        assert not (isinstance(env_dict, dict) and env_dict.get("LAVISH_AXI_ALLOWED_HOSTS") == "*")

    # Artifact fallback mode NEVER spawns a tunnel
    ensure_calls.clear()
    monkeypatch.setattr(proto, "resolve_lavish_command", lambda *_a, **_kw: ("artifact", []))
    monkeypatch.setattr(proto, "probe_wsl_lavish", lambda *_a, **_kw: False)
    rc_art, out_art, _ = proto.execute_prototype_action(repo, "serve", ".lavish/card.html", tunnel_override=True)
    assert rc_art == 0
    assert json.loads(out_art)["mode"] == "artifact"
    assert ensure_calls == []


@pytest.mark.parametrize("fail_status", ["unavailable", "rate_limited", "error", "disabled"])
def test_serve_fail_open_statuses_return_exit_zero_with_local_url(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fail_status: str
) -> None:
    proto = _load_prototype()
    tunnel_mod = importlib.import_module("tools.brigade.tunnel")

    repo = tmp_path / "repo"
    html = repo / ".lavish" / "modal.html"
    html.parent.mkdir(parents=True)
    html.write_text("<p>Modal</p>", encoding="utf-8")

    local_url = "http://127.0.0.1:4387/session/sess-fo"
    monkeypatch.setattr(proto, "resolve_lavish_command", lambda *_a, **_kw: ("cli", ["/usr/bin/lavish-axi"]))
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(
            cmd,
            0,
            json.dumps({"session": {"file": str(html), "url": local_url, "status": "open"}}),
            "",
        ),
    )
    monkeypatch.setattr(
        tunnel_mod,
        "ensure_tunnel_for_session",
        lambda *a, **kw: tunnel_mod.TunnelResult(
            tunnel_status=fail_status,
            local_url=local_url,
            public_url=None,
            warning=f"status={fail_status}",
            port=4387,
        ),
    )

    rc, out, _ = proto.execute_prototype_action(
        repo, "serve", ".lavish/modal.html", tunnel_override=(fail_status != "disabled")
    )
    assert rc == 0
    parsed = json.loads(out)
    assert parsed["local_url"] == local_url
    assert parsed["tunnel_status"] == fail_status
    assert not parsed.get("public_url")


def test_two_session_ref_count_and_poll_auto_teardown_with_file_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    proto = _load_prototype()
    tunnel_mod = importlib.import_module("tools.brigade.tunnel")
    reg_mod = importlib.import_module("tools.brigade.tunnel_registry")

    monkeypatch.setenv("EDGE_HOME", str(tmp_path / "edge_home"))
    repo = tmp_path / "repo"
    f1 = repo / ".lavish" / "one.html"
    f2 = repo / ".lavish" / "two.html"
    f1.parent.mkdir(parents=True)
    f1.write_text("<h1>1</h1>", encoding="utf-8")
    f2.write_text("<h1>2</h1>", encoding="utf-8")

    proxy_spawns: List[int] = []
    cf_spawns: List[int] = []
    killed_pids: List[int] = []

    monkeypatch.setattr(tunnel_mod, "resolve_cloudflared_binary", lambda: "/usr/bin/cloudflared")
    monkeypatch.setattr(
        tunnel_mod,
        "start_proxy_process",
        lambda port, _tok: (proxy_spawns.append(port) or 8101, 58101),
    )
    monkeypatch.setattr(
        tunnel_mod,
        "spawn_cloudflared_process",
        lambda _bin, pport, timeout=15.0: (cf_spawns.append(pport) or 8102, "https://shared-owl.trycloudflare.com"),
    )
    monkeypatch.setattr(tunnel_mod, "lock_proxy_host", lambda *a, **kw: True)
    monkeypatch.setattr(tunnel_mod, "kill_process_tree", lambda pid: killed_pids.append(pid))
    monkeypatch.setattr(reg_mod, "is_pid_alive", lambda pid: pid in {8101, 8102})
    monkeypatch.setattr(reg_mod, "check_proxy_health", lambda port: port == 58101)
    monkeypatch.setattr(proto, "resolve_lavish_command", lambda *_a, **_kw: ("cli", ["/usr/bin/lavish-axi"]))

    responses = iter(
        [
            json.dumps({"session": {"file": str(f1), "url": "http://127.0.0.1:4387/session/s1", "status": "open"}}),
            json.dumps({"session": {"file": str(f2), "url": "http://127.0.0.1:4387/session/s2", "status": "open"}}),
            json.dumps({"session": {"file": str(f1), "url": "http://127.0.0.1:4387/session/s1", "session_ended": False}}),
            json.dumps({"session": {"file": str(f1), "url": "http://127.0.0.1:4387/session/s1", "session_ended": True}}),
            # Deliberately omit port, url, session_key, and file -> forces file_path fallback match!
            json.dumps({"session": {"status": "ended"}}),
        ]
    )
    monkeypatch.setattr(
        subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, next(responses), "")
    )

    rc1, out1, _ = proto.execute_prototype_action(repo, "serve", ".lavish/one.html", tunnel_override=True)
    rc2, out2, _ = proto.execute_prototype_action(repo, "serve", ".lavish/two.html", tunnel_override=True)
    assert rc1 == 0 and rc2 == 0
    assert json.loads(out1)["public_url"] == "https://shared-owl.trycloudflare.com/session/s1"
    assert json.loads(out2)["public_url"] == "https://shared-owl.trycloudflare.com/session/s2"
    assert len(proxy_spawns) == 1 and len(cf_spawns) == 1

    # Non-ended poll keeps both sessions and tunnel alive
    rc_p0, _, _ = proto.execute_prototype_action(repo, "poll", ".lavish/one.html")
    assert rc_p0 == 0 and killed_pids == []

    # Ending session 1 keeps tunnel alive for session 2
    rc_p1, _, _ = proto.execute_prototype_action(repo, "poll", ".lavish/one.html")
    assert rc_p1 == 0 and killed_pids == []
    assert list(reg_mod.load_registry()["4387"].sessions.keys()) == ["s2"]

    # Ending session 2 without port/key/file in poll JSON uses file_path fallback & tears down tunnel
    rc_p2, _, _ = proto.execute_prototype_action(repo, "poll", ".lavish/two.html")
    assert rc_p2 == 0
    assert set(killed_pids) == {8101, 8102}
    assert reg_mod.load_registry() == {}


def test_stop_teardown_honors_lavish_axi_port_and_default_4387(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    proto = _load_prototype()
    tunnel_mod = importlib.import_module("tools.brigade.tunnel")
    stopped_ports: List[int] = []

    monkeypatch.setattr(proto, "resolve_lavish_command", lambda *_a, **_kw: ("cli", ["/usr/bin/lavish-axi"]))
    monkeypatch.setattr(
        subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, '{"stopped": true}', "")
    )
    monkeypatch.setattr(tunnel_mod, "stop_tunnel_for_port", lambda port=4387, **kw: stopped_ports.append(port) or True)

    monkeypatch.delenv("LAVISH_AXI_PORT", raising=False)
    rc1, _, _ = proto.execute_prototype_action(tmp_path, "stop")
    assert rc1 == 0

    monkeypatch.setenv("LAVISH_AXI_PORT", "4399")
    rc2, _, _ = proto.execute_prototype_action(tmp_path, "stop")
    assert rc2 == 0
    assert stopped_ports == [4387, 4399]


def test_status_preserves_list_schema_reaps_orphans_and_attaches_tunnel_info(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    proto = _load_prototype()
    reg_mod = importlib.import_module("tools.brigade.tunnel_registry")

    monkeypatch.setenv("EDGE_HOME", str(tmp_path / "edge_home"))
    state_dir = tmp_path / "custom_lavish_state"
    state_dir.mkdir(parents=True)
    monkeypatch.setenv("LAVISH_AXI_STATE_DIR", str(state_dir))
    (state_dir / "state.json").write_text(
        json.dumps(
            {
                "sessions": {
                    "sess-live": {"file": "/work/live.html", "status": "open"},
                    "sess-ended": {"file": "/work/ended.html", "status": "ended", "endedBy": "user"},
                }
            }
        ),
        encoding="utf-8",
    )

    live_entry = reg_mod.TunnelEntry(
        port=4387,
        proxy_port=59001,
        proxy_pid=3001,
        cloudflared_pid=3002,
        public_base_url="https://bright-fox.trycloudflare.com",
        allowed_host="bright-fox.trycloudflare.com",
        sessions={"sess-live": "/work/live.html"},
    )
    dead_entry = reg_mod.TunnelEntry(
        port=4399,
        proxy_port=59099,
        proxy_pid=9991,
        cloudflared_pid=9992,
        public_base_url="https://dead-owl.trycloudflare.com",
        allowed_host="dead-owl.trycloudflare.com",
        sessions={"sess-orphan": "/work/orphan.html"},
    )
    reg_mod.save_registry({"4387": live_entry, "4399": dead_entry})
    monkeypatch.setattr(reg_mod, "is_pid_alive", lambda pid: pid in {3001, 3002})
    monkeypatch.setattr(reg_mod, "check_proxy_health", lambda port: port == 59001)

    rc, out, _ = proto.execute_prototype_action(tmp_path, "status")
    assert rc == 0
    parsed = json.loads(out)
    assert isinstance(parsed, list), "status MUST preserve top-level JSON list schema"
    by_id = {item["id"]: item for item in parsed}
    assert set(by_id.keys()) == {"sess-live", "sess-ended"}

    # Dead registry entry 4399 must be reaped
    assert list(reg_mod.load_registry().keys()) == ["4387"]

    # Active session receives enriched tunnel metadata
    live_tunnel = by_id["sess-live"].get("tunnel")
    assert isinstance(live_tunnel, dict)
    assert live_tunnel["public_url"] == "https://bright-fox.trycloudflare.com/session/sess-live"
    assert live_tunnel["public_base_url"] == "https://bright-fox.trycloudflare.com"
    assert live_tunnel["public_preview_label"] == "[PUBLIC PREVIEW]"
    assert live_tunnel["tunnel_status"] == "active"
    assert not by_id["sess-ended"].get("tunnel")


def test_read_lavish_sessions_honors_state_dir_env_and_windows_wsl_dispatch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    proto = _load_prototype()
    tunnel_mod = importlib.import_module("tools.brigade.tunnel")

    # 1) LAVISH_AXI_STATE_DIR override
    custom_dir = tmp_path / "lavish_env_state"
    custom_dir.mkdir(parents=True)
    (custom_dir / "state.json").write_text(
        json.dumps({"sessions": {"env-s1": {"file": "/work/env.html", "status": "open"}}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("LAVISH_AXI_STATE_DIR", str(custom_dir))
    sessions = proto.read_lavish_sessions()
    assert len(sessions) == 1 and sessions[0]["id"] == "env-s1"

    # 2) Windows caller targeting WSL-only lavish-axi dispatches via wsl (shell=False) + caller-namespace tunnel
    captured_cmds: List[Dict[str, Any]] = []
    ensure_ports: List[int] = []

    def _fake_which(name: str) -> str | None:
        return "C:/Windows/System32/wsl.exe" if name == "wsl" else None

    def _fake_run(cmd, **kwargs):
        captured_cmds.append({"cmd": cmd, "kwargs": kwargs})
        payload = {
            "session": {
                "file": "/home/alice/app/.lavish/view.html",
                "url": "http://127.0.0.1:4387/session/wsl-k1",
                "status": "open",
            }
        }
        return subprocess.CompletedProcess(cmd, 0, json.dumps(payload), "")

    def _fake_ensure(port: int, session_key: str, file_path: str = "", **kwargs: Any):
        ensure_ports.append(port)
        return tunnel_mod.TunnelResult(
            tunnel_status="active",
            local_url=kwargs.get("local_url", ""),
            public_url=f"https://wsl-bridge.trycloudflare.com/session/{session_key}",
            public_preview_label="[PUBLIC PREVIEW]",
            port=port,
            proxy_port=53333,
        )

    monkeypatch.setattr(proto, "detect_os_mode", lambda: "windows")
    monkeypatch.setenv("EDGE_WSL_DISTRO", "Ubuntu-24.04")
    monkeypatch.setattr(proto, "probe_wsl_lavish", lambda *_a, **_kw: True)
    monkeypatch.setattr(shutil, "which", _fake_which)
    monkeypatch.setattr(subprocess, "run", _fake_run)
    monkeypatch.setattr(tunnel_mod, "ensure_tunnel_for_session", _fake_ensure)
    monkeypatch.setattr(proto, "resolve_prototype_file", lambda _r, _f, must_exist=True: (
        "//wsl.localhost/Ubuntu-24.04/home/alice/app/.lavish/view.html",
        None,
    ))

    rc, out, err = proto.execute_prototype_action(
        Path("//wsl.localhost/Ubuntu-24.04/home/alice/app"),
        "serve",
        ".lavish/view.html",
        tunnel_override=True,
    )
    assert rc == 0, err
    assert len(captured_cmds) == 1
    cmd = captured_cmds[0]["cmd"]
    assert isinstance(cmd, list)
    assert not captured_cmds[0]["kwargs"].get("shell", False)
    assert "wsl" in cmd[0].lower()
    assert "-d" in cmd and "Ubuntu-24.04" in cmd
    assert "lavish-axi" in cmd
    assert "/home/alice/app/.lavish/view.html" in cmd
    # Tunnel runs in caller OS namespace targeting 127.0.0.1:4387 (WSL2 localhostForwarding)
    assert ensure_ports == [4387]
    assert json.loads(out)["public_url"] == "https://wsl-bridge.trycloudflare.com/session/wsl-k1"


# ---------------------------------------------------------------------------
# 6. S4 Contracts — TOON (lavish-axi 0.1.62 YAML-like) Parser & Enrichment
# ---------------------------------------------------------------------------


def _extract_toon_section(raw: str, section_name: str) -> Dict[str, str]:
    """Parse indented key: value entries under a top-level TOON section header."""
    in_section = False
    found = False
    fields: Dict[str, str] = {}
    for line in raw.splitlines():
        if not in_section:
            if line.strip() == f"{section_name}:" and not line.startswith((" ", "\t")):
                in_section = True
                found = True
            continue
        if not line.strip():
            continue
        if not line.startswith((" ", "\t")):
            break
        stripped = line.strip()
        if ":" in stripped:
            key, val = stripped.split(":", 1)
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                val = val[1:-1]
            fields[key.strip()] = val
    assert found, f"Expected top-level '{section_name}:' TOON section in output:\n{raw}"
    return fields


@pytest.mark.parametrize(
    ("url_line", "file_line", "expected_file"),
    [
        (
            '  url: "http://127.0.0.1:4387/session/2eba9a6ceac044c3"',
            "  file: /mnt/c/path/smoke.html",
            "/mnt/c/path/smoke.html",
        ),
        (
            "  url: http://127.0.0.1:4387/session/2eba9a6ceac044c3",
            '  file: "C:/path/smoke.html"',
            "/mnt/c/path/smoke.html",
        ),
    ],
    ids=["quoted-url-posix-file", "unquoted-url-windows-file"],
)
def test_toon_serve_active_tunnel_parses_quoted_and_unquoted_url_and_appends_block(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    url_line: str,
    file_line: str,
    expected_file: str,
) -> None:
    proto = _load_prototype()
    tunnel_mod = importlib.import_module("tools.brigade.tunnel")

    repo = tmp_path / "repo"
    html = repo / ".lavish" / "smoke.html"
    html.parent.mkdir(parents=True)
    html.write_text("<h1>Smoke</h1>", encoding="utf-8")

    local_url = "http://127.0.0.1:4387/session/2eba9a6ceac044c3"
    toon_stdout = "\n".join(
        [
            "session:",
            file_line,
            url_line,
            "  status: opened",
            'next_step: "Do not respond until polling completes."',
        ]
    )
    ensure_calls: List[Dict[str, Any]] = []

    def _fake_ensure(port: int, session_key: str, file_path: str = "", **kwargs: Any):
        ensure_calls.append({"port": port, "session_key": session_key, "file_path": file_path, **kwargs})
        return tunnel_mod.TunnelResult(
            tunnel_status="active",
            local_url=kwargs.get("local_url", ""),
            public_url=f"https://swift-fox.trycloudflare.com/session/{session_key}",
            public_preview_label="[PUBLIC PREVIEW]",
            port=port,
            proxy_port=52001,
        )

    monkeypatch.setattr(proto, "resolve_lavish_command", lambda *_a, **_kw: ("cli", ["/usr/bin/lavish-axi"]))
    monkeypatch.setattr(
        subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, toon_stdout, "")
    )
    monkeypatch.setattr(tunnel_mod, "ensure_tunnel_for_session", _fake_ensure)

    rc, out, err = proto.execute_prototype_action(repo, "serve", ".lavish/smoke.html", tunnel_override=True)
    assert rc == 0, err
    assert len(ensure_calls) == 1
    assert ensure_calls[0]["port"] == 4387
    assert ensure_calls[0]["session_key"] == "2eba9a6ceac044c3"
    assert ensure_calls[0]["file_path"] == expected_file
    assert ensure_calls[0]["local_url"] == local_url
    assert ensure_calls[0]["tunnel_enabled"] is True

    # Original TOON stdout preserved verbatim and tunnel: block appended
    assert out.startswith(toon_stdout), f"Original TOON stdout must be preserved verbatim:\n{out}"
    tunnel_fields = _extract_toon_section(out, "tunnel")
    assert tunnel_fields.get("local_url") == local_url
    assert tunnel_fields.get("public_url") == "https://swift-fox.trycloudflare.com/session/2eba9a6ceac044c3"
    assert tunnel_fields.get("public_preview_label") == "[PUBLIC PREVIEW]"
    assert tunnel_fields.get("tunnel_status") == "active"
    assert 'public_preview_label: "[PUBLIC PREVIEW]"' in out
    assert "tunnel_status: active" in out


@pytest.mark.parametrize(
    ("fail_status", "warning"),
    [
        ("unavailable", "cloudflared binary not found"),
        ("rate_limited", "cloudflare 429 rate limited"),
        ("disabled", None),
    ],
)
def test_toon_serve_fail_open_appends_tunnel_block_without_public_url(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fail_status: str,
    warning: Optional[str],
) -> None:
    proto = _load_prototype()
    tunnel_mod = importlib.import_module("tools.brigade.tunnel")

    repo = tmp_path / "repo"
    html = repo / ".lavish" / "smoke.html"
    html.parent.mkdir(parents=True)
    html.write_text("<h1>Smoke</h1>", encoding="utf-8")

    local_url = "http://127.0.0.1:4387/session/2eba9a6ceac044c3"
    toon_stdout = "\n".join(
        [
            "session:",
            "  file: /mnt/c/path/smoke.html",
            f'  url: "{local_url}"',
            "  status: opened",
            'next_step: "Do not respond..."',
        ]
    )

    monkeypatch.setattr(proto, "resolve_lavish_command", lambda *_a, **_kw: ("cli", ["/usr/bin/lavish-axi"]))
    monkeypatch.setattr(
        subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, toon_stdout, "")
    )
    monkeypatch.setattr(
        tunnel_mod,
        "ensure_tunnel_for_session",
        lambda *a, **kw: tunnel_mod.TunnelResult(
            tunnel_status=fail_status,
            local_url=local_url,
            public_url=None,
            warning=warning,
            port=4387,
        ),
    )

    rc, out, err = proto.execute_prototype_action(
        repo, "serve", ".lavish/smoke.html", tunnel_override=(fail_status != "disabled")
    )
    assert rc == 0, err
    assert out.startswith(toon_stdout)
    tunnel_fields = _extract_toon_section(out, "tunnel")
    assert tunnel_fields.get("local_url") == local_url
    assert tunnel_fields.get("tunnel_status") == fail_status
    assert "public_url" not in tunnel_fields
    assert "public_preview_label" not in tunnel_fields
    if warning is not None:
        assert tunnel_fields.get("tunnel_warning") == warning
    else:
        assert "tunnel_warning" not in tunnel_fields


@pytest.mark.parametrize(
    ("toon_stdout", "expected_file"),
    [
        (
            "\n".join(
                [
                    "session:",
                    "  file: C:/path/smoke.html",
                    "  status: feedback",
                    "  session_ended: true",
                    "  ended_by: user",
                    'prompts[1]: "Looks good!"',
                    'next_step: "Proceed."',
                ]
            ),
            "/mnt/c/path/smoke.html",
        ),
        (
            "\n".join(
                [
                    "session:",
                    "  file: /mnt/c/path/smoke.html",
                    "  status: ended",
                    "  ended_by: user",
                    'next_step: "Session ended."',
                ]
            ),
            "/mnt/c/path/smoke.html",
        ),
        (
            "\n".join(
                [
                    "session:",
                    "  status: ended",
                    "  ended_by: user",
                    'next_step: "Session ended without file field."',
                ]
            ),
            None,
        ),
    ],
    ids=["feedback-session-ended-true", "status-ended-with-file", "status-ended-fallback-html-file"],
)
def test_toon_poll_ended_triggers_release_with_normalized_file_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    toon_stdout: str,
    expected_file: Optional[str],
) -> None:
    proto = _load_prototype()
    tunnel_mod = importlib.import_module("tools.brigade.tunnel")
    paths_mod = importlib.import_module("tools.common.paths")

    repo = tmp_path / "repo"
    html = repo / ".lavish" / "smoke.html"
    html.parent.mkdir(parents=True)
    html.write_text("<h1>Smoke</h1>", encoding="utf-8")

    release_calls: List[Dict[str, Any]] = []

    def _fake_release(
        port: Optional[int] = None,
        session_key: Optional[str] = None,
        file_path: Optional[str] = None,
        **kwargs: Any,
    ) -> bool:
        release_calls.append({"port": port, "session_key": session_key, "file_path": file_path, **kwargs})
        return True

    monkeypatch.setattr(proto, "resolve_lavish_command", lambda *_a, **_kw: ("cli", ["/usr/bin/lavish-axi"]))
    monkeypatch.setattr(
        subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, toon_stdout, "")
    )
    monkeypatch.setattr(tunnel_mod, "release_tunnel_session", _fake_release)

    rc, out, err = proto.execute_prototype_action(repo, "poll", ".lavish/smoke.html")
    assert rc == 0, err
    assert out == toon_stdout
    assert len(release_calls) == 1
    assert release_calls[0]["port"] is None
    assert release_calls[0]["session_key"] is None
    expected_resolved = expected_file if expected_file is not None else paths_mod.to_wsl_path(str(html))
    assert release_calls[0]["file_path"] == expected_resolved


@pytest.mark.parametrize(
    "toon_stdout",
    [
        "\n".join(
            [
                "session:",
                "  file: /mnt/c/path/smoke.html",
                "  status: waiting",
                'next_step: "Keep polling until session_ended: true or status: ended appears."',
            ]
        ),
        "\n".join(
            [
                "session:",
                "  file: /mnt/c/path/smoke.html",
                "  status: feedback",
                'prompts[1]: "Please tweak padding."',
                'next_step: "Apply edits and keep polling until session_ended: true or status: ended."',
            ]
        ),
        "\n".join(
            [
                "session:",
                "  file: /mnt/c/path/smoke.html",
                "  status: feedback",
                "  session_ended: false",
                "prompts[1]:",
                "  session_ended: true",
                "  status: ended",
                'next_step: "Do not release on prose containing session_ended: true or status: ended."',
            ]
        ),
    ],
    ids=["waiting-with-prose", "feedback-without-ended-flag", "session-ended-false-with-nested-decoy"],
)
def test_toon_poll_not_ended_ignores_prose_substrings_and_does_not_release(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    toon_stdout: str,
) -> None:
    proto = _load_prototype()
    tunnel_mod = importlib.import_module("tools.brigade.tunnel")

    repo = tmp_path / "repo"
    html = repo / ".lavish" / "smoke.html"
    html.parent.mkdir(parents=True)
    html.write_text("<h1>Smoke</h1>", encoding="utf-8")

    release_calls: List[Dict[str, Any]] = []
    monkeypatch.setattr(proto, "resolve_lavish_command", lambda *_a, **_kw: ("cli", ["/usr/bin/lavish-axi"]))
    monkeypatch.setattr(
        subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, toon_stdout, "")
    )
    monkeypatch.setattr(
        tunnel_mod,
        "release_tunnel_session",
        lambda *a, **kw: release_calls.append({"args": a, "kwargs": kw}) or True,
    )

    rc, out, err = proto.execute_prototype_action(repo, "poll", ".lavish/smoke.html")
    assert rc == 0, err
    assert out == toon_stdout
    assert release_calls == [], f"Non-ended TOON poll must NOT release tunnel: {release_calls}"


def test_json_serve_and_poll_behavior_preserved_alongside_toon_support(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    proto = _load_prototype()
    tunnel_mod = importlib.import_module("tools.brigade.tunnel")

    repo = tmp_path / "repo"
    html = repo / ".lavish" / "json_parity.html"
    html.parent.mkdir(parents=True)
    html.write_text("<h1>JSON Parity</h1>", encoding="utf-8")

    local_url = "http://127.0.0.1:4387/session/json-k1"
    release_calls: List[Dict[str, Any]] = []
    responses = iter(
        [
            json.dumps({"session": {"file": str(html), "url": local_url, "status": "open"}}),
            json.dumps({"session": {"file": str(html), "status": "feedback", "session_ended": False}}),
            json.dumps({"session": {"file": str(html), "status": "feedback", "session_ended": True}}),
        ]
    )

    monkeypatch.setattr(proto, "resolve_lavish_command", lambda *_a, **_kw: ("cli", ["/usr/bin/lavish-axi"]))
    monkeypatch.setattr(
        subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, next(responses), "")
    )
    monkeypatch.setattr(
        tunnel_mod,
        "ensure_tunnel_for_session",
        lambda port, session_key, **_kw: tunnel_mod.TunnelResult(
            tunnel_status="active",
            local_url=local_url,
            public_url=f"https://json-parity.trycloudflare.com/session/{session_key}",
            public_preview_label="[PUBLIC PREVIEW]",
            port=port,
            proxy_port=52009,
        ),
    )
    monkeypatch.setattr(
        tunnel_mod,
        "release_tunnel_session",
        lambda **kw: release_calls.append(kw) or True,
    )

    rc_s, out_s, err_s = proto.execute_prototype_action(repo, "serve", ".lavish/json_parity.html", tunnel_override=True)
    assert rc_s == 0, err_s
    parsed = json.loads(out_s)
    assert parsed["local_url"] == local_url
    assert parsed["public_url"] == "https://json-parity.trycloudflare.com/session/json-k1"
    assert parsed["public_preview_label"] == "[PUBLIC PREVIEW]"
    assert parsed["tunnel_status"] == "active"

    rc_p1, _, _ = proto.execute_prototype_action(repo, "poll", ".lavish/json_parity.html")
    assert rc_p1 == 0 and release_calls == []

    rc_p2, _, _ = proto.execute_prototype_action(repo, "poll", ".lavish/json_parity.html")
    assert rc_p2 == 0 and len(release_calls) == 1

