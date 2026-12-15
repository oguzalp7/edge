"""Companion unit tests for tools/common/env.py configuration and path resolution."""

from pathlib import Path
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.common import env  # noqa: E402


def test_machine_config_roundtrip_and_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    edge_home = tmp_path / "edge_home"
    agy_dir = tmp_path / "agy_dir"
    monkeypatch.setenv("EDGE_HOME", str(edge_home))
    monkeypatch.setenv("EDGE_ANTIGRAVITY_DIR", str(agy_dir))

    cfg = env.MachineConfig(os_mode="linux", hooks_mode="session", install_profile="core", wsl_distro="")
    saved = env.save_machine_config(cfg)
    assert saved == edge_home / "machine.json"
    loaded = env.load_machine_config(saved)
    assert loaded.os_mode == "linux"
    assert loaded.hooks_mode == "session"

    assert env.get_antigravity_data_dir() == agy_dir
    assert env.get_brain_dir() == agy_dir / "brain"
    assert env.get_active_stations_path() == agy_dir / "edge_active_stations.json"
    assert env.get_active_sessions_dir() == agy_dir / "edge_active_sessions"


def test_resolve_host_path_empty_and_wsl_drive(monkeypatch: pytest.MonkeyPatch) -> None:
    assert env.resolve_host_path("") == Path("")
    monkeypatch.setattr(env, "detect_os_mode", lambda: "wsl")
    assert env.resolve_host_path(r"D:\repo\file.py").as_posix() == "/mnt/d/repo/file.py"


def test_machine_config_auto_tunnel_defaults_and_legacy_missing_field(tmp_path: Path) -> None:
    cfg = env.MachineConfig()
    assert cfg.auto_tunnel is True
    assert cfg.to_dict()["auto_tunnel"] is True

    # Legacy JSON without auto_tunnel defaults to True
    legacy = env.MachineConfig.from_dict({"schema_version": "1.0", "os_mode": "linux"})
    assert legacy.auto_tunnel is True

    # Persisting False round-trips cleanly through machine.json
    cfg_path = tmp_path / "machine.json"
    env.save_machine_config(env.MachineConfig(auto_tunnel=False), cfg_path)
    loaded = env.load_machine_config(cfg_path)
    assert loaded.auto_tunnel is False


@pytest.mark.parametrize(
    ("raw_value", "expected"),
    [
        (True, True),
        (False, False),
        ("true", True),
        ("TRUE", True),
        ("1", True),
        ("yes", True),
        ("on", True),
        ("false", False),
        ("FALSE", False),
        ("0", False),
        ("no", False),
        ("off", False),
        ("  False  ", False),
        (0, False),
        (1, True),
        (None, True),
    ],
)
def test_machine_config_auto_tunnel_bool_and_string_coercion(
    raw_value: object, expected: bool
) -> None:
    parsed = env.MachineConfig.from_dict({"auto_tunnel": raw_value})
    assert parsed.auto_tunnel is expected


def test_public_atomic_write_text_and_tunnels_registry_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    edge_home = tmp_path / "edge_home"
    monkeypatch.setenv("EDGE_HOME", str(edge_home))
    monkeypatch.delenv("EDGE_TUNNELS_REGISTRY_FILE", raising=False)

    reg_path = env.get_tunnels_registry_path()
    assert reg_path == edge_home / "tunnels.json"

    target = edge_home / "nested" / "sample.json"
    written = env.atomic_write_text(target, '{"ok": true}\n')
    assert written == target
    assert target.read_text(encoding="utf-8") == '{"ok": true}\n'
    # Atomic write leaves no stray temporary files behind
    leftovers = [p for p in target.parent.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []
