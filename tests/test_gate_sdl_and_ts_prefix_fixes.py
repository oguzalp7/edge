"""
RED Behavior-Focused Tests for Issue #70 (`fix-sdl-timeout-and-ts-prefix`).

Covers:
1. Bug A (`tools/gate_sdl.py`):
   - Scoped companion unit test resolution (Vitest) excluding E2E tests and setting timeout >= 45s
   - Fallback to full `npm run test:unit` with timeout >= 90s when no companion unit test exists
   - Preserving explicit `test_cmd` caller override with timeout >= 45s
   - Honest `TIMED_OUT` vs `SURVIVED` outcome labeling in GateResult details
2. Bug B (`tools/audit/ts_discipline.py` & `tools/audit/cli_tracks.py`):
   - `./src` parity with repo root `.` when `package.json` exists
   - Deeper subdirectory (`./src/core/modules/staff`) prefix normalization
   - Bare `tmp_path / "src"` (no `package.json` / `.git`) parent resolution
   - `run_types_track` CLI parity between `./src` and `.`
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

root_dir = Path(__file__).resolve().parent.parent
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

import pytest

import tools.gate_sdl as gate_sdl
import tools.mutator.runner as mutator_runner
from tools.audit.cli_tracks import run_types_track
from tools.audit.ts_discipline import TsDisciplineAuditor
from tools.mutator.overlay import clear_importer_cache
from tools.mutator.runner_report import MutantOutcome, MutationSummary
from tools.mutator.sites_models import MutationSite


@pytest.fixture(autouse=True)
def _reset_importer_cache() -> Any:
    clear_importer_cache()
    yield
    clear_importer_cache()


def _write_files(root: Path, files: Dict[str, str]) -> None:
    for rel_path, content in files.items():
        full = root / rel_path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(content, encoding="utf-8")


def _patch_run_mutations(monkeypatch: pytest.MonkeyPatch, fake_fn: Callable[..., MutationSummary]) -> None:
    """Patch run_mutations regardless of module-level vs lazy import in tools.gate_sdl."""
    monkeypatch.setattr(mutator_runner, "run_mutations", fake_fn)
    if hasattr(gate_sdl, "run_mutations"):
        monkeypatch.setattr(gate_sdl, "run_mutations", fake_fn)


def _make_site(file_path: str = "src/core/modules/staff/selectors.ts", line: int = 2) -> MutationSite:
    return MutationSite(
        file_path=file_path,
        function_name="selectActiveStaff",
        line=line,
        start_byte=10,
        end_byte=42,
        original="return list.filter(Boolean);",
        mutant="/* deleted */",
        category="SDL",
        op_category="sdl",
    )


def _passing_summary(file_path: str) -> MutationSummary:
    return MutationSummary(
        total=1,
        killed=1,
        survived=0,
        timed_out=0,
        score_pct=100.0,
        outcomes=[MutantOutcome(site=_make_site(file_path), status="KILLED", duration_sec=0.4)],
        file_path=file_path,
        mode="sdl",
        passed=True,
    )


# =============================================================================
# Bug A — tools/gate_sdl.py: Scoped Companion Test Resolution, Timeout & Labeling
# =============================================================================


class TestGateSdlScopedResolutionTimeoutAndLabeling:
    def test_scoped_vitest_resolution_excludes_e2e_and_raises_timeout(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_files(
            tmp_path,
            {
                "package.json": json.dumps({"name": "demo", "scripts": {"test:unit": "vitest run"}}),
                "src/core/modules/staff/selectors.ts": (
                    "export function selectActiveStaff(list: string[]): string[] {\n"
                    "    return list.filter(Boolean);\n"
                    "}\n"
                ),
                "tests/unit/staff/selectors.test.ts": (
                    'import { selectActiveStaff } from "@/core/modules/staff/selectors";\n'
                    'test("active", () => { expect(selectActiveStaff(["a"])).toEqual(["a"]); });\n'
                ),
                "tests/e2e/staff.spec.ts": (
                    'import { selectActiveStaff } from "@/core/modules/staff/selectors";\n'
                    'test("e2e staff", () => { expect(selectActiveStaff(["a"])).toHaveLength(1); });\n'
                ),
            },
        )

        captured: List[Tuple[List[str], Optional[float]]] = []

        def fake_run_mutations(
            repo_root: Any,
            target_file: Any,
            test_cmd: List[str],
            timeout_sec: Optional[float] = None,
            **kwargs: Any,
        ) -> MutationSummary:
            captured.append((list(test_cmd), timeout_sec))
            return _passing_summary("src/core/modules/staff/selectors.ts")

        _patch_run_mutations(monkeypatch, fake_run_mutations)

        res = gate_sdl.check_differential_mutation_gate(
            tmp_path, ["src/core/modules/staff/selectors.ts"]
        )

        assert res.passed is True
        assert len(captured) == 1
        cmd, timeout_sec = captured[0]
        norm_cmd = [part.replace("\\", "/") for part in cmd]

        assert cmd != ["npm", "run", "test:unit"], f"Expected scoped Vitest command, got full suite: {cmd}"
        assert any("vitest" in part for part in norm_cmd), f"Expected vitest runner in command, got: {cmd}"
        assert "tests/unit/staff/selectors.test.ts" in norm_cmd, (
            f"Expected scoped unit test path in command, got: {cmd}"
        )
        assert not any(
            "staff.spec.ts" in part or "tests/e2e" in part for part in norm_cmd
        ), f"E2E test must be excluded from SDL command, got: {cmd}"
        assert timeout_sec is not None and timeout_sec >= 45.0, (
            f"Expected explicit timeout_sec >= 45.0 for scoped SDL run, got: {timeout_sec}"
        )

    def test_fallback_to_full_unit_suite_uses_extended_timeout_when_no_companion_test(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_files(
            tmp_path,
            {
                "package.json": json.dumps({"name": "demo", "scripts": {"test:unit": "vitest run"}}),
                "src/core/untested.ts": (
                    "export function computeFallback(n: number): number {\n"
                    "    if (n <= 0) return 0;\n"
                    "    return n * 2;\n"
                    "}\n"
                ),
            },
        )

        captured: List[Tuple[List[str], Optional[float]]] = []

        def fake_run_mutations(
            repo_root: Any,
            target_file: Any,
            test_cmd: List[str],
            timeout_sec: Optional[float] = None,
            **kwargs: Any,
        ) -> MutationSummary:
            captured.append((list(test_cmd), timeout_sec))
            return _passing_summary("src/core/untested.ts")

        _patch_run_mutations(monkeypatch, fake_run_mutations)

        res = gate_sdl.check_differential_mutation_gate(tmp_path, ["src/core/untested.ts"])

        assert res.passed is True
        assert len(captured) == 1
        cmd, timeout_sec = captured[0]
        assert cmd == ["npm", "run", "test:unit"], f"Expected fallback to npm run test:unit, got: {cmd}"
        assert timeout_sec is not None and timeout_sec >= 90.0, (
            f"Expected extended timeout_sec >= 90.0 for full-suite fallback, got: {timeout_sec}"
        )

    def test_explicit_test_cmd_override_preserved_with_safe_timeout(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_files(
            tmp_path,
            {
                "package.json": json.dumps({"name": "demo", "scripts": {"test:unit": "vitest run"}}),
                "src/core/modules/staff/selectors.ts": (
                    "export function selectActiveStaff(list: string[]): string[] {\n"
                    "    return list.filter(Boolean);\n"
                    "}\n"
                ),
                "tests/unit/staff/selectors.test.ts": (
                    'import { selectActiveStaff } from "@/core/modules/staff/selectors";\n'
                    'test("active", () => { expect(selectActiveStaff(["a"])).toEqual(["a"]); });\n'
                ),
            },
        )

        captured: List[Tuple[List[str], Optional[float]]] = []

        def fake_run_mutations(
            repo_root: Any,
            target_file: Any,
            test_cmd: List[str],
            timeout_sec: Optional[float] = None,
            **kwargs: Any,
        ) -> MutationSummary:
            captured.append((list(test_cmd), timeout_sec))
            return _passing_summary("src/core/modules/staff/selectors.ts")

        _patch_run_mutations(monkeypatch, fake_run_mutations)

        custom_cmd = ["npx", "vitest", "run", "custom.test.ts"]
        res = gate_sdl.check_differential_mutation_gate(
            tmp_path,
            ["src/core/modules/staff/selectors.ts"],
            test_cmd=custom_cmd,
        )

        assert res.passed is True
        assert len(captured) == 1
        cmd, timeout_sec = captured[0]
        assert cmd == custom_cmd, f"Explicit test_cmd override must be preserved verbatim, got: {cmd}"
        assert timeout_sec is not None and timeout_sec >= 45.0, (
            f"Expected explicit timeout_sec >= 45.0 with custom test_cmd, got: {timeout_sec}"
        )

    def test_timed_out_outcome_labeled_honestly_and_not_mislabeled_as_survived(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_files(
            tmp_path,
            {
                "package.json": json.dumps({"name": "demo", "scripts": {"test:unit": "vitest run"}}),
                "src/core/modules/staff/selectors.ts": (
                    "export function selectActiveStaff(list: string[]): string[] {\n"
                    "    return list.filter(Boolean);\n"
                    "}\n"
                ),
            },
        )

        def fake_run_mutations(
            repo_root: Any,
            target_file: Any,
            test_cmd: List[str],
            timeout_sec: Optional[float] = None,
            **kwargs: Any,
        ) -> MutationSummary:
            return MutationSummary(
                total=1,
                killed=0,
                survived=0,
                timed_out=1,
                score_pct=0.0,
                outcomes=[
                    MutantOutcome(
                        site=_make_site("src/core/modules/staff/selectors.ts", line=2),
                        status="TIMED_OUT",
                        duration_sec=45.0,
                    )
                ],
                file_path="src/core/modules/staff/selectors.ts",
                mode="sdl",
                passed=False,
            )

        _patch_run_mutations(monkeypatch, fake_run_mutations)

        res = gate_sdl.check_differential_mutation_gate(
            tmp_path, ["src/core/modules/staff/selectors.ts"]
        )

        assert res.passed is False
        assert any("TIMED_OUT" in line for line in res.details), (
            f"Expected TIMED_OUT label in gate details, got: {res.details}"
        )
        assert not any("SURVIVED" in line for line in res.details), (
            f"TIMED_OUT outcome must NOT be mislabeled as SURVIVED, got: {res.details}"
        )

    def test_survived_outcome_still_labeled_survived_and_fails_gate(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_files(
            tmp_path,
            {
                "package.json": json.dumps({"name": "demo", "scripts": {"test:unit": "vitest run"}}),
                "src/core/modules/staff/selectors.ts": (
                    "export function selectActiveStaff(list: string[]): string[] {\n"
                    "    return list.filter(Boolean);\n"
                    "}\n"
                ),
            },
        )

        def fake_run_mutations(
            repo_root: Any,
            target_file: Any,
            test_cmd: List[str],
            timeout_sec: Optional[float] = None,
            **kwargs: Any,
        ) -> MutationSummary:
            return MutationSummary(
                total=1,
                killed=0,
                survived=1,
                timed_out=0,
                score_pct=0.0,
                outcomes=[
                    MutantOutcome(
                        site=_make_site("src/core/modules/staff/selectors.ts", line=2),
                        status="SURVIVED",
                        duration_sec=1.2,
                    )
                ],
                file_path="src/core/modules/staff/selectors.ts",
                mode="sdl",
                passed=False,
            )

        _patch_run_mutations(monkeypatch, fake_run_mutations)

        res = gate_sdl.check_differential_mutation_gate(
            tmp_path, ["src/core/modules/staff/selectors.ts"]
        )

        assert res.passed is False
        assert any("SURVIVED" in line for line in res.details), (
            f"Genuine SURVIVED outcome must be labeled SURVIVED, got: {res.details}"
        )
        assert not any("TIMED_OUT" in line for line in res.details), (
            f"Genuine SURVIVED outcome must not be labeled TIMED_OUT, got: {res.details}"
        )


# =============================================================================
# Bug B — tools/audit/ts_discipline.py: Subdirectory Prefix Normalization
# =============================================================================


def _seed_ts_repo(root: Path, include_package_json: bool = True) -> None:
    files: Dict[str, str] = {
        "src/core/modules/staff/selectors.ts": "export const x: Record<string, unknown> = {};\n",
        "src/lib/settlement/service.ts": "export const y: Record<string, unknown> = {};\n",
        "src/actions/booking.ts": "export const z: Record<string, unknown> = {};\n",
    }
    if include_package_json:
        files["package.json"] = json.dumps({"name": "ts-prefix-fixture"})
    _write_files(root, files)


class TestTsDisciplineSubdirPrefixNormalization:
    def test_src_subdir_scan_matches_repo_root_with_package_json(self, tmp_path: Path) -> None:
        _seed_ts_repo(tmp_path, include_package_json=True)

        root_summary = TsDisciplineAuditor(tmp_path).scan(tmp_path)
        src_summary = TsDisciplineAuditor(tmp_path / "src").scan(tmp_path / "src")

        root_count = root_summary.rule_counts.get("RULE-TS-RECORD-UNKNOWN", 0)
        src_count = src_summary.rule_counts.get("RULE-TS-RECORD-UNKNOWN", 0)

        assert root_count >= 2
        assert src_count == root_count, (
            f"./src scan must match repo-root RULE-TS-RECORD-UNKNOWN count ({root_count}), got {src_count}"
        )
        assert sorted(r.path for r in src_summary.file_reports) == sorted(
            r.path for r in root_summary.file_reports
        )
        assert all(r.path.startswith("src/") for r in src_summary.file_reports), (
            f"Expected normalized src/... paths, got: {[r.path for r in src_summary.file_reports]}"
        )
        assert src_summary.overall_score == root_summary.overall_score

        by_path_root = {r.path: r for r in root_summary.file_reports}
        by_path_src = {r.path: r for r in src_summary.file_reports}
        for flagged in ("src/core/modules/staff/selectors.ts", "src/lib/settlement/service.ts"):
            assert any(f.rule_id == "RULE-TS-RECORD-UNKNOWN" for f in by_path_root[flagged].findings)
            assert any(f.rule_id == "RULE-TS-RECORD-UNKNOWN" for f in by_path_src[flagged].findings)

        assert [
            f for f in by_path_root["src/actions/booking.ts"].findings if f.rule_id == "RULE-TS-RECORD-UNKNOWN"
        ] == []
        assert [
            f for f in by_path_src["src/actions/booking.ts"].findings if f.rule_id == "RULE-TS-RECORD-UNKNOWN"
        ] == []

    def test_deeper_subdir_scan_resolves_src_prefix_and_flags_record_unknown(self, tmp_path: Path) -> None:
        _seed_ts_repo(tmp_path, include_package_json=True)

        deep_dir = tmp_path / "src" / "core" / "modules" / "staff"
        deep_summary = TsDisciplineAuditor(deep_dir).scan(deep_dir)

        assert deep_summary.files_analyzed == 1
        assert deep_summary.file_reports[0].path == "src/core/modules/staff/selectors.ts"
        assert deep_summary.rule_counts.get("RULE-TS-RECORD-UNKNOWN", 0) >= 1
        assert any(
            f.rule_id == "RULE-TS-RECORD-UNKNOWN" for f in deep_summary.file_reports[0].findings
        )

    def test_bare_src_subdir_without_package_json_or_git_flags_record_unknown(self, tmp_path: Path) -> None:
        _seed_ts_repo(tmp_path, include_package_json=False)

        bare_summary = TsDisciplineAuditor(tmp_path / "src").scan(tmp_path / "src")

        assert bare_summary.rule_counts.get("RULE-TS-RECORD-UNKNOWN", 0) >= 2
        assert sorted(r.path for r in bare_summary.file_reports) == [
            "src/actions/booking.ts",
            "src/core/modules/staff/selectors.ts",
            "src/lib/settlement/service.ts",
        ]
        by_path = {r.path: r for r in bare_summary.file_reports}
        assert any(
            f.rule_id == "RULE-TS-RECORD-UNKNOWN"
            for f in by_path["src/core/modules/staff/selectors.ts"].findings
        )
        assert any(
            f.rule_id == "RULE-TS-RECORD-UNKNOWN"
            for f in by_path["src/lib/settlement/service.ts"].findings
        )
        assert [
            f for f in by_path["src/actions/booking.ts"].findings if f.rule_id == "RULE-TS-RECORD-UNKNOWN"
        ] == []

    def test_run_types_track_cli_parity_between_src_subdir_and_repo_root(self, tmp_path: Path) -> None:
        _seed_ts_repo(tmp_path, include_package_json=True)

        root_payload = json.loads(run_types_track(tmp_path, output_format="json"))["ts_discipline_summary"]
        src_payload = json.loads(run_types_track(tmp_path / "src", output_format="json"))[
            "ts_discipline_summary"
        ]

        root_count = root_payload["rule_counts"].get("RULE-TS-RECORD-UNKNOWN", 0)
        src_count = src_payload["rule_counts"].get("RULE-TS-RECORD-UNKNOWN", 0)

        assert root_count >= 2
        assert src_count == root_count, (
            f"run_types_track(./src) must emit identical RULE-TS-RECORD-UNKNOWN count ({root_count}), got {src_count}"
        )
        assert src_payload["overall_score"] == root_payload["overall_score"]
        assert sorted(r["path"] for r in src_payload["results"]) == sorted(
            r["path"] for r in root_payload["results"]
        )
