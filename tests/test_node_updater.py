#!/usr/bin/env python3
"""
RED Unit & Contract Tests for Epic #20 Slice 3 — Release Preflight Updater & Setup Scripts (`#45`):
- `edge doctor --preflight` exit 0 / non-zero readiness gate
- `edge node update` (`canary` vs `stable` channel selection, SHA-256 match no-op idempotency,
  happy-path versioned dir + `current.json` swap preserving `previous_dir`, bad SHA-256 or failing
  preflight rollback keeping `previous` untouched + writing `nodes/<id>/health.json`, offline bus non-zero)
- `scripts/setup-node.ps1` and `scripts/setup-node.sh` presence, scheduling/uv content, syntax & zero-PII checks
- `CC <= 10` & stdlib-only compliance across Slice 3 updater/doctor/CLI modules
"""

import ast
import hashlib
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import tools.doctor.checks as doctor_checks
import tools.doctor.cli as doctor_cli
import tools.doctor.models as doctor_models
import tools.gate_cc as gate_cc
import tools.node.bus as node_bus
import tools.node.cli as node_cli
import tools.node.config as node_config
import tools.node.updater as node_updater


# ---------------------------------------------------------------------------
# Hermetic Helpers
# ---------------------------------------------------------------------------


def _isolate_updater_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Dict[str, Path]:
    for key in (
        "EDGE_HOME",
        "PLUGIN_DATA",
        "PLUGIN_ROOT",
        "EDGE_PLUGIN_ROOT",
        "EDGE_ANTIGRAVITY_DIR",
        "GEMINI_BRAIN_ROOT",
        "EDGE_WSL_DISTRO",
        "WSL_DISTRO_NAME",
    ):
        monkeypatch.delenv(key, raising=False)

    edge_home = tmp_path / "edge_home"
    plugin_data = tmp_path / "plugin_data"
    ag_dir = tmp_path / "antigravity"
    brain_dir = ag_dir / "brain"
    bus_root = tmp_path / "Edge-Holding-Bus"
    install_root = tmp_path / "edge_install"

    for d in (
        edge_home,
        plugin_data,
        brain_dir,
        bus_root / "releases",
        bus_root / "nodes",
        install_root / "versions",
    ):
        d.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("EDGE_HOME", str(edge_home))
    monkeypatch.setenv("PLUGIN_DATA", str(plugin_data))
    monkeypatch.setenv("PLUGIN_ROOT", str(REPO_ROOT))
    monkeypatch.setenv("EDGE_ANTIGRAVITY_DIR", str(ag_dir))
    monkeypatch.setenv("GEMINI_BRAIN_ROOT", str(brain_dir))
    return {
        "edge_home": edge_home,
        "plugin_data": plugin_data,
        "brain_dir": brain_dir,
        "bus_root": bus_root,
        "install_root": install_root,
    }


def _make_healthy_plugin_tree(root: Path) -> Path:
    hooks_dir = root / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    (root / "hooks.json").write_text((REPO_ROOT / "hooks.json").read_text(encoding="utf-8"), encoding="utf-8")
    (hooks_dir / "dispatch.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
    cmd_path = hooks_dir / "dispatch.cmd"
    cmd_path.write_bytes(b": << 'CMDBLOCK'\n@echo off\nCMDBLOCK\nexit 0\n")
    if os.name == "posix":
        os.chmod(cmd_path, 0o755)
    return root


def _make_release_tarball(bus_root: Path, filename: str, version: str) -> Tuple[Path, str]:
    archive_path = bus_root / "releases" / filename
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    staging = bus_root / "_tmp_build" / version
    _make_healthy_plugin_tree(staging)
    (staging / "VERSION.txt").write_text(f"{version}\n", encoding="utf-8")
    with tarfile.open(archive_path, "w:gz") as tar:
        tar.add(staging / "VERSION.txt", arcname="VERSION.txt")
        tar.add(staging / "hooks.json", arcname="hooks.json")
        tar.add(staging / "hooks" / "dispatch.py", arcname="hooks/dispatch.py")
        tar.add(staging / "hooks" / "dispatch.cmd", arcname="hooks/dispatch.cmd")
    digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    return archive_path, digest


def _write_manifest(bus_root: Path, channels: Dict[str, Dict[str, str]]) -> Path:
    manifest_path = bus_root / "releases" / "release-manifest.json"
    manifest_path.write_text(json.dumps({"channels": channels}, indent=2), encoding="utf-8")
    return manifest_path


def _seed_active_version(install_root: Path, version: str, sha256: str) -> Path:
    v_dir = install_root / "versions" / version
    v_dir.mkdir(parents=True, exist_ok=True)
    (v_dir / "ACTIVE_SENTINEL.txt").write_text(f"locked-{version}\n", encoding="utf-8")
    (install_root / "current.json").write_text(
        json.dumps(
            {
                "version": version,
                "sha256": sha256,
                "channel": "stable",
                "active_dir": str(v_dir),
                "previous_dir": "",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return v_dir


def _make_probes(available: Tuple[str, ...]) -> Dict[str, Any]:
    avail = set(available)
    all_names = ("python", "git", "node", "uv", "gh", "gh-axi", "treehouse", "lavish-axi")
    return {
        name: doctor_models.ToolProbeResult(
            name=name,
            available=(name in avail),
            path=f"/usr/bin/{name}" if name in avail else "",
            version="1.0.0" if name in avail else "",
        )
        for name in all_names
    }


# ---------------------------------------------------------------------------
# 1. `edge doctor --preflight` Readiness Gate
# ---------------------------------------------------------------------------


def test_doctor_preflight_passes_when_healthy_and_fails_on_broken_hooks_or_missing_core_tools(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _isolate_updater_env(monkeypatch, tmp_path)
    healthy_root = _make_healthy_plugin_tree(tmp_path / "healthy_plugin")
    broken_root = tmp_path / "broken_plugin"
    broken_root.mkdir(parents=True)

    # Healthy hooks + core tools (python, git, uv) -> exit 0
    monkeypatch.setattr(doctor_cli, "probe_all_tools", lambda: _make_probes(("python", "git", "uv")))
    monkeypatch.setattr(doctor_checks, "probe_all_tools", lambda: _make_probes(("python", "git", "uv")))
    rc_ok = doctor_cli.main(["--preflight", "--plugin-root", str(healthy_root), "--json"])
    out_ok = capsys.readouterr().out
    assert rc_ok == 0
    assert json.loads(out_ok)["hooks_health"]["ok"] is True

    # Broken hooks -> exit non-zero
    rc_broken = doctor_cli.main(["--preflight", "--plugin-root", str(broken_root), "--json"])
    capsys.readouterr()
    assert rc_broken != 0

    # Missing core runtime tool (`git` unavailable) -> exit non-zero in --preflight mode
    monkeypatch.setattr(doctor_cli, "probe_all_tools", lambda: _make_probes(("python",)))
    monkeypatch.setattr(doctor_checks, "probe_all_tools", lambda: _make_probes(("python",)))
    rc_missing_git = doctor_cli.main(["--preflight", "--plugin-root", str(healthy_root), "--json"])
    capsys.readouterr()
    assert rc_missing_git != 0


# ---------------------------------------------------------------------------
# 2. Release Updater: Channels, Idempotent SHA No-Op, Versioned Swap & Rollback
# ---------------------------------------------------------------------------


def test_apply_release_channels_versioned_swap_and_sha_noop_idempotency(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _isolate_updater_env(monkeypatch, tmp_path)
    bus_root = env["bus_root"]
    install_root = env["install_root"]

    v1_dir = _seed_active_version(install_root, "0.1.0", "0" * 64)
    _, sha_stable = _make_release_tarball(bus_root, "edge-0.2.0.tar.gz", "0.2.0")
    _, sha_canary = _make_release_tarball(bus_root, "edge-0.3.0-rc1.tar.gz", "0.3.0-rc1")
    _write_manifest(
        bus_root,
        {
            "stable": {"version": "0.2.0", "archive_path": "releases/edge-0.2.0.tar.gz", "sha256": sha_stable},
            "canary": {"version": "0.3.0-rc1", "archive_path": "releases/edge-0.3.0-rc1.tar.gz", "sha256": sha_canary},
        },
    )

    cfg = node_config.init_node_config(
        hostname="devbox",
        email_local="alice",
        bus_root=bus_root,
        os_mode="linux",
        channel="stable",
        brain_dir=env["brain_dir"],
    )

    preflight_calls: List[Path] = []

    def _pass_preflight(staged_dir: Path) -> Tuple[bool, str]:
        preflight_calls.append(staged_dir)
        return True, "preflight ok"

    # Happy path: stable channel updates to 0.2.0 via new versioned dir + current.json swap
    res1 = node_updater.apply_release(cfg, install_root=install_root, preflight_fn=_pass_preflight)
    assert res1.status == node_updater.STATUS_UPDATED
    assert res1.channel == "stable"
    assert res1.version == "0.2.0"
    assert res1.sha256 == sha_stable
    assert Path(res1.active_dir).is_dir()
    assert Path(res1.active_dir) != v1_dir
    assert Path(res1.previous_dir) == v1_dir
    assert (v1_dir / "ACTIVE_SENTINEL.txt").read_text(encoding="utf-8") == "locked-0.1.0\n"

    pointer = node_updater.load_current_pointer(install_root)
    assert pointer["version"] == "0.2.0"
    assert pointer["sha256"] == sha_stable
    assert Path(pointer["previous_dir"]) == v1_dir

    # Re-running with identical SHA-256 is an idempotent NOOP (no re-extraction or preflight rerun)
    calls_before_noop = len(preflight_calls)
    res_noop = node_updater.apply_release(cfg, install_root=install_root, preflight_fn=_pass_preflight)
    assert res_noop.status == node_updater.STATUS_NOOP
    assert len(preflight_calls) == calls_before_noop

    # Switching channel to canary selects 0.3.0-rc1 and preserves 0.2.0 as previous_dir
    res_canary = node_updater.apply_release(
        cfg, install_root=install_root, channel="canary", preflight_fn=_pass_preflight
    )
    assert res_canary.status == node_updater.STATUS_UPDATED
    assert res_canary.channel == "canary"
    assert res_canary.version == "0.3.0-rc1"
    assert Path(res_canary.previous_dir) == Path(res1.active_dir)


def test_apply_release_bad_sha256_and_failing_preflight_rollback_preserving_previous_and_health_json(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _isolate_updater_env(monkeypatch, tmp_path)
    bus_root = env["bus_root"]
    install_root = env["install_root"]

    v1_dir = _seed_active_version(install_root, "0.1.0", "1" * 64)
    pointer_before = (install_root / "current.json").read_bytes()

    _, real_sha = _make_release_tarball(bus_root, "edge-0.2.0.tar.gz", "0.2.0")
    cfg = node_config.init_node_config(
        hostname="devbox",
        email_local="alice",
        bus_root=bus_root,
        os_mode="linux",
        channel="stable",
        brain_dir=env["brain_dir"],
    )

    # Case A: Bad SHA-256 -> rollback, previous/current.json untouched, health.json written
    _write_manifest(
        bus_root,
        {"stable": {"version": "0.2.0", "archive_path": "releases/edge-0.2.0.tar.gz", "sha256": "f" * 64}},
    )
    res_bad_sha = node_updater.apply_release(cfg, install_root=install_root, preflight_fn=lambda _: (True, "ok"))
    assert res_bad_sha.status == node_updater.STATUS_ROLLED_BACK
    assert (install_root / "current.json").read_bytes() == pointer_before
    assert (v1_dir / "ACTIVE_SENTINEL.txt").read_text(encoding="utf-8") == "locked-0.1.0\n"

    health_path = bus_root / "nodes" / cfg.node_id / "health.json"
    assert health_path.is_file()
    health_sha = json.loads(health_path.read_text(encoding="utf-8"))
    assert health_sha["status"] != "OK"
    assert "sha" in health_sha.get("reason", "").lower() or "checksum" in health_sha.get("reason", "").lower()

    # Case B: Valid SHA-256 but failing preflight -> rollback, previous untouched, health.json updated
    _write_manifest(
        bus_root,
        {"stable": {"version": "0.2.0", "archive_path": "releases/edge-0.2.0.tar.gz", "sha256": real_sha}},
    )
    res_bad_pre = node_updater.apply_release(
        cfg, install_root=install_root, preflight_fn=lambda _: (False, "preflight hooks broken")
    )
    assert res_bad_pre.status == node_updater.STATUS_ROLLED_BACK
    assert (install_root / "current.json").read_bytes() == pointer_before
    assert (v1_dir / "ACTIVE_SENTINEL.txt").read_text(encoding="utf-8") == "locked-0.1.0\n"

    health_pre = json.loads(health_path.read_text(encoding="utf-8"))
    assert health_pre["status"] != "OK"
    assert "preflight" in health_pre.get("reason", "").lower() or "hooks" in health_pre.get("reason", "").lower()


def test_cli_node_update_routes_and_handles_offline_bus_nonzero(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env = _isolate_updater_env(monkeypatch, tmp_path)
    bus_root = env["bus_root"]
    install_root = env["install_root"]
    _seed_active_version(install_root, "0.1.0", "a" * 64)
    _, sha_v2 = _make_release_tarball(bus_root, "edge-0.2.0.tar.gz", "0.2.0")
    _write_manifest(
        bus_root,
        {"stable": {"version": "0.2.0", "archive_path": "releases/edge-0.2.0.tar.gz", "sha256": sha_v2}},
    )
    node_config.init_node_config(
        hostname="devbox",
        email_local="alice",
        bus_root=bus_root,
        os_mode="linux",
        channel="stable",
        brain_dir=env["brain_dir"],
    )

    monkeypatch.setattr(doctor_cli, "probe_all_tools", lambda: _make_probes(("python", "git", "uv")))
    monkeypatch.setattr(doctor_checks, "probe_all_tools", lambda: _make_probes(("python", "git", "uv")))

    # Offline bus root fails non-zero
    offline_bus = tmp_path / "offline-bus-missing"
    with pytest.raises(node_bus.BusOfflineError):
        node_updater.apply_release(
            node_config.load_node_config(),
            install_root=install_root,
            transport=node_bus.LocalBusTransport(offline_bus),
        )
    rc_offline = node_cli.main(["update", "--install-root", str(install_root), "--bus-root", str(offline_bus)])
    capsys.readouterr()
    assert rc_offline != 0

    # Online CLI update runs real apply_release + doctor preflight end-to-end
    rc_ok = node_cli.main(["update", "--install-root", str(install_root), "--json"])
    out_ok = capsys.readouterr().out
    assert rc_ok == 0
    assert json.loads(out_ok)["status"] == node_updater.STATUS_UPDATED


# ---------------------------------------------------------------------------
# 3. `scripts/setup-node.{ps1,sh}` Bootstrap Scripts & Zero-PII
# ---------------------------------------------------------------------------


def test_setup_node_scripts_exist_valid_syntax_and_zero_pii() -> None:
    ps1_path = REPO_ROOT / "scripts" / "setup-node.ps1"
    sh_path = REPO_ROOT / "scripts" / "setup-node.sh"
    assert ps1_path.is_file(), "scripts/setup-node.ps1 must exist"
    assert sh_path.is_file(), "scripts/setup-node.sh must exist"

    ps1_text = ps1_path.read_text(encoding="utf-8")
    sh_text = sh_path.read_text(encoding="utf-8")

    for label, text in (("setup-node.ps1", ps1_text), ("setup-node.sh", sh_text)):
        assert "uv" in text, f"{label} must bootstrap uv"
        assert "3.11" in text, f"{label} must target Python >= 3.11"
        assert "cache_python_executable" in text, f"{label} must invoke cache_python_executable"
        assert "node sync" in text, f"{label} must schedule edge node sync"
        assert "node update" in text, f"{label} must schedule edge node update"
        # Zero hardcoded PII
        lowered = text.lower()
        for forbidden in ("@gmail.com", "c:\\users\\oguz", "/home/oguz", "oguz_"):
            assert forbidden not in lowered, f"{label} contains hardcoded PII token {forbidden!r}"

    # Windows Task Scheduler in .ps1; launchd / cron in .sh
    assert "ScheduledTask" in ps1_text or "schtasks" in ps1_text.lower()
    assert "launchd" in sh_text.lower() or "launchctl" in sh_text.lower() or "crontab" in sh_text.lower()

    if os.name == "posix":
        proc = subprocess.run(["bash", "-n", str(sh_path)], capture_output=True, text=True, timeout=10)
        assert proc.returncode == 0, f"bash -n failed on setup-node.sh: {proc.stderr}"


# ---------------------------------------------------------------------------
# 4. Standards Gate: CC <= 10 & Stdlib-Only
# ---------------------------------------------------------------------------


def test_slice3_updater_and_doctor_cc_budget_and_stdlib_only() -> None:
    files = [
        REPO_ROOT / "tools" / "node" / "updater.py",
        REPO_ROOT / "tools" / "node" / "cli.py",
        REPO_ROOT / "tools" / "doctor" / "cli.py",
    ]
    stdlib_names = sys.stdlib_module_names
    for path in files:
        src = path.read_text(encoding="utf-8")
        cc_res = gate_cc.compute_py_fallback_max_cc(src)
        assert cc_res is not None
        max_cc, fn_name = cc_res
        assert max_cc <= 10, f"{path.name}:{fn_name} has CC={max_cc} > 10"

        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top in stdlib_names or top == "tools"
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".")[0]
                assert top in stdlib_names or top == "tools"
