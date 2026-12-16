"""
Channel-aware release updater with SHA-256 verification, doctor preflight, and versioned atomic swap/rollback.
@intent Safely apply verified holding-bus releases via versioned directories and `current.json` pointer swaps
@concepts federated-bus, release-updater, atomic-state-store
@invariants [INV-BRIGADE-CROSS-OS-ENV], [INV-BRIGADE-ATOMIC-STATE]
"""

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tarfile
from typing import Any, Callable, Dict, Optional, Tuple

from tools.common.fs import atomic_write_json

from .bus import LocalBusTransport
from .config import NodeConfig

RELEASE_MANIFEST_REL_PATH: str = "releases/release-manifest.json"
CURRENT_POINTER_FILENAME: str = "current.json"
HEALTH_FILENAME: str = "health.json"

STATUS_UPDATED: str = "UPDATED"
STATUS_NOOP: str = "NOOP"
STATUS_ROLLED_BACK: str = "ROLLED_BACK"


@dataclass
class ReleaseChannelEntry:
    """Single channel entry inside `releases/release-manifest.json`."""

    version: str
    archive_path: str
    sha256: str
    channel: str = "stable"

    def to_dict(self) -> Dict[str, Any]:
        """Serialize ReleaseChannelEntry into a JSON-compatible dictionary."""
        return {
            "version": self.version,
            "archive_path": self.archive_path,
            "sha256": self.sha256,
            "channel": self.channel,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any], channel: str = "stable") -> "ReleaseChannelEntry":
        """Deserialize ReleaseChannelEntry from manifest dictionary."""
        return cls(
            version=str(data.get("version", "")),
            archive_path=str(data.get("archive_path", "")),
            sha256=str(data.get("sha256", "")).lower(),
            channel=str(data.get("channel") or channel),
        )


@dataclass
class UpdateResult:
    """Structured outcome of `apply_release` (`UPDATED`, `NOOP`, or `ROLLED_BACK`)."""

    status: str
    channel: str
    version: str
    sha256: str
    active_dir: str = ""
    previous_dir: str = ""
    health_path: str = ""
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """Serialize UpdateResult into a JSON-compatible dictionary."""
        return {
            "status": self.status,
            "channel": self.channel,
            "version": self.version,
            "sha256": self.sha256,
            "active_dir": self.active_dir,
            "previous_dir": self.previous_dir,
            "health_path": self.health_path,
            "reason": self.reason,
        }


def compute_file_sha256(path: Path) -> str:
    """Compute lowercase hex SHA-256 digest of a file on disk."""
    hasher = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest().lower()


def load_current_pointer(install_root: Path) -> Dict[str, Any]:
    """Load `<install_root>/current.json` or return an empty dict if not initialized."""
    pointer_path = Path(install_root) / CURRENT_POINTER_FILENAME
    if not pointer_path.is_file():
        return {}
    data = json.loads(pointer_path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def _default_preflight_fn(staged_dir: Path) -> Tuple[bool, str]:
    """Run `tools.doctor.cli.run_doctor` against `staged_dir`."""
    from tools.doctor import cli as doctor_cli

    args = argparse.Namespace(
        plugin_root=str(staged_dir),
        init=False,
        hooks_mode=None,
        profile=None,
        wsl_distro=None,
        auto_tunnel=None,
    )
    report = doctor_cli.run_doctor(args)
    if not report.hooks_health.get("ok"):
        issues = ", ".join(report.hooks_health.get("issues", [])) or "hooks unhealthy"
        return False, f"preflight hooks failed: {issues}"
    missing = [t for t in ("python", "git") if not report.tools.get(t, {}).get("available")]
    if missing:
        return False, f"preflight missing core tools: {', '.join(missing)}"
    return True, "preflight ok"


def _write_health_failure(
    transport: LocalBusTransport,
    node_id: str,
    entry: ReleaseChannelEntry,
    reason: str,
) -> Path:
    """Record rollback failure telemetry in `nodes/<node_id>/health.json`."""
    payload = {
        "node_id": node_id,
        "status": "ROLLBACK",
        "channel": entry.channel,
        "target_version": entry.version,
        "sha256": entry.sha256,
        "reason": reason,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    return transport.write_json_atomic(Path("nodes") / node_id / HEALTH_FILENAME, payload)


def _extract_release_tarball(archive_path: Path, target_dir: Path) -> None:
    """Safely extract a `.tar.gz` release archive into `target_dir`."""
    target_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive_path, "r:gz") as tar:
        if hasattr(tarfile, "data_filter"):
            tar.extractall(target_dir, filter="data")
        else:
            tar.extractall(target_dir)


def _rollback_result(
    transport: LocalBusTransport,
    node_id: str,
    entry: ReleaseChannelEntry,
    pointer: Dict[str, Any],
    reason: str,
) -> UpdateResult:
    """Write `health.json` and return a `ROLLED_BACK` result leaving `current.json` untouched."""
    hp = _write_health_failure(transport, node_id, entry, reason)
    return UpdateResult(
        status=STATUS_ROLLED_BACK,
        channel=entry.channel,
        version=entry.version,
        sha256=entry.sha256,
        active_dir=str(pointer.get("active_dir", "")),
        previous_dir=str(pointer.get("previous_dir", "")),
        health_path=str(hp),
        reason=reason,
    )


def _load_channel_entry(bus: LocalBusTransport, target_channel: str) -> ReleaseChannelEntry:
    """Read `release-manifest.json` and return the entry for `target_channel`."""
    manifest = bus.read_json(RELEASE_MANIFEST_REL_PATH)
    channel_data = manifest.get("channels", {}).get(target_channel)
    if not isinstance(channel_data, dict):
        raise ValueError(f"Release manifest missing channel: {target_channel!r}")
    return ReleaseChannelEntry.from_dict(channel_data, channel=target_channel)


def _is_noop_release(pointer: Dict[str, Any], entry: ReleaseChannelEntry) -> bool:
    """Return True if `pointer` already points to an existing directory matching `entry.sha256`."""
    prev_active = str(pointer.get("active_dir", ""))
    return bool(pointer.get("sha256") == entry.sha256 and prev_active and Path(prev_active).is_dir())


def apply_release(
    config: NodeConfig,
    *,
    install_root: Path,
    transport: Optional[LocalBusTransport] = None,
    channel: Optional[str] = None,
    preflight_fn: Optional[Callable[[Path], Tuple[bool, str]]] = None,
) -> UpdateResult:
    """Verify release SHA-256 and preflight, then swap `current.json` or roll back and record `health.json`."""
    bus = transport if transport is not None else LocalBusTransport(config.bus_root)
    bus.ensure_online()
    target_channel = channel or config.channel or "stable"
    entry = _load_channel_entry(bus, target_channel)
    root = Path(install_root)
    pointer = load_current_pointer(root)
    prev_active = str(pointer.get("active_dir", ""))

    if _is_noop_release(pointer, entry):
        return UpdateResult(
            status=STATUS_NOOP,
            channel=target_channel,
            version=entry.version,
            sha256=entry.sha256,
            active_dir=prev_active,
            previous_dir=str(pointer.get("previous_dir", "")),
        )

    archive_file = bus.bus_root / entry.archive_path
    if not archive_file.is_file() or compute_file_sha256(archive_file) != entry.sha256:
        return _rollback_result(bus, config.node_id, entry, pointer, "SHA-256 checksum mismatch")

    staged_dir = root / "versions" / f"{entry.version}-{entry.sha256[:8]}"
    _extract_release_tarball(archive_file, staged_dir)
    ok, reason = (preflight_fn or _default_preflight_fn)(staged_dir)
    if not ok:
        return _rollback_result(bus, config.node_id, entry, pointer, reason)

    atomic_write_json(
        root / CURRENT_POINTER_FILENAME,
        {
            "version": entry.version,
            "sha256": entry.sha256,
            "channel": target_channel,
            "active_dir": str(staged_dir),
            "previous_dir": prev_active,
        },
    )
    return UpdateResult(
        status=STATUS_UPDATED,
        channel=target_channel,
        version=entry.version,
        sha256=entry.sha256,
        active_dir=str(staged_dir),
        previous_dir=prev_active,
    )
