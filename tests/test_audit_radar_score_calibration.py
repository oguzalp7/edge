"""Behavior-focused RED sensitivity tests for Slice 4 (Issue #68, Epic #64):
`audit-radar-score-calibration` — smooth non-saturating health curves and
single-unit sensitivity proofs across:
1. Core Audit Health (`tools/audit/models.py`, `tools/audit/scorer.py`)
2. UI Audit Health (`tools/ui_audit/cli.py`)
3. Radar Debt Ledger & Status (`tools/radar/{models,ledger,cli_ops}.py`)
"""

import json
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import List

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.audit.models import AuditSummary, FileMetrics, RiskCategory
from tools.audit.scorer import HealthScorer
from tools.radar.cli_ops import cmd_status
from tools.radar.ledger import LedgerEngine
from tools.radar.models import FindingSeverity, FindingStatus, LedgerItem, Track
from tools.ui_audit.cli import calculate_ui_health


def _make_file_metric(
    name: str,
    sloc: int,
    risk_score: float,
    risk_category: RiskCategory,
) -> FileMetrics:
    return FileMetrics(
        path=Path(name),
        rel_path=name,
        extension=".ts",
        total_lines=sloc,
        sloc=sloc,
        comment_lines=0,
        blank_lines=0,
        complexity_score=10,
        max_indent_level=2,
        public_exports=2,
        has_test_seam=True,
        risk_score=risk_score,
        risk_category=risk_category,
    )


def _make_ledger_item(
    file_path: str,
    rule_id: str = "RULE-TS-ANY",
    severity: str = FindingSeverity.CRITICAL.value,
    symbol: str = "fn",
) -> LedgerItem:
    return LedgerItem(
        fingerprint=LedgerItem.generate_fingerprint(rule_id, file_path, symbol),
        track=Track.CORE.value,
        rule_id=rule_id,
        title=f"{rule_id} in {file_path}",
        file_path=file_path,
        line_number=10,
        symbol=symbol,
        severity=severity,
        status=FindingStatus.OPEN.value,
        details={},
        suggested_fix="Fix violation",
        first_seen_at="",
        last_seen_at="",
    )


# ============================================================================
# AC-1: Core Health Sensitivity (`tools/audit/models.py`, `tools/audit/scorer.py`)
# ============================================================================


def test_audit_summary_exposes_calibrated_fields_with_zero_defaults() -> None:
    empty = AuditSummary(target_path=Path("."))
    assert hasattr(empty, "sloc_weighted_risk"), "AuditSummary missing sloc_weighted_risk"
    assert hasattr(empty, "critical_sloc"), "AuditSummary missing critical_sloc"
    assert hasattr(empty, "critical_sloc_ratio"), "AuditSummary missing critical_sloc_ratio"

    assert empty.sloc_weighted_risk == 0.0
    assert empty.critical_sloc == 0
    assert empty.critical_sloc_ratio == 0.0


def test_core_health_large_monorepo_non_saturation_and_single_file_sensitivity() -> None:
    crit_files: List[FileMetrics] = [
        _make_file_metric(f"src/crit_{i}.ts", sloc=300, risk_score=70.0, risk_category=RiskCategory.CRITICAL)
        for i in range(168)
    ]
    clean_files: List[FileMetrics] = [
        _make_file_metric(f"src/clean_{i}.ts", sloc=100, risk_score=10.0, risk_category=RiskCategory.CLEAN)
        for i in range(50)
    ]

    before = HealthScorer.calculate_summary(
        AuditSummary(target_path=Path("."), file_results=crit_files + clean_files)
    )

    assert 0.0 < before.overall_health_score < 50.0, (
        f"Large monorepo core score must not saturate at 0.0 or inflate >= 50.0 "
        f"(got {before.overall_health_score})"
    )
    assert before.critical_sloc == 168 * 300
    assert before.critical_sloc_ratio == pytest.approx((168 * 300) / (168 * 300 + 50 * 100), rel=1e-2)
    assert before.sloc_weighted_risk == pytest.approx(
        (168 * 300 * 70.0 + 50 * 100 * 10.0) / (168 * 300 + 50 * 100),
        abs=0.5,
    )

    # Improve exactly 1 critical file (risk 70 -> 10, CRITICAL -> CLEAN)
    improved_files = [
        _make_file_metric("src/crit_0.ts", sloc=300, risk_score=10.0, risk_category=RiskCategory.CLEAN),
        *crit_files[1:],
        *clean_files,
    ]
    after = HealthScorer.calculate_summary(
        AuditSummary(target_path=Path("."), file_results=improved_files)
    )

    assert after.overall_health_score > before.overall_health_score, (
        f"Improving 1 critical file must strictly raise core health score "
        f"(before={before.overall_health_score}, after={after.overall_health_score})"
    )
    assert after.critical_sloc == 167 * 300
    assert after.critical_sloc_ratio < before.critical_sloc_ratio


def test_core_health_god_file_anti_dilution_and_clean_boundary() -> None:
    god = _make_file_metric("src/god.ts", sloc=600, risk_score=70.0, risk_category=RiskCategory.CRITICAL)
    barrels = [
        _make_file_metric(f"src/b_{i}.ts", sloc=5, risk_score=0.0, risk_category=RiskCategory.CLEAN)
        for i in range(20)
    ]
    god_summary = HealthScorer.calculate_summary(
        AuditSummary(target_path=Path("."), file_results=[god] + barrels)
    )
    assert god_summary.overall_health_score < 50.0
    assert god_summary.critical_sloc == 600
    assert god_summary.critical_sloc_ratio == pytest.approx(600 / 700, rel=1e-2)

    clean_summary = HealthScorer.calculate_summary(
        AuditSummary(target_path=Path("."), file_results=barrels)
    )
    assert clean_summary.overall_health_score == 100.0
    assert clean_summary.critical_sloc == 0
    assert clean_summary.critical_sloc_ratio == 0.0
    assert clean_summary.sloc_weighted_risk == 0.0


# ============================================================================
# AC-2: UI Health Sensitivity (`tools/ui_audit/cli.py`)
# ============================================================================


def test_ui_health_removes_artificial_15_floor_and_preserves_clean_boundary() -> None:
    polluted = calculate_ui_health(
        total_files=5,
        orphan_count=5,
        dead_import_count=50,
        cluster_count=20,
        duplicate_instances=200,
    )
    assert 0.0 <= polluted < 15.0, (
        f"Severely polluted small UI repo must score strictly < 15.0 (got {polluted})"
    )

    clean = calculate_ui_health(
        total_files=50,
        orphan_count=0,
        dead_import_count=0,
        cluster_count=0,
        duplicate_instances=0,
    )
    assert clean == 100.0
    assert calculate_ui_health(0, 0, 0, 0, 0) == 100.0


def test_ui_health_large_repo_smooth_gradient_and_unit_sensitivity() -> None:
    base = calculate_ui_health(
        total_files=244,
        orphan_count=4,
        dead_import_count=14,
        cluster_count=107,
        duplicate_instances=600,
    )
    assert 15.0 < base < 85.0, (
        f"MS-Randevu-scale UI score must sit in smooth gradient (15, 85), got {base}"
    )

    # Removing 1 duplicate cluster + 5 instances
    after_cluster = calculate_ui_health(
        total_files=244,
        orphan_count=4,
        dead_import_count=14,
        cluster_count=106,
        duplicate_instances=595,
    )
    assert after_cluster > base, (
        f"Removing 1 duplicate cluster must raise UI health (base={base}, after={after_cluster})"
    )

    # Deleting 1 orphan component
    after_orphan = calculate_ui_health(
        total_files=244,
        orphan_count=3,
        dead_import_count=14,
        cluster_count=107,
        duplicate_instances=600,
    )
    assert after_orphan > base, (
        f"Deleting 1 orphan must raise UI health (base={base}, after={after_orphan})"
    )

    # Removing dead imports
    after_1_dead = calculate_ui_health(
        total_files=244,
        orphan_count=4,
        dead_import_count=13,
        cluster_count=107,
        duplicate_instances=600,
    )
    after_2_dead = calculate_ui_health(
        total_files=244,
        orphan_count=4,
        dead_import_count=12,
        cluster_count=107,
        duplicate_instances=600,
    )
    assert after_1_dead >= base
    assert after_2_dead > base, (
        f"Removing dead imports must strictly raise UI health (base={base}, after_2={after_2_dead})"
    )


# ============================================================================
# AC-3: Radar Debt Ledger Smooth Curve, `debt_points`, `resolved_count` & Pruning
# ============================================================================


def test_radar_ledger_high_debt_non_saturation_and_single_resolution_sensitivity(
    tmp_path: Path,
) -> None:
    engine = LedgerEngine(tmp_path)
    items = []
    for i in range(117):
        rel = f"src/mod_{i}.ts"
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("export const x: any = 1;\n", encoding="utf-8")
        items.append(_make_ledger_item(rel, symbol=f"x_{i}"))

    before = engine.sync_channel("core", items, scanned_files=[it.file_path for it in items])

    assert 0.0 < before.health_score < 10.0, (
        f"High-debt (~702 pts) radar score must drop below legacy 10.0 clamp (got {before.health_score})"
    )
    assert hasattr(before, "debt_points"), "ChannelSummary must expose debt_points"
    assert before.debt_points == pytest.approx(702.0)
    assert before.resolved_count == 0

    # Resolve exactly 1 CRITICAL finding (117 -> 116 open, 1 resolved)
    after = engine.sync_channel(
        "core",
        items[1:],
        scanned_files=[it.file_path for it in items],
    )

    assert after.health_score > before.health_score, (
        f"Resolving 1 CRITICAL finding must strictly raise radar health "
        f"(before={before.health_score}, after={after.health_score})"
    )
    assert after.debt_points == pytest.approx(696.0)
    assert after.debt_points < before.debt_points
    assert after.resolved_count == 1
    assert after.total_open == 116


def test_radar_ledger_clean_boundary_scores_100_with_zero_debt_points(tmp_path: Path) -> None:
    engine = LedgerEngine(tmp_path)
    summary = engine.sync_channel("core", [], scanned_files=[])

    assert summary.health_score == 100.0
    assert hasattr(summary, "debt_points"), "ChannelSummary must expose debt_points"
    assert summary.debt_points == 0.0
    assert summary.total_open == 0


def test_radar_meta_and_cmd_status_surface_debt_points_and_resolved_count_safely(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    engine = LedgerEngine(tmp_path)
    f_open = tmp_path / "src" / "open.ts"
    f_fixed = tmp_path / "src" / "fixed.ts"
    f_open.parent.mkdir(parents=True, exist_ok=True)
    f_open.write_text("export const a: any = 1;\n", encoding="utf-8")
    f_fixed.write_text("export const b: any = 2;\n", encoding="utf-8")

    it_open = _make_ledger_item("src/open.ts", severity=FindingSeverity.CRITICAL.value, symbol="a")
    it_fixed = _make_ledger_item("src/fixed.ts", severity=FindingSeverity.WARNING.value, symbol="b")

    engine.sync_channel("core", [it_open, it_fixed], scanned_files=["src/open.ts", "src/fixed.ts"])
    core_summary = engine.sync_channel("core", [it_open], scanned_files=["src/open.ts", "src/fixed.ts"])
    meta = engine.update_meta_index({"core": core_summary})

    assert meta["total_debt_points"] == pytest.approx(6.0)
    assert meta["channels"]["core"]["debt_points"] == pytest.approx(6.0)
    assert meta["channels"]["core"]["resolved_count"] == 1

    # JSON output includes debt_points, resolved_count, total_debt_points
    cmd_status(SimpleNamespace(target=str(tmp_path), format="json"))
    json_out = json.loads(capsys.readouterr().out)
    assert json_out["total_debt_points"] == pytest.approx(6.0)
    assert json_out["channels"]["core"]["debt_points"] == pytest.approx(6.0)
    assert json_out["channels"]["core"]["resolved_count"] == 1

    # TOON output includes debt_points and resolved_count
    cmd_status(SimpleNamespace(target=str(tmp_path), format="toon"))
    toon_out = capsys.readouterr().out
    assert "debt_points" in toon_out and "resolved_count" in toon_out

    # Human output surfaces debt points and resolved count
    cmd_status(SimpleNamespace(target=str(tmp_path), format="human"))
    human_out = capsys.readouterr().out.lower()
    assert "debt" in human_out and "resolved" in human_out

    # Backward compatibility: legacy meta.json missing new keys renders cleanly in all formats
    legacy_repo = tmp_path / "legacy"
    legacy_ledger = legacy_repo / ".edge" / "ledger"
    legacy_ledger.mkdir(parents=True)
    (legacy_ledger / "meta.json").write_text(
        json.dumps(
            {
                "updated_at": "2026-01-01",
                "overall_health_score": 95,
                "total_open_findings": 1,
                "channels": {
                    "core": {
                        "health_score": 95,
                        "open": 1,
                        "critical": 0,
                        "warning": 1,
                        "macro_patterns_count": 0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    for fmt in ("human", "toon", "json"):
        cmd_status(SimpleNamespace(target=str(legacy_repo), format=fmt))
        assert capsys.readouterr().out.strip()


def test_radar_missing_file_auto_resolves_while_existing_unscanned_file_stays_open(
    tmp_path: Path,
) -> None:
    engine = LedgerEngine(tmp_path)
    legacy_file = tmp_path / "src" / "legacy.ts"
    kept_file = tmp_path / "src" / "kept.ts"
    other_file = tmp_path / "src" / "other.ts"
    legacy_file.parent.mkdir(parents=True, exist_ok=True)
    legacy_file.write_text("export const dead: any = 1;\n", encoding="utf-8")
    kept_file.write_text("export const alive: any = 2;\n", encoding="utf-8")
    other_file.write_text("export const clean = 3;\n", encoding="utf-8")

    it_legacy = _make_ledger_item("src/legacy.ts", severity=FindingSeverity.CRITICAL.value, symbol="dead")
    it_kept = _make_ledger_item("src/kept.ts", severity=FindingSeverity.CRITICAL.value, symbol="alive")

    before = engine.sync_channel(
        "core",
        [it_legacy, it_kept],
        scanned_files=["src/legacy.ts", "src/kept.ts"],
    )
    assert before.total_open == 2
    assert before.debt_points == pytest.approx(12.0)

    # Delete src/legacy.ts from disk, then run a partial churn scan touching only src/other.ts
    legacy_file.unlink()
    after = engine.sync_channel(
        "core",
        [],
        scanned_files=["src/other.ts"],
    )

    by_file = {item.file_path: item for item in after.items}
    assert by_file["src/legacy.ts"].status == FindingStatus.RESOLVED.value
    assert by_file["src/kept.ts"].status == FindingStatus.OPEN.value
    assert after.resolved_count == 1
    assert after.total_open == 1
    assert after.debt_points == pytest.approx(6.0)
    assert after.debt_points < before.debt_points
