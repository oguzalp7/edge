"""
Channel-aware release updater with SHA-256 verification, doctor preflight, and versioned atomic swap/rollback.
@intent Safely apply verified holding-bus releases via versioned directories and `current.json` pointer swaps
@concepts federated-bus, release-updater, atomic-state-store
@invariants [INV-BRIGADE-CROSS-OS-ENV], [INV-BRIGADE-ATOMIC-STATE]
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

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
        raise NotImplementedError("ReleaseChannelEntry.to_dict is not implemented yet")

    @classmethod
    def from_dict(cls, data: Dict[str, Any], channel: str = "stable") -> "ReleaseChannelEntry":
        """Deserialize ReleaseChannelEntry from manifest dictionary."""
        raise NotImplementedError("ReleaseChannelEntry.from_dict is not implemented yet")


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
        raise NotImplementedError("UpdateResult.to_dict is not implemented yet")


def compute_file_sha256(path: Path) -> str:
    """Compute lowercase hex SHA-256 digest of a file on disk."""
    raise NotImplementedError("compute_file_sha256 is not implemented yet")


def load_current_pointer(install_root: Path) -> Dict[str, Any]:
    """Load `<install_root>/current.json` or return an empty dict if not initialized."""
    raise NotImplementedError("load_current_pointer is not implemented yet")


def apply_release(
    config: NodeConfig,
    *,
    install_root: Path,
    transport: Optional[LocalBusTransport] = None,
    channel: Optional[str] = None,
    preflight_fn: Optional[Callable[[Path], Tuple[bool, str]]] = None,
) -> UpdateResult:
    """Verify release SHA-256 and preflight, then swap `current.json` or roll back and record `health.json`."""
    raise NotImplementedError("apply_release is not implemented yet")
