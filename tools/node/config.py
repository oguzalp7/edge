"""
Deterministic node identity, `~/.edge/node.json` manifest, and fail-closed brain ownership lock.
@intent Manage zero-PII node identity validation, OS alias mapping, and 1:1 brain ownership lock
@concepts node-identity, atomic-state-store, abac
@invariants [INV-BRIGADE-CROSS-OS-ENV], [INV-BRIGADE-ATOMIC-STATE]
"""

from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any, Dict, Optional, Tuple, Union

from tools.common.env import detect_os_mode, get_brain_dir, get_edge_home
from tools.common.fs import atomic_write_json, atomic_write_text
from tools.common.paths import normalize_target_path

OS_ALIAS_MAP: Dict[str, str] = {
    "windows": "win",
    "macos": "mac",
    "wsl": "wsl",
    "linux": "linux",
}
_VALID_OS_ALIASES = frozenset(OS_ALIAS_MAP.values())
MAX_NODE_ID_LENGTH: int = 64
NODE_OWNER_FILENAME: str = ".edge-node-owner"
VALID_CHANNELS: Tuple[str, ...] = ("canary", "stable")
VALID_PRIVACY_TIERS: Tuple[str, ...] = ("raw-compact", "redacted-packet")
_SEGMENT_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$")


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
        return {
            "node_id": self.node_id,
            "hostname": self.hostname,
            "email_local": self.email_local,
            "os": self.os,
            "bus_root": self.bus_root,
            "captain_email": self.captain_email,
            "maintainer_github": self.maintainer_github,
            "github_org": self.github_org,
            "privacy_tier": self.privacy_tier,
            "channel": self.channel,
            "schema_version": self.schema_version,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "NodeConfig":
        """Deserialize NodeConfig with schema-resilient defaults."""
        if not isinstance(data, dict):
            raise ValueError("NodeConfig payload must be a JSON object")
        return cls(
            node_id=str(data.get("node_id", "")),
            hostname=str(data.get("hostname", "")),
            email_local=str(data.get("email_local", "")),
            os=str(data.get("os", "")),
            bus_root=str(data.get("bus_root", "")),
            captain_email=str(data.get("captain_email", "")),
            maintainer_github=str(data.get("maintainer_github", "")),
            github_org=str(data.get("github_org", "")),
            privacy_tier=str(data.get("privacy_tier", "raw-compact") or "raw-compact"),
            channel=str(data.get("channel", "stable") or "stable"),
            schema_version=str(data.get("schema_version", "1.0") or "1.0"),
        )


def get_node_config_path() -> Path:
    """Return canonical path to `~/.edge/node.json` honoring `EDGE_HOME`."""
    return get_edge_home() / "node.json"


def _sanitize_segment(raw: str) -> str:
    """Normalize a raw hostname or email local-part into a valid ABAC segment."""
    cleaned = raw.strip().lower().replace("_", "-").replace(" ", "-")
    return re.sub(r"-+", "-", cleaned)


def _validate_segment(segment: str, label: str) -> None:
    """Validate a single node_id segment against ABAC rules."""
    if not segment or ".." in segment or not _SEGMENT_RE.match(segment):
        raise ValueError(f"Invalid {label} segment in node_id: {segment!r}")


def build_node_id(hostname: str, email_local: str, os_mode: Optional[str] = None) -> str:
    """Build and validate a canonical `hostname__email_local__os` node identifier."""
    resolved_mode = os_mode if os_mode is not None else detect_os_mode()
    os_alias = OS_ALIAS_MAP.get(resolved_mode)
    if not os_alias:
        raise ValueError(f"Unsupported OS mode for node_id: {resolved_mode!r}")

    host_seg = _sanitize_segment(hostname)
    email_seg = _sanitize_segment(email_local)
    candidate = f"{host_seg}__{email_seg}__{os_alias}"
    return validate_node_id(candidate)


def validate_node_id(node_id: str) -> str:
    """Validate `hostname__email_local__os` against ABAC regex, length <= 64, and OS alias rules."""
    if not isinstance(node_id, str) or not node_id:
        raise ValueError("node_id must be a non-empty string")
    if len(node_id) > MAX_NODE_ID_LENGTH:
        raise ValueError(f"node_id exceeds {MAX_NODE_ID_LENGTH} characters: {len(node_id)}")

    parts = node_id.split("__")
    if len(parts) != 3:
        raise ValueError(f"node_id must have exactly 3 '__'-delimited segments: {node_id!r}")

    host_seg, email_seg, os_alias = parts
    _validate_segment(host_seg, "hostname")
    _validate_segment(email_seg, "email_local")
    if os_alias not in _VALID_OS_ALIASES:
        raise ValueError(f"Invalid OS alias in node_id: {os_alias!r}")
    return node_id


def parse_node_id(node_id: str) -> Tuple[str, str, str]:
    """Losslessly parse a canonical node_id into `(hostname, email_local, os)` or raise ValueError."""
    validated = validate_node_id(node_id)
    host_seg, email_seg, os_alias = validated.split("__")
    return host_seg, email_seg, os_alias


def lock_brain_owner(brain_dir: Path, node_id: str) -> Path:
    """Claim or verify fail-closed `<brain_dir>/.edge-node-owner` lock for `node_id`."""
    validate_node_id(node_id)
    lock_path = Path(brain_dir) / NODE_OWNER_FILENAME
    if lock_path.exists():
        existing = lock_path.read_text(encoding="utf-8").strip()
        if existing != node_id:
            raise NodeOwnerConflictError(
                f"Brain directory {brain_dir} is already locked to {existing!r}; cannot bind {node_id!r}"
            )
        return lock_path

    atomic_write_text(lock_path, node_id + "\n")
    return lock_path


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
    if privacy_tier not in VALID_PRIVACY_TIERS:
        raise ValueError(f"Invalid privacy_tier: {privacy_tier!r}")
    if channel not in VALID_CHANNELS:
        raise ValueError(f"Invalid channel: {channel!r}")

    node_id = build_node_id(hostname, email_local, os_mode=os_mode)
    host_seg, email_seg, os_alias = parse_node_id(node_id)
    target_brain = Path(brain_dir) if brain_dir is not None else get_brain_dir()
    lock_brain_owner(target_brain, node_id)

    cfg = NodeConfig(
        node_id=node_id,
        hostname=host_seg,
        email_local=email_seg,
        os=os_alias,
        bus_root=str(normalize_target_path(bus_root)),
        captain_email=captain_email,
        maintainer_github=maintainer_github,
        github_org=github_org,
        privacy_tier=privacy_tier,
        channel=channel,
    )
    target_cfg = Path(config_path) if config_path is not None else get_node_config_path()
    atomic_write_json(target_cfg, cfg.to_dict())
    return cfg


def load_node_config(config_path: Optional[Path] = None) -> NodeConfig:
    """Load and validate NodeConfig from `config_path` or `~/.edge/node.json`."""
    target_cfg = Path(config_path) if config_path is not None else get_node_config_path()
    if not target_cfg.is_file():
        raise FileNotFoundError(f"Node config not found: {target_cfg}")
    payload = json.loads(target_cfg.read_text(encoding="utf-8"))
    cfg = NodeConfig.from_dict(payload)
    validate_node_id(cfg.node_id)
    return cfg
