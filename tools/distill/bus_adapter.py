"""
Federated holding-bus adapter and 2D signal weighting for `edge-distill harvest --bus`.
@intent Unpack multi-node `.jsonl.gz`/`.jsonl` telemetry into `<node_id>/<sid>` sessions and score 2D project x node weight
@concepts federated-bus, delta-sync, zero-token-harvest, 2d-signal-weight
@invariants [INV-DISTILL-ZERO-TOKEN-EXIT], [INV-BRIGADE-ATOMIC-STATE]
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union

from tools.distill.models import DistillWatermarkState, FrictionDigest

PRIORITY_NORMAL: str = "normal"
PRIORITY_HIGH: str = "high"


@dataclass
class MaterializedBusRoots:
    """Unpacked federated bus sessions materialized into local staging transcripts."""

    staging_root: Path
    session_transcripts: Dict[str, Path] = field(default_factory=dict)
    session_nodes: Dict[str, str] = field(default_factory=dict)
    session_projects: Dict[str, str] = field(default_factory=dict)
    nodes_discovered: List[str] = field(default_factory=list)
    records_unpacked: int = 0


@dataclass
class SignalWeightDecision:
    """2D signal weighting decision across distinct canonical projects and affected nodes."""

    scope_class: str
    priority: str = PRIORITY_NORMAL
    ready_for_promotion: bool = False
    distinct_projects: List[str] = field(default_factory=list)
    affected_nodes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """Serialize SignalWeightDecision into a JSON-compatible dictionary."""
        raise NotImplementedError("SignalWeightDecision.to_dict is not implemented yet")


def discover_bus_session_files(bus_root: Union[str, Path]) -> Dict[str, List[Path]]:
    """Discover per-node delta (`nodes/<id>/deltas/*.jsonl(.gz)`) and telemetry (`nodes/<id>/telemetry/**/*.jsonl(.gz)`) files."""
    raise NotImplementedError("discover_bus_session_files is not implemented yet")


def materialize_bus_roots(
    bus_root: Union[str, Path],
    staging_dir: Optional[Path] = None,
) -> MaterializedBusRoots:
    """Unpack bus deltas/telemetry into namespaced `<node_id>/<sid>` transcripts without collisions."""
    raise NotImplementedError("materialize_bus_roots is not implemented yet")


def score_2d_signal_weight(
    source_projects: Sequence[str],
    affected_nodes: Sequence[str],
    scope_class: str = "PLUGIN_CANDIDATE",
) -> SignalWeightDecision:
    """Score 2D signal weight: >=2 projects graduate as PLUGIN_CANDIDATE; same project on >=2 nodes raises high priority without core leak."""
    raise NotImplementedError("score_2d_signal_weight is not implemented yet")


def harvest_bus(
    bus_root: Union[str, Path],
    *,
    watermark_state: Optional[DistillWatermarkState] = None,
    reprocess: bool = False,
    max_sessions: int = 500,
    mode: str = "factory",
) -> FrictionDigest:
    """Run zero-token harvest across a federated holding bus, bypassing local 100-dir cap and target_path filtering."""
    raise NotImplementedError("harvest_bus is not implemented yet")
