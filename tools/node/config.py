"""
Deterministic node identity, `~/.edge/node.json` manifest, and fail-closed brain ownership lock.
@intent Manage zero-PII node identity validation, OS alias mapping, and 1:1 brain ownership lock
@concepts node-identity, atomic-state-store, abac
@invariants [INV-BRIGADE-CROSS-OS-ENV], [INV-BRIGADE-ATOMIC-STATE]
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Union

OS_ALIAS_MAP: Dict[str, str] = {
    "windows": "win",
    "macos": "mac",
    "wsl": "wsl",
    "linux": "linux",
}
MAX_NODE_ID_LENGTH: int = 64
NODE_OWNER_FILENAME: str = ".edge-node-owner"
VALID_CHANNELS: Tuple[str, ...] = ("canary", "stable")


class NodeOwnerConflictError(RuntimeError):
    """Raised when a brain directory is already bound to a different node_id."""


@dataclass
class NodeConfig:
    """Per-node federated bus manifest persisted at `~/.edge/node.json`."""

    node_id: str
    hostname: str
    email_local: str
    os: str
    bus_root: str
    captain_email: str = ""
    maintainer_github: str = ""
    github_org: str = ""
    privacy_tier: str = "raw-compact"
    channel: str = "stable"
    schema_version: str = "1.0"

    def to_dict(self) -> Dict[str, Any]:
        """Serialize NodeConfig into a JSON-compatible dictionary."""
        raise NotImplementedError("NodeConfig.to_dict is not implemented yet")

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "NodeConfig":
        """Deserialize NodeConfig with schema-resilient defaults."""
        raise NotImplementedError("NodeConfig.from_dict is not implemented yet")


def get_node_config_path() -> Path:
    """Return canonical path to `~/.edge/node.json` honoring `EDGE_HOME`."""
    raise NotImplementedError("get_node_config_path is not implemented yet")


def build_node_id(hostname: str, email_local: str, os_mode: Optional[str] = None) -> str:
    """Build and validate a canonical `hostname__email_local__os` node identifier."""
    raise NotImplementedError("build_node_id is not implemented yet")


def validate_node_id(node_id: str) -> str:
    """Validate `hostname__email_local__os` against ABAC regex, length <= 64, and OS alias rules."""
    raise NotImplementedError("validate_node_id is not implemented yet")


def parse_node_id(node_id: str) -> Tuple[str, str, str]:
    """Losslessly parse a canonical node_id into `(hostname, email_local, os)` or raise ValueError."""
    raise NotImplementedError("parse_node_id is not implemented yet")


def lock_brain_owner(brain_dir: Path, node_id: str) -> Path:
    """Claim or verify fail-closed `<brain_dir>/.edge-node-owner` lock for `node_id`."""
    raise NotImplementedError("lock_brain_owner is not implemented yet")


def init_node_config(
    hostname: str,
    email_local: str,
    bus_root: Union[str, Path],
    *,
    os_mode: Optional[str] = None,
    captain_email: str = "",
    maintainer_github: str = "",
    github_org: str = "",
    privacy_tier: str = "raw-compact",
    channel: str = "stable",
    brain_dir: Optional[Path] = None,
    config_path: Optional[Path] = None,
) -> NodeConfig:
    """Initialize and atomically persist `node.json` after enforcing the fail-closed brain lock."""
    raise NotImplementedError("init_node_config is not implemented yet")


def load_node_config(config_path: Optional[Path] = None) -> NodeConfig:
    """Load and validate NodeConfig from `config_path` or `~/.edge/node.json`."""
    raise NotImplementedError("load_node_config is not implemented yet")
