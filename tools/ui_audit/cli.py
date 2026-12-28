"""
UI Audit CLI Driver
Provides deterministic static analysis for Next.js/React TSX components,
orphan component detection, dead imports, and structural Tailwind JSX clustering.
"""

import argparse
import math
import os
import sys
from pathlib import Path
from typing import List

root_dir = Path(__file__).resolve().parent.parent.parent
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

from tools.common import setup_utf8_console, normalize_target_path
setup_utf8_console()

try:
    from .models import UIAuditSummary, JSXPattern
    from .graph_builder import GraphBuilder
    from .jsx_fingerprint import JSXFingerprinter
    from .cluster_engine import ClusterEngine
    from .reporter import UIMarkdownReporter, UIToonReporter, UIConsoleReporter, UIJsonReporter
except ImportError:
    from tools.ui_audit.models import UIAuditSummary, JSXPattern
    from tools.ui_audit.graph_builder import GraphBuilder
    from tools.ui_audit.jsx_fingerprint import JSXFingerprinter
    from tools.ui_audit.cluster_engine import ClusterEngine
    from tools.ui_audit.reporter import UIMarkdownReporter, UIToonReporter, UIConsoleReporter, UIJsonReporter


def calculate_ui_health(
    total_files: int,
    orphan_count: int,
    dead_import_count: int,
    cluster_count: int,
    duplicate_instances: int
) -> float:
    """
    Calculate a smooth, repo-size-normalized UI health score between 0 and 100.
    Uses exponential decay so polluted small repos drop below 15 and large repos
    retain monotonic sensitivity to single-cluster, orphan, and dead-import fixes.
    """
    if total_files == 0:
        return 100.0

    penalty = (
        orphan_count * 1.5
        + dead_import_count * 0.5
        + cluster_count * 2.0
        + duplicate_instances * 0.1
    )
    if penalty <= 0.0:
        return 100.0
    scale = max(25.0, total_files * 1.2)
    return round(max(0.0, min(100.0, 100.0 * math.exp(-penalty / scale))), 2)


def run_ui_audit(target_path: Path, min_instances: int = 2) -> UIAuditSummary:
    """Run full UI audit across the target path."""
    # 1. Build component DAG
    graph_builder = GraphBuilder(target_path)
    nodes = graph_builder.build_graph()

    total_sloc = sum(node.sloc for node in nodes.values())
    app_routes = sum(1 for node in nodes.values() if node.is_app_route)
    components_count = sum(1 for node in nodes.values() if node.is_component)

    orphans = graph_builder.find_orphans()
    dead_imports = graph_builder.find_all_dead_imports()

    # 2. Fingerprint JSX across all scanned files
    fingerprinter = JSXFingerprinter()
    all_patterns: List[JSXPattern] = []

    for rel_path, node in nodes.items():
        patterns = fingerprinter.scan_file(node.file_path, node.rel_path)
        all_patterns.extend(patterns)

    # 3. Cluster duplicate patterns
    cluster_engine = ClusterEngine()
    clusters = cluster_engine.cluster_patterns(all_patterns, min_instances=min_instances)

    duplicate_instances = sum(c.count for c in clusters)

    health_score = calculate_ui_health(
        total_files=len(nodes),
        orphan_count=len(orphans),
        dead_import_count=len(dead_imports),
        cluster_count=len(clusters),
        duplicate_instances=duplicate_instances
    )

    return UIAuditSummary(
        target_path=str(target_path),
        total_tsx_files=len(nodes),
        total_sloc=total_sloc,
        app_routes_count=app_routes,
        components_count=components_count,
        orphan_components=orphans,
        dead_imports=dead_imports,
        clusters=clusters,
        health_score=health_score
    )


def main():
    parser = argparse.ArgumentParser(description="Deterministic UI Component & JSX Duplication Audit Tool")
    parser.add_argument("target", nargs="?", default=".", help="Path to project directory or src directory (default: .)")
    parser.add_argument(
        "--format",
        choices=["human", "table", "markdown", "toon", "json"],
        default="table",
        help="Output format: 'table'/'human' (console), 'markdown', 'toon', or 'json'"
    )
    parser.add_argument(
        "--min-instances",
        type=int,
        default=2,
        help="Minimum pattern instances required to form a duplicate cluster (default: 2)"
    )
    parser.add_argument(
        "-o", "--output", "--out",
        dest="output",
        type=str,
        default=None,
        help="Optional file path to write report output"
    )

    args = parser.parse_args()
    resolved_target = normalize_target_path(args.target)

    if not resolved_target.exists():
        print(f"Error: Target path does not exist: {args.target}", file=sys.stderr)
        sys.exit(1)

    summary = run_ui_audit(resolved_target, min_instances=args.min_instances)

    if args.format == "markdown":
        output = UIMarkdownReporter.render(summary)
    elif args.format == "toon":
        output = UIToonReporter.render(summary)
    elif args.format == "json":
        output = UIJsonReporter.render(summary)
    else:
        output = UIConsoleReporter.render(summary)

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(output, encoding="utf-8")
        print(f"UI Audit report successfully written to: {out_path}")
    else:
        print(output)


if __name__ == "__main__":
    main()
