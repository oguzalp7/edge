#!/usr/bin/env python3
"""
RED Regression Tests for Issue #27:
edge-doctor UTF-16LE wsl.exe decoding and Windows installed-distro check.
"""

import codecs
import locale
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any, Callable, Sequence, Tuple

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import tools.common.env as env_mod
import tools.doctor.checks as checks


# ---------------------------------------------------------------------------
# Hermetic Helpers
# ---------------------------------------------------------------------------


def _make_fake_subprocess_run(
    handler: Callable[[Sequence[str]], Tuple[int, bytes, bytes]],
) -> Callable[..., subprocess.CompletedProcess[Any]]:
    """Return a subprocess.run fake that faithfully mirrors bytes vs text decoding."""

    def _fake_run(cmd: Any, *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        cmd_seq = [str(part) for part in (cmd if isinstance(cmd, (list, tuple)) else [cmd])]
        rc, raw_out, raw_err = handler(cmd_seq)
        use_text = bool(
            kwargs.get("text")
            or kwargs.get("universal_newlines")
            or kwargs.get("encoding") is not None
        )
        if use_text:
            enc = kwargs.get("encoding") or locale.getpreferredencoding(False)
            errs = kwargs.get("errors") or "strict"
            out: Any = raw_out.decode(enc, errors=errs).replace("\r\n", "\n")
            err: Any = raw_err.decode(enc, errors=errs).replace("\r\n", "\n")
        else:
            out = raw_out
            err = raw_err
        return subprocess.CompletedProcess(cmd, rc, out, err)

    return _fake_run


def _is_list_cmd(cmd: Sequence[str]) -> bool:
    return any(arg in ("--list", "-l") for arg in cmd[1:])


def _is_version_cmd(cmd: Sequence[str]) -> bool:
    return "--version" in cmd[1:]


def _get_wsl_bridge_entry(entries: Sequence[Any]) -> Any:
    for entry in entries:
        name = entry.get("name") if isinstance(entry, dict) else getattr(entry, "name", "")
        if name == "wsl_bridge":
            return entry
    raise AssertionError("Capability matrix missing 'wsl_bridge' entry")


# ---------------------------------------------------------------------------
# 1. UTF-16LE wsl.exe Output Decoding (Hermetic, Cross-OS)
# ---------------------------------------------------------------------------


def test_probe_binary_wsl_decodes_utf16le_non_ascii_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_version = "WSL sürümü: 2.7.3.0\r\nÇekirdek sürümü: 6.6.87.2-1\r\n".encode("utf-16-le")
    raw_distros = "Ubuntu\r\n".encode("utf-16-le")

    def _handler(cmd: Sequence[str]) -> Tuple[int, bytes, bytes]:
        if _is_version_cmd(cmd):
            return 0, raw_version, b""
        if _is_list_cmd(cmd):
            return 0, raw_distros, b""
        raise AssertionError(f"Unexpected subprocess command: {cmd!r}")

    monkeypatch.setattr(
        shutil, "which", lambda name: r"C:\Windows\System32\wsl.exe" if name == "wsl" else None
    )
    monkeypatch.setattr(subprocess, "run", _make_fake_subprocess_run(_handler))

    res = checks.probe_binary("wsl")

    assert res.version == "WSL sürümü: 2.7.3.0"
    assert "\ufffd" not in res.version
    assert "\x00" not in res.version


@pytest.mark.parametrize(
    ("raw_version", "expected_line"),
    [
        pytest.param(
            codecs.BOM_UTF16_LE + "WSL sürümü: 2.7.3.0 — Türkçe\r\n".encode("utf-16-le"),
            "WSL sürümü: 2.7.3.0 — Türkçe",
            id="utf16le-with-bom",
        ),
        pytest.param(
            "WSL sürümü: 2.7.3.0\n".encode("utf-8"),
            "WSL sürümü: 2.7.3.0",
            id="utf8-fallback",
        ),
    ],
)
def test_probe_binary_wsl_decodes_bom_utf16le_and_utf8_outputs(
    monkeypatch: pytest.MonkeyPatch,
    raw_version: bytes,
    expected_line: str,
) -> None:
    raw_distros = "Ubuntu\r\n".encode("utf-16-le")

    def _handler(cmd: Sequence[str]) -> Tuple[int, bytes, bytes]:
        if _is_version_cmd(cmd):
            return 0, raw_version, b""
        if _is_list_cmd(cmd):
            return 0, raw_distros, b""
        raise AssertionError(f"Unexpected subprocess command: {cmd!r}")

    monkeypatch.setattr(
        shutil, "which", lambda name: r"C:\Windows\System32\wsl.exe" if name == "wsl" else None
    )
    monkeypatch.setattr(subprocess, "run", _make_fake_subprocess_run(_handler))

    res = checks.probe_binary("wsl")

    assert res.version == expected_line
    assert "\ufffd" not in res.version
    assert "\x00" not in res.version
    assert "\ufeff" not in res.version


# ---------------------------------------------------------------------------
# 2. Installed Distro Check for wsl_bridge Capability on Windows (Hermetic)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("list_rc", "list_stdout", "list_stderr"),
    [
        pytest.param(0, b"", b"", id="zero-distros-empty-stdout"),
        pytest.param(
            0,
            "\r\n  \r\n".encode("utf-16-le"),
            b"",
            id="zero-distros-whitespace-utf16le",
        ),
        pytest.param(
            1,
            b"",
            "Windows Subsystem for Linux has no installed distributions.\r\n".encode("utf-16-le"),
            id="list-nonzero-exit",
        ),
    ],
)
def test_wsl_bridge_is_passive_when_no_distro_installed_on_windows(
    monkeypatch: pytest.MonkeyPatch,
    list_rc: int,
    list_stdout: bytes,
    list_stderr: bytes,
) -> None:
    raw_version = "WSL sürümü: 2.7.3.0\r\n".encode("utf-16-le")

    def _handler(cmd: Sequence[str]) -> Tuple[int, bytes, bytes]:
        if _is_version_cmd(cmd):
            return 0, raw_version, b""
        if _is_list_cmd(cmd):
            return list_rc, list_stdout, list_stderr
        raise AssertionError(f"Unexpected subprocess command: {cmd!r}")

    monkeypatch.setattr(checks, "detect_os_mode", lambda: "windows")
    monkeypatch.setattr(env_mod, "detect_os_mode", lambda: "windows")
    monkeypatch.setattr(
        shutil, "which", lambda name: r"C:\Windows\System32\wsl.exe" if name == "wsl" else None
    )
    monkeypatch.setattr(subprocess, "run", _make_fake_subprocess_run(_handler))

    probes = checks.probe_all_tools(("wsl",))
    entries, _ = checks.build_capability_matrix(probes)
    wsl_cap = _get_wsl_bridge_entry(entries)

    assert wsl_cap.status == "passive", (
        f"wsl_bridge must be 'passive' (not 'native') when no Linux distro is installed; got {wsl_cap!r}"
    )
    detail_low = wsl_cap.detail.lower()
    assert "distro" in detail_low or "distribution" in detail_low, (
        f"Expected wsl_bridge detail to mention missing distro, got: {wsl_cap.detail!r}"
    )
    assert any(
        tok in detail_low for tok in ("no ", "none", "not installed", "0 ", "missing", "without")
    ), f"Expected wsl_bridge detail to clearly indicate no Linux distro is installed, got: {wsl_cap.detail!r}"
    assert "\ufffd" not in probes["wsl"].version
    assert "\x00" not in probes["wsl"].version


@pytest.mark.parametrize(
    "list_stdout",
    [
        pytest.param("Ubuntu\r\n".encode("utf-16-le"), id="utf16le-single-distro"),
        pytest.param(
            codecs.BOM_UTF16_LE + "Ubuntu\r\nDebian\r\n".encode("utf-16-le"),
            id="utf16le-bom-multi-distro",
        ),
        pytest.param("Ubuntu\n".encode("utf-8"), id="utf8-single-distro"),
    ],
)
def test_wsl_bridge_is_native_when_distro_installed_on_windows(
    monkeypatch: pytest.MonkeyPatch,
    list_stdout: bytes,
) -> None:
    raw_version = "WSL sürümü: 2.7.3.0\r\n".encode("utf-16-le")

    def _handler(cmd: Sequence[str]) -> Tuple[int, bytes, bytes]:
        if _is_version_cmd(cmd):
            return 0, raw_version, b""
        if _is_list_cmd(cmd):
            return 0, list_stdout, b""
        raise AssertionError(f"Unexpected subprocess command: {cmd!r}")

    monkeypatch.setattr(checks, "detect_os_mode", lambda: "windows")
    monkeypatch.setattr(env_mod, "detect_os_mode", lambda: "windows")
    monkeypatch.setattr(
        shutil, "which", lambda name: r"C:\Windows\System32\wsl.exe" if name == "wsl" else None
    )
    monkeypatch.setattr(subprocess, "run", _make_fake_subprocess_run(_handler))

    probes = checks.probe_all_tools(("wsl",))
    entries, _ = checks.build_capability_matrix(probes)
    wsl_cap = _get_wsl_bridge_entry(entries)

    assert wsl_cap.status == "native", (
        f"wsl_bridge must be 'native' when a Linux distro is installed; got {wsl_cap!r}"
    )
    assert probes["wsl"].available is True
    assert probes["wsl"].version == "WSL sürümü: 2.7.3.0"


# ---------------------------------------------------------------------------
# 3. Live Windows Host Check
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    os.name != "nt" or shutil.which("wsl") is None,
    reason="Live check requires Windows host with wsl.exe on PATH",
)
def test_live_windows_probe_binary_wsl_version_is_clean() -> None:
    res = checks.probe_binary("wsl")

    assert res.version, f"Expected non-empty version string from live wsl --version, got {res!r}"
    assert "\ufffd" not in res.version, f"Mojibake U+FFFD found in live wsl version: {res.version!r}"
    assert "\x00" not in res.version, f"NUL byte found in live wsl version: {res.version!r}"
