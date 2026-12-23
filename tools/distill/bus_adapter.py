"""
Federated holding-bus adapter and 2D signal weighting for `edge-distill harvest --bus`.
@intent Unpack multi-node `.jsonl.gz`/`.jsonl` telemetry into `<node_id>/<sid>` sessions and score 2D project x node weight
@concepts federated-bus, delta-sync, zero-token-harvest, 2d-signal-weight
@invariants [INV-DISTILL-ZERO-TOKEN-EXIT], [INV-BRIGADE-ATOMIC-STATE]
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import gzip
import json
from pathlib import Path
import tempfile
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from tools.distill.models import DistillWatermarkState, FrictionDigest
from tools.node.bus import LocalBusTransport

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
        return {
            "scope_class": self.scope_class,
            "priority": self.priority,
            "ready_for_promotion": self.ready_for_promotion,
            "distinct_projects": list(self.distinct_projects),
            "affected_nodes": list(self.affected_nodes),
        }


def _collect_node_jsonl_files(node_dir: Path) -> List[Path]:
    """Collect `.jsonl` and `.jsonl.gz` files from `deltas/` and `telemetry/**/`."""
    found: List[Path] = []
    deltas_dir = node_dir / "deltas"
    if deltas_dir.is_dir():
        found.extend(sorted(p for p in deltas_dir.iterdir() if p.is_file() and _is_jsonl_file(p)))
    telemetry_dir = node_dir / "telemetry"
    if telemetry_dir.is_dir():
        found.extend(sorted(p for p in telemetry_dir.rglob("*") if p.is_file() and _is_jsonl_file(p)))
    return found


def _is_jsonl_file(path: Path) -> bool:
    """Return True for `.jsonl` or `.jsonl.gz` files."""
    return path.name.endswith(".jsonl") or path.name.endswith(".jsonl.gz")


def discover_bus_session_files(bus_root: Union[str, Path]) -> Dict[str, List[Path]]:
    """Discover per-node delta (`nodes/<id>/deltas/*.jsonl(.gz)`) and telemetry (`nodes/<id>/telemetry/**/*.jsonl(.gz)`) files."""
    transport = LocalBusTransport(bus_root)
    transport.ensure_online()
    nodes_root = transport.bus_root / "nodes"
    if not nodes_root.is_dir():
        return {}

    discovered: Dict[str, List[Path]] = {}
    for node_dir in sorted(nodes_root.iterdir()):
        if not node_dir.is_dir():
            continue
        files = _collect_node_jsonl_files(node_dir)
        if files:
            discovered[node_dir.name] = files
    return discovered


def _iter_jsonl_records(path: Path) -> List[Dict[str, Any]]:
    """Read UTF-8 JSON object records from a `.jsonl` or `.jsonl.gz` file."""
    opener = gzip.open if path.name.endswith(".gz") else open
    records: List[Dict[str, Any]] = []
    with opener(path, "rt", encoding="utf-8", errors="replace") as fh:
        for raw_line in fh:
            stripped = raw_line.strip()
            if not stripped:
                continue
            parsed = json.loads(stripped)
            if isinstance(parsed, dict):
                records.append(parsed)
    return records


def _unpack_node_files(
    node_name: str,
    files: Sequence[Path],
    grouped: Dict[str, List[Dict[str, Any]]],
    session_nodes: Dict[str, str],
    session_projects: Dict[str, str],
) -> int:
    """Unpack all records for one node into `<node_name>/<sid>` buckets."""
    count = 0
    for fpath in files:
        fallback_sid = fpath.name.split(".")[0]
        for rec in _iter_jsonl_records(fpath):
            sid = str(rec.get("session_id") or fallback_sid)
            ns_key = f"{node_name}/{sid}"
            grouped.setdefault(ns_key, []).append(rec)
            session_nodes.setdefault(ns_key, str(rec.get("node_id") or node_name))
            if rec.get("project_slug") and ns_key not in session_projects:
                session_projects[ns_key] = str(rec["project_slug"])
            count += 1
    return count


def materialize_bus_roots(
    bus_root: Union[str, Path],
    staging_dir: Optional[Path] = None,
) -> MaterializedBusRoots:
    """Unpack bus deltas/telemetry into namespaced `<node_id>/<sid>` transcripts without collisions."""
    discovered = discover_bus_session_files(bus_root)
    root = Path(staging_dir) if staging_dir is not None else Path(tempfile.mkdtemp(prefix="edge_bus_"))
    root.mkdir(parents=True, exist_ok=True)

    grouped: Dict[str, List[Dict[str, Any]]] = {}
    session_nodes: Dict[str, str] = {}
    session_projects: Dict[str, str] = {}
    total_records = 0

    for node_name, files in discovered.items():
        total_records += _unpack_node_files(node_name, files, grouped, session_nodes, session_projects)

    transcripts: Dict[str, Path] = {}
    for ns_key, recs in grouped.items():
        node_name, sid = ns_key.split("/", 1)
        out_path = root / node_name / f"{sid}.jsonl"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n", encoding="utf-8")
        transcripts[ns_key] = out_path

    return MaterializedBusRoots(
        staging_root=root,
        session_transcripts=transcripts,
        session_nodes=session_nodes,
        session_projects=session_projects,
        nodes_discovered=sorted(discovered.keys()),
        records_unpacked=total_records,
    )


def score_2d_signal_weight(
    source_projects: Sequence[str],
    affected_nodes: Sequence[str],
    scope_class: str = "PLUGIN_CANDIDATE",
) -> SignalWeightDecision:
    """Score 2D signal weight: >=2 projects graduate as PLUGIN_CANDIDATE; same project on >=2 nodes raises high priority without core leak."""
    projects = list(dict.fromkeys(p.strip() for p in source_projects if p and p.strip()))
    nodes = list(dict.fromkeys(n.strip() for n in affected_nodes if n and n.strip()))

    if len(projects) >= 2:
        return SignalWeightDecision(
            scope_class="PLUGIN_CANDIDATE",
            priority=PRIORITY_HIGH,
            ready_for_promotion=True,
            distinct_projects=projects,
            affected_nodes=nodes,
        )

    local_scope = scope_class if scope_class in ("REPO_LOCAL", "PACK_LOCAL") else "REPO_LOCAL"
    priority = PRIORITY_HIGH if len(nodes) >= 2 else PRIORITY_NORMAL
    return SignalWeightDecision(
        scope_class=local_scope,
        priority=priority,
        ready_for_promotion=False,
        distinct_projects=projects,
        affected_nodes=nodes,
    )


def _empty_bus_digest(bus_path: Path) -> FrictionDigest:
    """Return a zero-token empty FrictionDigest for an empty or fully-watermarked bus."""
    now_iso = datetime.now(timezone.utc).isoformat()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    return FrictionDigest(
        digest_id=f"DIGEST-{bus_path.name}-{stamp}",
        project_path=str(bus_path),
        project_name=bus_path.name,
        generated_at=now_iso,
        sessions_analyzed=[],
        total_tokens_estimate=0,
    )


def harvest_bus(
    bus_root: Union[str, Path],
    *,
    watermark_state: Optional[DistillWatermarkState] = None,
    reprocess: bool = False,
    max_sessions: int = 500,
    mode: str = "factory",
) -> FrictionDigest:
    """Run zero-token harvest across a federated holding bus, bypassing local 100-dir cap and target_path filtering."""
    from tools.distill.harvester_escapes import _estimate_sessions_tokens
    from tools.distill.harvester_runner import (
        collect_navigation_signals,
        collect_signals,
        compute_sessions_cache_telemetry,
        filter_sessions,
        load_transcripts_graph,
    )

    transport = LocalBusTransport(bus_root)
    bus_path = transport.ensure_online()
    wm = watermark_state or DistillWatermarkState()

    with tempfile.TemporaryDirectory(prefix="edge_bus_stage_") as tmp_dir:
        materialized = materialize_bus_roots(bus_path, staging_dir=Path(tmp_dir))
        if not materialized.session_transcripts:
            return _empty_bus_digest(bus_path)

        sessions_steps, _, _ = load_transcripts_graph(materialized.session_transcripts, None, lambda *_: None)
        matched = set(sessions_steps.keys())
        analyzed = filter_sessions(wm, matched, None, reprocess, max_sessions, matched, mode=mode, target_path=None)
        if not analyzed:
            return _empty_bus_digest(bus_path)

        frictions, escapes, escalations = collect_signals(analyzed, sessions_steps, {})
        nav_frictions = collect_navigation_signals(analyzed, sessions_steps, {})
        now_iso = datetime.now(timezone.utc).isoformat()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        return FrictionDigest(
            digest_id=f"DIGEST-{bus_path.name}-{stamp}",
            project_path=str(bus_path),
            project_name=bus_path.name,
            generated_at=now_iso,
            sessions_analyzed=analyzed,
            station_escapes=escapes,
            tool_frictions=frictions,
            repeated_escalations=escalations,
            total_tokens_estimate=_estimate_sessions_tokens(analyzed, sessions_steps),
            navigation_frictions=nav_frictions,
            cache_telemetry=compute_sessions_cache_telemetry(analyzed, sessions_steps),
        )
