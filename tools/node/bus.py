"""
Local-folder holding bus transport and LF-normalized SHA-256 CONTEXT.md diff registry.
@intent Provide atomic gzip/JSON bus I/O, offline detection, and SSOT-preserving diff status checks
@concepts federated-bus, atomic-state-store, ontology-registry
@invariants [INV-BRIGADE-CROSS-OS-ENV], [INV-BRIGADE-ATOMIC-STATE]
"""

from dataclasses import dataclass, field
import gzip
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Dict, List, Sequence, Tuple, Union

from tools.common.fs import atomic_write_json
from tools.common.paths import normalize_target_path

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
        return {
            "base_sha": self.base_sha,
            "domain": self.domain,
            "observed_diff": self.observed_diff,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ContextDiffRecord":
        """Deserialize a ContextDiffRecord from JSON dictionary."""
        return cls(
            domain=str(data.get("domain", "")),
            base_sha=str(data.get("base_sha", "")),
            observed_diff=str(data.get("observed_diff", "")),
        )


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
        return {
            "status": self.status,
            "domain": self.domain,
            "ssot_sha": self.ssot_sha,
            "stale_nodes": list(self.stale_nodes),
            "divergent_nodes": list(self.divergent_nodes),
        }


class LocalBusTransport:
    """Atomic stdlib-only local-folder transport targeting `Edge-Holding-Bus/`."""

    def __init__(self, bus_root: Union[str, Path]) -> None:
        self.bus_root: Path = normalize_target_path(bus_root)

    def ensure_online(self) -> Path:
        """Verify `bus_root` is mounted and accessible or raise `BusOfflineError`."""
        if not self.bus_root.is_dir():
            raise BusOfflineError(f"Holding bus root is offline or missing: {self.bus_root}")
        return self.bus_root

    def node_dir(self, node_id: str) -> Path:
        """Return `nodes/<node_id>` path inside the holding bus."""
        return self.bus_root / "nodes" / node_id

    def registry_dir(self, node_id: str) -> Path:
        """Return `registry/<node_id>` path inside the holding bus."""
        return self.bus_root / "registry" / node_id

    def shared_distilled_dir(self) -> Path:
        """Return `shared-distilled` read-only directory inside the holding bus."""
        return self.bus_root / "shared-distilled"

    def write_gzip_jsonl_atomic(self, relative_path: Union[str, Path], lines: Sequence[str]) -> Path:
        """Write UTF-8 JSONL lines as gzip to a sibling `.tmp` file and atomically `os.replace`."""
        self.ensure_online()
        target = self.bus_root / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = ("\n".join(line.rstrip("\r\n") for line in lines) + "\n").encode("utf-8")

        fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.tmp.")
        tmp_path = Path(tmp_name)
        fd_closed = False
        try:
            with os.fdopen(fd, "wb") as raw_fh:
                fd_closed = True
                with gzip.GzipFile(fileobj=raw_fh, mode="wb") as gz_fh:
                    gz_fh.write(payload)
            os.replace(tmp_path, target)
        finally:
            if not fd_closed:
                os.close(fd)
            tmp_path.unlink(missing_ok=True)
        return target

    def write_json_atomic(self, relative_path: Union[str, Path], payload: Any) -> Path:
        """Atomically write a JSON payload under `bus_root`."""
        self.ensure_online()
        target = self.bus_root / relative_path
        atomic_write_json(target, payload)
        return target

    def read_json(self, relative_path: Union[str, Path]) -> Any:
        """Read and parse a JSON file under `bus_root`."""
        self.ensure_online()
        target = self.bus_root / relative_path
        return json.loads(target.read_text(encoding="utf-8"))


def compute_lf_sha256(content: Union[str, bytes]) -> str:
    """Compute SHA-256 hex digest over LF-normalized UTF-8 bytes."""
    text = content.decode("utf-8") if isinstance(content, bytes) else content
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def write_context_diff(
    transport: LocalBusTransport,
    node_id: str,
    domain: str,
    ssot_context_text: Union[str, bytes],
    observed_diff: str,
) -> Path:
    """Record `{base_sha, domain, observed_diff}` in `registry/<node_id>/` without modifying SSOT."""
    record = ContextDiffRecord(
        domain=domain,
        base_sha=compute_lf_sha256(ssot_context_text),
        observed_diff=observed_diff,
    )
    rel_path = Path("registry") / node_id / f"{domain}.json"
    return transport.write_json_atomic(rel_path, record.to_dict())


def _collect_domain_diffs(
    transport: LocalBusTransport,
    domain: str,
    ssot_sha: str,
) -> Tuple[List[str], List[Tuple[str, str]]]:
    """Collect stale node IDs and current `(node_id, observed_diff)` pairs for `domain`."""
    registry_root = transport.bus_root / "registry"
    if not registry_root.is_dir():
        return [], []

    stale_nodes: List[str] = []
    current_diffs: List[Tuple[str, str]] = []
    for node_entry in sorted(registry_root.iterdir()):
        diff_file = node_entry / f"{domain}.json"
        if not node_entry.is_dir() or not diff_file.is_file():
            continue
        rec = ContextDiffRecord.from_dict(json.loads(diff_file.read_text(encoding="utf-8")))
        if rec.base_sha != ssot_sha:
            stale_nodes.append(node_entry.name)
        else:
            current_diffs.append((node_entry.name, rec.observed_diff))
    return stale_nodes, current_diffs


def detect_context_status(
    transport: LocalBusTransport,
    domain: str,
    ssot_context_text: Union[str, bytes],
) -> ContextStatus:
    """Evaluate all node diff records for `domain` to flag `STALE_CONTEXT` or `CONTEXT_CONFLICT`."""
    transport.ensure_online()
    ssot_sha = compute_lf_sha256(ssot_context_text)
    stale_nodes, current_diffs = _collect_domain_diffs(transport, domain, ssot_sha)
    distinct_diffs = {diff for _, diff in current_diffs}

    if len(distinct_diffs) > 1:
        return ContextStatus(
            status=CONTEXT_STATUS_CONFLICT,
            domain=domain,
            ssot_sha=ssot_sha,
            stale_nodes=stale_nodes,
            divergent_nodes=[node for node, _ in current_diffs],
        )
    if stale_nodes:
        return ContextStatus(
            status=CONTEXT_STATUS_STALE,
            domain=domain,
            ssot_sha=ssot_sha,
            stale_nodes=stale_nodes,
        )
    return ContextStatus(
        status=CONTEXT_STATUS_CURRENT,
        domain=domain,
        ssot_sha=ssot_sha,
    )
