"""
Local-folder holding bus transport and LF-normalized SHA-256 CONTEXT.md diff registry.
@intent Provide atomic gzip/JSON bus I/O, offline detection, and SSOT-preserving diff status checks
@concepts federated-bus, atomic-state-store, ontology-registry
@invariants [INV-BRIGADE-CROSS-OS-ENV], [INV-BRIGADE-ATOMIC-STATE]
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Sequence, Union

CONTEXT_STATUS_CURRENT: str = "CURRENT"
CONTEXT_STATUS_STALE: str = "STALE_CONTEXT"
CONTEXT_STATUS_CONFLICT: str = "CONTEXT_CONFLICT"


class BusOfflineError(RuntimeError):
    """Raised when the configured local-folder bus root is missing, unmounted, or inaccessible."""


@dataclass
class ContextDiffRecord:
    """Single-node domain diff entry persisted under `registry/<node_id>/<domain>.json`."""

    domain: str
    base_sha: str
    observed_diff: str

    def to_dict(self) -> Dict[str, Any]:
        """Serialize strictly to `{base_sha, domain, observed_diff}`."""
        raise NotImplementedError("ContextDiffRecord.to_dict is not implemented yet")

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ContextDiffRecord":
        """Deserialize a ContextDiffRecord from JSON dictionary."""
        raise NotImplementedError("ContextDiffRecord.from_dict is not implemented yet")


@dataclass
class ContextStatus:
    """Aggregated SSOT staleness and multi-node conflict status for a domain CONTEXT.md."""

    status: str
    domain: str
    ssot_sha: str
    stale_nodes: List[str] = field(default_factory=list)
    divergent_nodes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """Serialize ContextStatus into a JSON-compatible dictionary."""
        raise NotImplementedError("ContextStatus.to_dict is not implemented yet")


class LocalBusTransport:
    """Atomic stdlib-only local-folder transport targeting `Edge-Holding-Bus/`."""

    def __init__(self, bus_root: Union[str, Path]) -> None:
        self.bus_root: Path = Path(bus_root)

    def ensure_online(self) -> Path:
        """Verify `bus_root` is mounted and accessible or raise `BusOfflineError`."""
        raise NotImplementedError("LocalBusTransport.ensure_online is not implemented yet")

    def node_dir(self, node_id: str) -> Path:
        """Return `nodes/<node_id>` path inside the holding bus."""
        raise NotImplementedError("LocalBusTransport.node_dir is not implemented yet")

    def registry_dir(self, node_id: str) -> Path:
        """Return `registry/<node_id>` path inside the holding bus."""
        raise NotImplementedError("LocalBusTransport.registry_dir is not implemented yet")

    def shared_distilled_dir(self) -> Path:
        """Return `shared-distilled` read-only directory inside the holding bus."""
        raise NotImplementedError("LocalBusTransport.shared_distilled_dir is not implemented yet")

    def write_gzip_jsonl_atomic(self, relative_path: Union[str, Path], lines: Sequence[str]) -> Path:
        """Write UTF-8 JSONL lines as gzip to a sibling `.tmp` file and atomically `os.replace`."""
        raise NotImplementedError("LocalBusTransport.write_gzip_jsonl_atomic is not implemented yet")

    def write_json_atomic(self, relative_path: Union[str, Path], payload: Any) -> Path:
        """Atomically write a JSON payload under `bus_root`."""
        raise NotImplementedError("LocalBusTransport.write_json_atomic is not implemented yet")

    def read_json(self, relative_path: Union[str, Path]) -> Any:
        """Read and parse a JSON file under `bus_root`."""
        raise NotImplementedError("LocalBusTransport.read_json is not implemented yet")


def compute_lf_sha256(content: Union[str, bytes]) -> str:
    """Compute SHA-256 hex digest over LF-normalized UTF-8 bytes."""
    raise NotImplementedError("compute_lf_sha256 is not implemented yet")


def write_context_diff(
    transport: LocalBusTransport,
    node_id: str,
    domain: str,
    ssot_context_text: Union[str, bytes],
    observed_diff: str,
) -> Path:
    """Record `{base_sha, domain, observed_diff}` in `registry/<node_id>/` without modifying SSOT."""
    raise NotImplementedError("write_context_diff is not implemented yet")


def detect_context_status(
    transport: LocalBusTransport,
    domain: str,
    ssot_context_text: Union[str, bytes],
) -> ContextStatus:
    """Evaluate all node diff records for `domain` to flag `STALE_CONTEXT` or `CONTEXT_CONFLICT`."""
    raise NotImplementedError("detect_context_status is not implemented yet")
