"""
Hermetic RED regression tests for Issue #26:
Native Windows `.cmd`/`.bat` shim resolution in `tools/common/runner.py`
and `tools/tracker/backends.py`.
"""

import inspect
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Callable, Dict, List, Optional

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools.common import runner
from tools.tracker import backends


def _same_path(actual: str, expected: Path) -> bool:
    return os.path.normcase(os.path.realpath(actual)) == os.path.normcase(
        os.path.realpath(str(expected))
    )


def _prepend_path(monkeypatch: pytest.MonkeyPatch, directory: Path) -> None:
    current = os.environ.get("PATH", "")
    monkeypatch.setenv("PATH", f"{directory}{os.pathsep}{current}" if current else str(directory))


def _make_npm_cmd_shim(
    bin_dir: Path,
    cmd_name: str,
    rel_script: str,
    js_source: str,
    *,
    ext: str = ".cmd",
    use_percent_dp0: bool = False,
    create_sibling_node: bool = False,
) -> Dict[str, Path]:
    bin_dir.mkdir(parents=True, exist_ok=True)
    script_path = bin_dir / rel_script
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(js_source, encoding="utf-8")

    result: Dict[str, Path] = {"bin_dir": bin_dir, "script": script_path}
    win_rel = rel_script.replace("/", "\\")
    dp0_token = "%dp0%" if use_percent_dp0 else "%~dp0"

    if create_sibling_node:
        node_exe = bin_dir / "node.exe"
        node_exe.write_text("fake-node-binary", encoding="utf-8")
        result["node"] = node_exe
        node_invocation = f'"{dp0_token}\\node.exe"'
    else:
        node_invocation = "node"

    shim_path = bin_dir / f"{cmd_name}{ext}"
    shim_path.write_text(
        "@ECHO off\r\n"
        f'{node_invocation} "{dp0_token}\\{win_rel}" %*\r\n',
        encoding="utf-8",
    )
    result["shim"] = shim_path
    return result


def _call_resolve_windows_argv(
    monkeypatch: pytest.MonkeyPatch,
    argv: List[str],
    which_fn: Callable[[str], Optional[str]],
    *,
    os_name: Optional[str] = None,
) -> List[str]:
    assert hasattr(runner, "resolve_windows_argv"), (
        "tools.common.runner must define resolve_windows_argv"
    )
    fn = runner.resolve_windows_argv
    params = inspect.signature(fn).parameters
    kwargs: Dict[str, Any] = {}
    if "os_name" in params and os_name is not None:
        kwargs["os_name"] = os_name
    elif os_name is not None:
        monkeypatch.setattr(runner.os, "name", os_name)
    if "which_fn" in params:
        kwargs["which_fn"] = which_fn
        return fn(argv, **kwargs)
    monkeypatch.setattr(shutil, "which", which_fn)
    if hasattr(runner, "shutil"):
        monkeypatch.setattr(runner.shutil, "which", which_fn)
    return fn(argv, **kwargs)


# ---------------------------------------------------------------------------
# 1. Native Windows run_command() with real temporary .cmd / .bat shims on PATH
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    os.name != "nt" or shutil.which("node") is None,
    reason="Requires native Windows with node on PATH",
)
def test_run_command_executes_npm_style_cmd_shim_on_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bin_dir = tmp_path / "npm_bin"
    _make_npm_cmd_shim(
        bin_dir,
        "fake-npm-cmd",
        "script.js",
        'console.log(JSON.stringify({ tool: "fake-npm-cmd", argv: process.argv.slice(2) }));\n',
    )
    _prepend_path(monkeypatch, bin_dir)

    rc, out, err = runner.run_command(["fake-npm-cmd", "--version"], cwd=tmp_path)
    assert rc == 0, f"Expected exit_code=0, got rc={rc}, stdout={out!r}, stderr={err!r}"
    assert json.loads(out) == {"tool": "fake-npm-cmd", "argv": ["--version"]}

    # Verify npm .cmd unwrapping prevents cmd.exe shell metacharacter injection/mangling
    tricky = "hello & echo INJECTED | cat > injected.txt ^ 100%"
    rc2, out2, err2 = runner.run_command(["fake-npm-cmd", "--msg", tricky], cwd=tmp_path)
    assert rc2 == 0, f"Expected exit_code=0, got rc={rc2}, stdout={out2!r}, stderr={err2!r}"
    assert json.loads(out2) == {"tool": "fake-npm-cmd", "argv": ["--msg", tricky]}
    assert not (tmp_path / "injected.txt").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows-only .cmd/.bat shim execution test")
def test_run_command_executes_plain_batch_cmd_and_bat_shims_on_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bin_dir = tmp_path / "batch_bin"
    bin_dir.mkdir(parents=True, exist_ok=True)

    cmd_shim = bin_dir / "plain-cmd-tool.cmd"
    cmd_shim.write_text("@echo off\r\necho PLAIN-CMD-OK:%1\r\n", encoding="utf-8")

    bat_shim = bin_dir / "plain-bat-tool.bat"
    bat_shim.write_text("@echo off\r\necho PLAIN-BAT-OK:%1\r\n", encoding="utf-8")

    _prepend_path(monkeypatch, bin_dir)

    rc_cmd, out_cmd, err_cmd = runner.run_command(["plain-cmd-tool", "--version"], cwd=tmp_path)
    assert rc_cmd == 0, f"Plain .cmd shim failed: rc={rc_cmd}, out={out_cmd!r}, err={err_cmd!r}"
    assert out_cmd == "PLAIN-CMD-OK:--version"

    rc_bat, out_bat, err_bat = runner.run_command(["plain-bat-tool", "--version"], cwd=tmp_path)
    assert rc_bat == 0, f"Plain .bat shim failed: rc={rc_bat}, out={out_bat!r}, err={err_bat!r}"
    assert out_bat == "PLAIN-BAT-OK:--version"


# ---------------------------------------------------------------------------
# 2. Live Windows smoke test for npm & npx
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    os.name != "nt" or shutil.which("npm") is None or shutil.which("npx") is None,
    reason="Requires native Windows with npm and npx installed on PATH",
)
def test_run_command_live_windows_npm_and_npx_version_smoke(tmp_path: Path) -> None:
    rc_npm, out_npm, err_npm = runner.run_command(["npm", "--version"], cwd=tmp_path, timeout=30)
    assert rc_npm == 0, f"npm --version failed: rc={rc_npm}, out={out_npm!r}, err={err_npm!r}"
    assert re.match(r"^\d+\.\d+\.\d+", out_npm), f"Unexpected npm --version output: {out_npm!r}"

    rc_npx, out_npx, err_npx = runner.run_command(["npx", "--version"], cwd=tmp_path, timeout=30)
    assert rc_npx == 0, f"npx --version failed: rc={rc_npx}, out={out_npx!r}, err={err_npx!r}"
    assert re.match(r"^\d+\.\d+\.\d+", out_npx), f"Unexpected npx --version output: {out_npx!r}"


# ---------------------------------------------------------------------------
# 3. Tracker run_tracker_cmd() with npm-style gh-axi.cmd shim & special args
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    os.name != "nt" or shutil.which("node") is None,
    reason="Requires native Windows with node on PATH",
)
def test_run_tracker_cmd_executes_npm_gh_axi_cmd_shim_and_preserves_special_chars(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bin_dir = tmp_path / "tracker_bin"
    _make_npm_cmd_shim(
        bin_dir,
        "fake-gh-axi",
        "node_modules/gh-axi/bin/cli.js",
        "console.log(JSON.stringify(process.argv.slice(2)));\n",
    )
    _prepend_path(monkeypatch, bin_dir)

    rc, out, err = backends.run_tracker_cmd(
        ["fake-gh-axi", "api", "/user"], cwd=tmp_path, strip=True
    )
    assert rc == 0, f"run_tracker_cmd failed: rc={rc}, out={out!r}, err={err!r}"
    assert json.loads(out) == ["api", "/user"]

    # Special characters must arrive verbatim (no cmd.exe injection, redirection, or %VAR% expansion)
    tricky_body = 'Title: "Quotes" & echo PWNED | cat > leaked.txt ^ 100% %OS%'
    rc2, out2, err2 = backends.run_tracker_cmd(
        ["fake-gh-axi", "api", "/user", "--body", tricky_body],
        cwd=tmp_path,
        strip=True,
    )
    assert rc2 == 0, f"run_tracker_cmd with special args failed: rc={rc2}, out={out2!r}, err={err2!r}"
    assert json.loads(out2) == ["api", "/user", "--body", tricky_body]
    assert not (tmp_path / "leaked.txt").exists()


# ---------------------------------------------------------------------------
# 4. Cross-OS unit tests for tools.common.runner.resolve_windows_argv
# ---------------------------------------------------------------------------


def test_resolve_windows_argv_unwraps_npm_shims_falls_back_for_batch_and_noops_on_posix_or_exe(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert hasattr(runner, "resolve_windows_argv"), (
        "tools.common.runner must define resolve_windows_argv"
    )

    bin_dir = tmp_path / "bin"
    npm_shim = _make_npm_cmd_shim(
        bin_dir,
        "gh-axi",
        "node_modules/gh-axi/bin/cli.js",
        "console.log('ok');\n",
        create_sibling_node=True,
    )
    bat_npm_shim = _make_npm_cmd_shim(
        bin_dir,
        "custom-cli",
        "node_modules/custom/cli.mjs",
        "console.log('ok');\n",
        ext=".bat",
        use_percent_dp0=True,
        create_sibling_node=True,
    )

    plain_cmd = bin_dir / "plain-tool.cmd"
    plain_cmd.write_text("@echo off\r\necho plain %*\r\n", encoding="utf-8")

    plain_bat = bin_dir / "plain-bat.bat"
    plain_bat.write_text("@echo off\r\necho bat %*\r\n", encoding="utf-8")

    git_exe = bin_dir / "git.exe"
    git_exe.write_text("fake-git-exe", encoding="utf-8")

    lookup = {
        "gh-axi": str(npm_shim["shim"]),
        "custom-cli": str(bat_npm_shim["shim"]),
        "plain-tool": str(plain_cmd),
        "plain-bat": str(plain_bat),
        "git": str(git_exe),
        "node": str(npm_shim["node"]),
    }

    def fake_which(name: str) -> Optional[str]:
        return lookup.get(name)

    npm_shim_str = str(npm_shim["shim"])
    git_exe_str = str(git_exe)

    # 1. POSIX: strictly a no-op (never rewrites argv)
    with monkeypatch.context() as mp:
        posix_bare = _call_resolve_windows_argv(mp, ["gh-axi", "api", "/user"], fake_which, os_name="posix")
        posix_path = _call_resolve_windows_argv(mp, [npm_shim_str, "--version"], fake_which, os_name="posix")
    assert posix_bare == ["gh-axi", "api", "/user"]
    assert posix_path == [npm_shim_str, "--version"]

    # 2. Windows: unwraps npm .cmd and .bat shims to [node_exe, script_js, *args],
    #    falls back safely for non-node .cmd/.bat shims, and is a no-op for .exe / unknown / empty.
    with monkeypatch.context() as mp:
        unwrapped_cmd = _call_resolve_windows_argv(
            mp, ["gh-axi", "api", "/user", "a & b"], fake_which, os_name="nt"
        )
        unwrapped_bat = _call_resolve_windows_argv(
            mp, ["custom-cli", "--flag"], fake_which, os_name="nt"
        )
        fallback_cmd = _call_resolve_windows_argv(
            mp, ["plain-tool", "--version"], fake_which, os_name="nt"
        )
        fallback_bat = _call_resolve_windows_argv(
            mp, ["plain-bat", "--help"], fake_which, os_name="nt"
        )
        exe_bare = _call_resolve_windows_argv(mp, ["git", "status"], fake_which, os_name="nt")
        exe_explicit = _call_resolve_windows_argv(mp, [git_exe_str, "status"], fake_which, os_name="nt")
        unknown_cmd = _call_resolve_windows_argv(mp, ["not-installed-xyz", "--v"], fake_which, os_name="nt")
        empty_cmd = _call_resolve_windows_argv(mp, [], fake_which, os_name="nt")

    # Assert npm .cmd unwrap -> [node_exe, script_js, *args]
    assert len(unwrapped_cmd) == 5
    assert _same_path(unwrapped_cmd[0], npm_shim["node"])
    assert _same_path(unwrapped_cmd[1], npm_shim["script"])
    assert unwrapped_cmd[2:] == ["api", "/user", "a & b"]

    # Assert npm .bat unwrap -> [node_exe, script_mjs, *args]
    assert len(unwrapped_bat) == 3
    assert _same_path(unwrapped_bat[0], bat_npm_shim["node"])
    assert _same_path(unwrapped_bat[1], bat_npm_shim["script"])
    assert unwrapped_bat[2:] == ["--flag"]

    # Assert safe fallback for plain .cmd / .bat (resolved path or cmd.exe wrapper, never bare unresolved name)
    for resolved, target_path, expected_arg in (
        (fallback_cmd, plain_cmd, "--version"),
        (fallback_bat, plain_bat, "--help"),
    ):
        assert resolved[-1] == expected_arg
        direct_resolved = _same_path(resolved[0], target_path) and resolved[1:] == [expected_arg]
        cmd_wrapped = (
            os.path.basename(resolved[0]).lower() in ("cmd", "cmd.exe")
            and any(_same_path(tok, target_path) for tok in resolved[1:])
        )
        assert direct_resolved or cmd_wrapped, (
            f"Plain batch fallback must resolve to full shim path or cmd.exe wrapper, got: {resolved!r}"
        )

    # Assert no-op on .exe binaries, unknown binaries, and empty argv
    assert exe_bare == ["git", "status"]
    assert exe_explicit == [git_exe_str, "status"]
    assert unknown_cmd == ["not-installed-xyz", "--v"]
    assert empty_cmd == []
