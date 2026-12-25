#!/usr/bin/env python3
"""
RED Regression Tests for Issue #25:
Native Windows Hook & CLI UTF-8 / Legacy Codepage Protection.

Covers:
  - hooks/dispatch.py & hooks/dispatch.cmd pre_tool (❌ deny) and pre_invocation (🚨 injectSteps)
    under Windows legacy codepage (PYTHONUTF8 & PYTHONIOENCODING unset) on piped stdin/stdout.
  - UTF-8 Turkish + emoji stdin payloads ("şğüöçıİ 🚀") without crash or mojibake.
  - Windows batch launcher contracts (PYTHONUTF8=1, LF on hooks/dispatch.cmd,
    CRLF on bin/*.cmd, zero goto/labels).
  - tools/common/console.py setup_utf8_console() reconfiguring stdin/stdout/stderr,
    all CLI entrypoints invoking UTF-8 setup, and live piped CLI execution.
"""

import ast
import io
import json
import os
import re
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


def _make_legacy_win_env(tmp_path: Path, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Build a hermetic subprocess env with PYTHONUTF8 & PYTHONIOENCODING stripped."""
    edge_home = tmp_path / "edge_home"
    antigravity_dir = tmp_path / "antigravity"
    stations_file = antigravity_dir / "edge_active_stations.json"
    sessions_dir = antigravity_dir / "edge_active_sessions"
    plugin_data = tmp_path / "plugin_data"
    fake_profile = tmp_path / "userprofile"

    for directory in (edge_home, antigravity_dir, plugin_data, fake_profile):
        directory.mkdir(parents=True, exist_ok=True)

    # Pin python_exe.txt in isolated PLUGIN_DATA so dispatch.cmd uses this exact interpreter.
    (plugin_data / "python_exe.txt").write_text(f"{sys.executable}\n", encoding="utf-8")

    env = os.environ.copy()
    for key in (
        "PYTHONUTF8",
        "PYTHONIOENCODING",
        "EDGE_HOOKS",
        "EDGE_AFK",
        "EDGE_AFK_MODE",
        "EDGE_WSL_DISTRO",
        "NO_MISTAKES",
        "NO_MISTAKES_RUN",
        "NO_MISTAKES_STEP",
        "WSL_DISTRO_NAME",
    ):
        env.pop(key, None)

    existing_pypath = env.get("PYTHONPATH", "")
    pypath = f"{REPO_ROOT}{os.pathsep}{existing_pypath}" if existing_pypath else str(REPO_ROOT)

    env.update(
        {
            "PLUGIN_ROOT": str(REPO_ROOT),
            "PLUGIN_DATA": str(plugin_data),
            "EDGE_HOME": str(edge_home),
            "EDGE_ANTIGRAVITY_DIR": str(antigravity_dir),
            "EDGE_ACTIVE_STATIONS_FILE": str(stations_file),
            "EDGE_ACTIVE_SESSIONS_DIR": str(sessions_dir),
            "USERPROFILE": str(fake_profile),
            "PYTHONPATH": pypath,
        }
    )
    if extra:
        env.update(extra)
    return env


def _write_orchestrator_transcript(tmp_path: Path, name: str, user_content: str) -> Path:
    tp = tmp_path / name
    step = {
        "step_index": 0,
        "type": "USER_INPUT",
        "source": "USER_EXPLICIT",
        "content": user_content,
    }
    tp.write_text(json.dumps(step, ensure_ascii=False) + "\n", encoding="utf-8")
    return tp


def _run_dispatch(
    runner: str,
    mode: str,
    payload: Dict[str, Any],
    env: Dict[str, str],
    cwd: Path,
) -> subprocess.CompletedProcess[bytes]:
    if runner == "dispatch.py":
        cmd = [sys.executable, str(REPO_ROOT / "hooks" / "dispatch.py"), mode]
    elif runner == "dispatch.cmd":
        cmd = ["cmd.exe", "/c", str(REPO_ROOT / "hooks" / "dispatch.cmd"), mode]
    else:
        raise ValueError(f"Unsupported runner: {runner}")

    raw_stdin = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        input=raw_stdin,
        capture_output=True,
    )


def _decode_json_stdout(proc: subprocess.CompletedProcess[bytes], label: str) -> Dict[str, Any]:
    stderr_text = proc.stderr.decode("utf-8", errors="replace")
    assert proc.returncode == 0, f"{label} exited with {proc.returncode}; stderr={stderr_text!r}"
    stdout_text = proc.stdout.decode("utf-8").strip()
    assert stdout_text, f"{label} produced empty stdout; stderr={stderr_text!r}"
    return json.loads(stdout_text)


# ---------------------------------------------------------------------------
# Group A: pre_tool Legacy Codepage Protection (❌ deny must not crash or fail-open)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="Windows legacy codepage regression")
@pytest.mark.parametrize("runner", ["dispatch.py", "dispatch.cmd"])
@pytest.mark.parametrize(
    "case_id,tool_call",
    [
        (
            "orchestrator_write_src",
            {"name": "write_file", "args": {"Path": "src/app.py", "Content": "x = 1\n"}},
        ),
        (
            "ps51_chaining_operator",
            {"name": "run_command", "args": {"CommandLine": "git status && pytest"}},
        ),
    ],
)
def test_dispatch_pre_tool_deny_emoji_without_pythonutf8(
    tmp_path: Path,
    runner: str,
    case_id: str,
    tool_call: Dict[str, Any],
) -> None:
    env = _make_legacy_win_env(tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    tp = _write_orchestrator_transcript(tmp_path, f"{case_id}.jsonl", "/edge-orchestrator run")

    payload = {
        "conversationId": f"win-utf8-{runner}-{case_id}",
        "lastUserInput": "/edge-orchestrator run",
        "transcriptPath": str(tp),
        "cwd": str(workspace),
        "toolCall": tool_call,
    }
    proc = _run_dispatch(runner, "pre_tool", payload, env, workspace)
    data = _decode_json_stdout(proc, f"{runner} pre_tool ({case_id})")

    assert data.get("decision") == "deny", (
        f"{runner} failed open or did not deny on {case_id}: {data!r}"
    )
    assert "❌" in str(data.get("reason", "")), f"Expected '❌' in deny reason: {data!r}"


# ---------------------------------------------------------------------------
# Group B: pre_invocation (🚨) & UTF-8 Turkish+Emoji Stdin Payloads
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="Windows legacy codepage regression")
@pytest.mark.parametrize("runner", ["dispatch.py", "dispatch.cmd"])
def test_dispatch_pre_invocation_emoji_without_pythonutf8(tmp_path: Path, runner: str) -> None:
    env = _make_legacy_win_env(tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    tp = _write_orchestrator_transcript(tmp_path, "pre_inv.jsonl", "/edge-orchestrator start")

    payload = {
        "conversationId": f"win-utf8-preinv-{runner}",
        "lastUserInput": "/edge-orchestrator start",
        "transcriptPath": str(tp),
        "cwd": str(workspace),
    }
    proc = _run_dispatch(runner, "pre_invocation", payload, env, workspace)
    data = _decode_json_stdout(proc, f"{runner} pre_invocation")

    steps = data.get("injectSteps", [])
    assert isinstance(steps, list) and len(steps) >= 1, f"Expected non-empty injectSteps: {data!r}"
    joined = json.dumps(steps, ensure_ascii=False)
    assert "🚨" in joined, f"Expected '🚨' in pre_invocation injectSteps: {joined!r}"
    assert "EDGE ORCHESTRATOR ENFORCED" in joined


@pytest.mark.skipif(sys.platform != "win32", reason="Windows legacy codepage regression")
@pytest.mark.parametrize("runner", ["dispatch.py", "dispatch.cmd"])
def test_dispatch_turkish_and_emoji_utf8_stdin_without_pythonutf8(tmp_path: Path, runner: str) -> None:
    env = _make_legacy_win_env(tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    sample = "şğüöçıİ 🚀"
    tp = _write_orchestrator_transcript(tmp_path, "tr_emoji.jsonl", f"/edge-orchestrator {sample}")

    # 1. pre_tool deny with Turkish + emoji UTF-8 stdin payload
    deny_payload = {
        "conversationId": f"win-utf8-tr-deny-{runner}",
        "lastUserInput": f"/edge-orchestrator {sample}",
        "transcriptPath": str(tp),
        "cwd": str(workspace),
        "toolCall": {
            "name": "write_file",
            "args": {"Path": "src/app.py", "Content": f"msg = '{sample}'\n"},
        },
    }
    deny_proc = _run_dispatch(runner, "pre_tool", deny_payload, env, workspace)
    deny_data = _decode_json_stdout(deny_proc, f"{runner} pre_tool turkish+emoji deny")
    assert deny_data.get("decision") == "deny"
    assert "❌" in str(deny_data.get("reason", ""))

    # 2. pre_tool swarm add round-trips Turkish + emoji stdin payload verbatim (no mojibake)
    swarm_payload = {
        "conversationId": f"win-utf8-tr-swarm-{runner}",
        "lastUserInput": f"/edge-orchestrator {sample}",
        "transcriptPath": str(tp),
        "cwd": str(workspace),
        "toolCall": {
            "name": "swarm",
            "args": {"action": "add", "name": "coder", "brief": f"Implement {sample}"},
        },
    }
    swarm_proc = _run_dispatch(runner, "pre_tool", swarm_payload, env, workspace)
    swarm_data = _decode_json_stdout(swarm_proc, f"{runner} pre_tool turkish+emoji swarm")
    assert swarm_data.get("decision") == "allow"
    overwritten_brief = swarm_data.get("overwrite", {}).get("brief", "")
    assert sample in overwritten_brief, (
        f"Expected UTF-8 payload {sample!r} preserved verbatim without mojibake, got: {overwritten_brief!r}"
    )

    # 3. pre_invocation with Turkish + emoji UTF-8 stdin payload
    inv_payload = {
        "conversationId": f"win-utf8-tr-inv-{runner}",
        "lastUserInput": f"/edge-orchestrator {sample}",
        "transcriptPath": str(tp),
        "cwd": str(workspace),
    }
    inv_proc = _run_dispatch(runner, "pre_invocation", inv_payload, env, workspace)
    inv_data = _decode_json_stdout(inv_proc, f"{runner} pre_invocation turkish+emoji")
    assert len(inv_data.get("injectSteps", [])) >= 1
    assert "🚨" in json.dumps(inv_data["injectSteps"], ensure_ascii=False)


# ---------------------------------------------------------------------------
# Group C: Windows Batch Launcher Contracts (PYTHONUTF8=1, EOL, Zero Labels)
# ---------------------------------------------------------------------------


def _assert_no_batch_goto_or_labels(batch_text: str, rel_path: str) -> None:
    assert not re.search(r"(?im)\bgoto\b", batch_text), f"{rel_path} must have ZERO 'goto' statements"
    assert not re.search(r"(?im)\bcall\s+:", batch_text), f"{rel_path} must have ZERO 'call :label' statements"
    assert not re.search(r"(?m)^\s*:[A-Za-z0-9_.-]+", batch_text), f"{rel_path} must have ZERO ':label' lines"


def test_dispatch_cmd_sets_pythonutf8_preserves_lf_and_zero_labels() -> None:
    cmd_path = REPO_ROOT / "hooks" / "dispatch.cmd"
    raw_bytes = cmd_path.read_bytes()
    assert b"\r\n" not in raw_bytes and b"\r" not in raw_bytes, "hooks/dispatch.cmd must remain LF-only"

    text = raw_bytes.decode("utf-8")
    match = re.search(r"^:\s*<<\s*['\"]?CMDBLOCK['\"]?\n(.*?)^CMDBLOCK\s*$", text, re.MULTILINE | re.DOTALL)
    assert match is not None, "hooks/dispatch.cmd must keep ': << CMDBLOCK' ... 'CMDBLOCK' polyglot header"
    win_block = match.group(1)

    assert re.search(r'(?im)^\s*set\s+"?PYTHONUTF8=1"?\s*$', win_block), (
        "hooks/dispatch.cmd Windows block must explicitly set PYTHONUTF8=1"
    )
    _assert_no_batch_goto_or_labels(win_block, "hooks/dispatch.cmd")


@pytest.mark.parametrize(
    "rel_path",
    ["bin/brigade.cmd", "bin/edge-doctor.cmd", "bin/edge.cmd", "bin/edge-distill.cmd"],
)
def test_bin_cmd_wrappers_set_pythonutf8_preserve_crlf_and_zero_labels(rel_path: str) -> None:
    cmd_path = REPO_ROOT / rel_path
    assert cmd_path.is_file(), f"Missing Windows wrapper {rel_path}"

    raw_bytes = cmd_path.read_bytes()
    assert b"\r\n" in raw_bytes, f"{rel_path} must use CRLF line endings"
    assert b"\n" not in raw_bytes.replace(b"\r\n", b""), f"{rel_path} must not contain bare LF line endings"

    text = raw_bytes.decode("utf-8")
    assert re.search(r'(?im)^\s*set\s+"?PYTHONUTF8=1"?\s*$', text), (
        f"{rel_path} must explicitly set PYTHONUTF8=1"
    )
    assert not re.search(r"(?is)\([^)]*exit\s+/b\s+%ERRORLEVEL%", text), (
        f"{rel_path} must not wrap 'exit /b %ERRORLEVEL%' inside parentheses (parse-time expansion swallows exit codes)"
    )
    _assert_no_batch_goto_or_labels(text, rel_path)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows cmd.exe exit code propagation regression")
@pytest.mark.parametrize(
    "rel_path,cli_args,expected_rc",
    [
        ("bin/edge-doctor.cmd", ["--bogus-flag"], 2),
        ("bin/brigade.cmd", ["--bogus-flag"], 2),
        ("bin/edge-doctor.cmd", ["--preflight"], 0),
    ],
)
def test_bin_cmd_wrappers_propagate_exit_codes_on_windows(
    rel_path: str,
    cli_args: List[str],
    expected_rc: int,
) -> None:
    cmd_path = REPO_ROOT / rel_path
    proc = subprocess.run(
        ["cmd.exe", "/c", str(cmd_path), *cli_args],
        cwd=str(REPO_ROOT),
        capture_output=True,
    )
    assert proc.returncode == expected_rc, (
        f"{rel_path} {cli_args} returned {proc.returncode}, expected {expected_rc}; "
        f"stderr={proc.stderr.decode('utf-8', errors='replace')!r}"
    )


# ---------------------------------------------------------------------------
# Group D: setup_utf8_console() & CLI Entrypoint UTF-8 Protection
# ---------------------------------------------------------------------------


class _FakeReconfigurableStream:
    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    def reconfigure(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)


def test_setup_utf8_console_reconfigures_stdin_stdout_and_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    from tools.common import console

    fake_in = _FakeReconfigurableStream()
    fake_out = _FakeReconfigurableStream()
    fake_err = _FakeReconfigurableStream()

    monkeypatch.setattr(console.sys, "platform", "win32")
    monkeypatch.setattr(console.sys, "stdin", fake_in)
    monkeypatch.setattr(console.sys, "stdout", fake_out)
    monkeypatch.setattr(console.sys, "stderr", fake_err)

    console.setup_utf8_console()

    assert any(c.get("encoding") == "utf-8" for c in fake_in.calls), (
        f"setup_utf8_console() must reconfigure sys.stdin to utf-8; calls={fake_in.calls!r}"
    )
    assert any(c.get("encoding") == "utf-8" for c in fake_out.calls), (
        f"setup_utf8_console() must reconfigure sys.stdout to utf-8; calls={fake_out.calls!r}"
    )
    assert any(c.get("encoding") == "utf-8" for c in fake_err.calls), (
        f"setup_utf8_console() must reconfigure sys.stderr to utf-8; calls={fake_err.calls!r}"
    )

    # Streams without .reconfigure (e.g. io.StringIO) must be tolerated cleanly.
    fake_out2 = _FakeReconfigurableStream()
    fake_err2 = _FakeReconfigurableStream()
    monkeypatch.setattr(console.sys, "stdin", io.StringIO("ok"))
    monkeypatch.setattr(console.sys, "stdout", fake_out2)
    monkeypatch.setattr(console.sys, "stderr", fake_err2)

    console.setup_utf8_console()
    assert any(c.get("encoding") == "utf-8" for c in fake_out2.calls)
    assert any(c.get("encoding") == "utf-8" for c in fake_err2.calls)


def _ast_has_utf8_console_setup_call(tree: ast.AST, allow_direct_reconfigure: bool = False) -> bool:
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == "setup_utf8_console":
            return True
        if isinstance(func, ast.Attribute) and func.attr == "setup_utf8_console":
            return True
        if allow_direct_reconfigure and (
            (isinstance(func, ast.Attribute) and func.attr == "reconfigure")
            or (isinstance(func, ast.Name) and func.id == "reconfigure")
        ):
            for kw in node.keywords:
                if kw.arg == "encoding" and isinstance(kw.value, ast.Constant) and kw.value.value == "utf-8":
                    return True
    return False


def _ast_imports_tools_common(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(alias.name == "tools.common" or alias.name.startswith("tools.common.") for alias in node.names):
                return True
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module == "tools.common" or node.module.startswith("tools.common."):
                return True
    return False


@pytest.mark.parametrize(
    "rel_path,allow_direct_reconfigure",
    [
        ("tools/doctor/cli.py", False),
        ("tools/drift/cli.py", False),
        ("tools/tracker/cli.py", False),
        ("tools/gnhf/cli.py", False),
        ("tools/mutator/cli.py", False),
        ("tools/cli.py", False),
        ("tools/node/cli.py", False),
        ("tools/brigade/tier.py", False),
        ("tools/brigade/orchestrator_guard.py", True),
    ],
)
def test_cli_entrypoints_invoke_utf8_console_setup(rel_path: str, allow_direct_reconfigure: bool) -> None:
    target = REPO_ROOT / rel_path
    assert target.is_file(), f"Missing CLI entrypoint {rel_path}"
    tree = ast.parse(target.read_text(encoding="utf-8"), filename=str(target))
    assert _ast_has_utf8_console_setup_call(tree, allow_direct_reconfigure=allow_direct_reconfigure), (
        f"{rel_path} must invoke UTF-8 console/stdio setup so Windows piped I/O uses UTF-8"
    )
    if rel_path == "tools/brigade/orchestrator_guard.py":
        assert not _ast_imports_tools_common(tree), (
            "tools/brigade/orchestrator_guard.py must stay stdlib-only and not import tools.common"
        )


@pytest.mark.skipif(sys.platform != "win32", reason="Windows legacy codepage regression")
def test_edge_drift_discover_cli_succeeds_without_pythonutf8_on_windows_pipe(tmp_path: Path) -> None:
    env = _make_legacy_win_env(tmp_path)
    fake_repo = tmp_path / "drift_repo"
    (fake_repo / "docs" / "sample").mkdir(parents=True)
    (fake_repo / "docs" / "sample" / "DOMAIN.md").write_text("# Sample Domain\n", encoding="utf-8")

    proc = subprocess.run(
        [sys.executable, "-m", "tools.drift.cli", "discover", str(fake_repo)],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
    )
    stderr_text = proc.stderr.decode("utf-8", errors="replace")
    assert proc.returncode == 0, (
        f"tools.drift.cli discover crashed without PYTHONUTF8 (rc={proc.returncode}); stderr={stderr_text!r}"
    )
    stdout_text = proc.stdout.decode("utf-8")
    assert "🔍" in stdout_text
    assert "Edge Spec Discovery Report" in stdout_text


@pytest.mark.skipif(sys.platform != "win32", reason="Windows legacy codepage regression")
def test_orchestrator_guard_cli_pre_tool_succeeds_without_pythonutf8_on_windows_pipe(tmp_path: Path) -> None:
    env = _make_legacy_win_env(tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    tp = _write_orchestrator_transcript(tmp_path, "guard_cli.jsonl", "/edge-orchestrator run")

    payload = {
        "conversationId": "win-utf8-guard-cli-1",
        "lastUserInput": "/edge-orchestrator run",
        "transcriptPath": str(tp),
        "cwd": str(workspace),
        "toolCall": {"name": "write_file", "args": {"Path": "src/app.py", "Content": "x = 1\n"}},
    }
    proc = subprocess.run(
        [sys.executable, "-m", "tools.brigade.orchestrator_guard", "pre_tool"],
        cwd=str(workspace),
        env=env,
        input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        capture_output=True,
    )
    data = _decode_json_stdout(proc, "tools.brigade.orchestrator_guard pre_tool")
    assert data.get("decision") == "deny"
    assert "❌" in str(data.get("reason", ""))
