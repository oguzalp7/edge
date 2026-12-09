#!/usr/bin/env python3
"""
Hermetic RED contract tests for Windows PowerShell 5.1 <-> WSL Guard Hardening (F3 / TICK-FEAT-PS51-WSL-GU-DENING).

Covers:
- F3a: tools/brigade/guard/wsl_guard.py (sh -c / sh -ec nested quoting collision guard)
- F3b: tools/brigade/guard/wsl_guard.py (PowerShell $(...) subexpression expansion inside double-quoted wsl args)
- F3c: tools/brigade/guard/wsl_guard.py (PowerShell 5.1 top-level &&/|| & bare POSIX tool guard + Unix passthrough)
- F3d: tools/common/runner.py (WSL_E_DISTRO_NOT_FOUND UTF-16LE/ASCII auto-retry omitting -d <distro>)
"""

from pathlib import Path
import subprocess
import sys
import time
from typing import Any, List
import pytest

# Ensure worktree root is importable
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools.brigade.guard.wsl_guard import (
    _handle_run_command_wsl_guard,
    evaluate_wsl_command_guard,
)
from tools.common import env as env_mod
from tools.common import runner as runner_mod

_UTF16_DISTRO_NOT_FOUND: str = "\x00".join(list("Wsl/Service/WSL_E_DISTRO_NOT_FOUND")) + "\x00"


# ---------------------------------------------------------------------------
# F3a: sh -c / sh -ec nested quoting collision coverage
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "cmd",
    [
        'wsl --cd /home/oguz/app sh -c "python3 -c \'print(\\"hi\\")\'"',
        'wsl --cd /home/oguz/app sh -ec "python3 -c \'print(\\"hi\\")\' && echo ok"',
    ],
    ids=["sh_c_nested", "sh_ec_nested"],
)
def test_f3a_sh_c_and_sh_ec_nested_quoting_denied(cmd: str) -> None:
    res = evaluate_wsl_command_guard(cmd)
    assert res is not None, f"Expected deny for nested sh -c command: {cmd}"
    assert res.get("decision") == "deny"


def test_f3a_simple_sh_c_allowed() -> None:
    res = evaluate_wsl_command_guard('wsl --cd /home/oguz/app sh -c "ls -la"')
    assert res is None


# ---------------------------------------------------------------------------
# F3b: PowerShell $(...) expansion inside double-quoted wsl args
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "cmd",
    [
        'wsl --cd /home/oguz/app bash -lc "head -n 15 $(which brigade)"',
        'wsl --cd /home/oguz/app bash -c "echo $(date +%s)"',
    ],
    ids=["which_brigade", "date_subexpr"],
)
def test_f3b_powershell_subexpression_in_double_quotes_denied(cmd: str) -> None:
    res = evaluate_wsl_command_guard(cmd)
    assert res is not None, f"Expected deny for PowerShell $(...) expansion in: {cmd}"
    assert res.get("decision") == "deny"
    reason = str(res.get("reason", ""))
    assert "$(" in reason
    assert "single" in reason.lower()


def test_f3b_single_quoted_subexpression_allowed() -> None:
    cmd = "wsl --cd /home/oguz/app bash -lc 'head -n 15 $(which brigade)'"
    res = evaluate_wsl_command_guard(cmd)
    assert res is None or res.get("decision") != "deny"


# ---------------------------------------------------------------------------
# F3c: PowerShell 5.1 top-level && / || & bare POSIX command guard
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "cmd",
    [
        "git status && echo done",
        "wsl --cd /home/oguz/app git status && wsl --cd /home/oguz/app echo done",
        "git status || echo fail",
    ],
    ids=["non_wsl_and", "chained_wsl_and", "non_wsl_or"],
)
def test_f3c_top_level_unquoted_and_or_denied(cmd: str) -> None:
    res = evaluate_wsl_command_guard(cmd)
    assert res is not None, f"Expected deny for PowerShell 5.1 top-level chain: {cmd}"
    assert res.get("decision") == "deny"


@pytest.mark.parametrize(
    "cmd",
    [
        "wsl --cd /home/oguz/app bash -lc 'git add . && git commit -m ok'",
        "wsl --cd /home/oguz/app bash -lc 'test -f a || echo missing'",
    ],
    ids=["quoted_and", "quoted_or"],
)
def test_f3c_quoted_and_or_inside_wsl_bash_allowed(cmd: str) -> None:
    res = evaluate_wsl_command_guard(cmd)
    assert res is None or res.get("decision") != "deny"


@pytest.mark.parametrize(
    "cmd",
    [
        "grep -rn foo src/",
        r"tr -d '\r' < a.txt",
        "pgrep node",
        "treehouse list",
        "git status; rg foo",
        "sed -i 's/a/b/g' file.txt",
        "head -n 20 README.md",
    ],
    ids=["grep", "tr", "pgrep", "treehouse", "semicolon_rg", "sed", "head"],
)
def test_f3c_bare_posix_tools_on_windows_ps51_denied(cmd: str) -> None:
    res = evaluate_wsl_command_guard(cmd)
    assert res is not None, f"Expected deny for bare POSIX tool on Windows PS 5.1: {cmd}"
    assert res.get("decision") == "deny"


@pytest.mark.parametrize(
    "cmd",
    [
        "git status -s",
        "uv run --with pytest pytest -q",
        "npm test",
        "wsl --cd /home/oguz/app grep -rn foo src/",
        "python3 -m unittest",
    ],
    ids=["git_status", "uv_pytest", "npm_test", "wsl_grep", "python3_unittest"],
)
def test_f3c_normal_windows_and_wsl_wrapped_commands_allowed(cmd: str) -> None:
    res = evaluate_wsl_command_guard(cmd)
    assert res is None or res.get("decision") != "deny"


@pytest.mark.parametrize(
    "os_mode",
    ["linux", "macos"],
    ids=["linux", "macos"],
)
def test_f3c_unix_os_mode_skips_ps51_wsl_guard(
    monkeypatch: pytest.MonkeyPatch, os_mode: str
) -> None:
    monkeypatch.setattr(env_mod, "detect_os_mode", lambda: os_mode)
    res_unix = _handle_run_command_wsl_guard("run_command", {"CommandLine": "grep foo bar && echo ok"})
    assert res_unix is None

    monkeypatch.setattr(env_mod, "detect_os_mode", lambda: "windows")
    res_win = _handle_run_command_wsl_guard("run_command", {"CommandLine": "grep foo bar && echo ok"})
    assert res_win is not None and res_win.get("decision") == "deny"


# ---------------------------------------------------------------------------
# F3d: tools/common/runner.py WSL_E_DISTRO_NOT_FOUND auto-fallback
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "first_stdout,first_stderr",
    [
        ("", _UTF16_DISTRO_NOT_FOUND),
        (_UTF16_DISTRO_NOT_FOUND, ""),
        ("", "Wsl/Service/WSL_E_DISTRO_NOT_FOUND: distro missing"),
    ],
    ids=["utf16le_nul_stderr", "utf16le_nul_stdout", "plain_ascii_stderr"],
)
def test_f3d_run_command_retries_without_distro_on_wsl_distro_not_found(
    monkeypatch: pytest.MonkeyPatch,
    first_stdout: str,
    first_stderr: str,
) -> None:
    monkeypatch.setattr(runner_mod.os, "name", "nt")
    monkeypatch.setattr(runner_mod, "get_wsl_distro", lambda: "Ubuntu-Ghost")
    monkeypatch.setattr(runner_mod, "WSL_DISTRO", "")

    calls: List[List[str]] = []

    def fake_sub_run(cmd: Any, **_kw: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(cmd))
        if len(calls) == 1:
            return subprocess.CompletedProcess(cmd, 1, first_stdout, first_stderr)
        return subprocess.CompletedProcess(cmd, 0, "recovered ok\n", "")

    monkeypatch.setattr(runner_mod.subprocess, "run", fake_sub_run)

    code, out, err = runner_mod.run_command(
        ["git", "status"],
        cwd=r"\\wsl.localhost\Ubuntu-Ghost\home\oguz\app",
        timeout=30,
    )

    assert len(calls) == 2
    assert calls[0][:4] == ["wsl", "-d", "Ubuntu-Ghost", "bash"]
    assert calls[1][:3] == ["wsl", "bash", "-c"]
    assert "-d" not in calls[1]
    assert (code, out, err) == (0, "recovered ok", "")


def test_f3d_run_command_no_retry_when_no_distro_flag_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runner_mod.os, "name", "nt")
    monkeypatch.setattr(runner_mod, "get_wsl_distro", lambda: "")
    monkeypatch.setattr(runner_mod, "WSL_DISTRO", "")

    calls: List[List[str]] = []

    def fake_sub_run(cmd: Any, **_kw: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 1, "", _UTF16_DISTRO_NOT_FOUND)

    monkeypatch.setattr(runner_mod.subprocess, "run", fake_sub_run)

    code, _out, _err = runner_mod.run_command(
        ["git", "status"],
        cwd=r"\\wsl.localhost\Ubuntu\home\oguz\app",
        timeout=30,
    )

    assert len(calls) == 1
    assert calls[0][:3] == ["wsl", "bash", "-c"]
    assert code == 1


def test_f3d_run_command_no_retry_on_unrelated_nonzero_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runner_mod.os, "name", "nt")
    monkeypatch.setattr(runner_mod, "get_wsl_distro", lambda: "Ubuntu-24.04")
    monkeypatch.setattr(runner_mod, "WSL_DISTRO", "")

    calls: List[List[str]] = []

    def fake_sub_run(cmd: Any, **_kw: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 128, "", "fatal: not a git repository")

    monkeypatch.setattr(runner_mod.subprocess, "run", fake_sub_run)

    code, _out, err = runner_mod.run_command(
        ["git", "status"],
        cwd=r"\\wsl.localhost\Ubuntu-24.04\home\oguz\app",
        timeout=30,
    )

    assert len(calls) == 1
    assert calls[0][:4] == ["wsl", "-d", "Ubuntu-24.04", "bash"]
    assert code == 128
    assert "not a git repository" in err


# ---------------------------------------------------------------------------
# POLISH regressions (EXAMINER findings)
# ---------------------------------------------------------------------------


def test_polish_f3_unclosed_quote_backticks_no_redos() -> None:
    payload = 'echo "' + "`$x" * 22
    t0 = time.perf_counter()
    evaluate_wsl_command_guard(payload)
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.05, f"Unclosed quote backtick input took {elapsed:.3f}s (>= 0.05s ReDoS)"


def test_polish_f3_wsl_host_mode_skips_ps51_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(env_mod, "detect_os_mode", lambda: "wsl")
    res = _handle_run_command_wsl_guard("run_command", {"CommandLine": "grep -rn foo src/ && echo ok"})
    assert res is None
