"""
RED Contract & Integration Tests for the Diff-Scoped TypeScript Shape &
Micro-Helper Clone Hard Gate (`tools/gate_shapes.py`, `tools/gate_mixin.py`,
and `tools/gate.py:EdgeVerificationGate`).

Epic #74 / Slice 2 (`oguzalp7/edge#76`, `--slice gate-shape-clones`).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any, Dict

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools.gate import EdgeVerificationGate
from tools.gate_static import GateResult


def _load_gate_shapes():
    """Import the target gate module lazily so pytest collects all RED tests cleanly."""
    import tools.gate_shapes as mod

    return mod


def _git(repo: Path, *args: str) -> None:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr}"


def _write_files(repo: Path, files: Dict[str, str]) -> None:
    for rel_path, content in files.items():
        full = repo / rel_path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(content, encoding="utf-8")


def _init_git_repo(repo: Path, files: Dict[str, str], msg: str = "chore: initial baseline") -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "seam@edge.local")
    _git(repo, "config", "user.name", "Seam Architect")
    _write_files(repo, files)
    _git(repo, "add", "-A")
    _git(repo, "commit", "--no-gpg-sign", "-m", msg)


def _commit_files(repo: Path, files: Dict[str, str], msg: str) -> None:
    _write_files(repo, files)
    _git(repo, "add", "-A")
    _git(repo, "commit", "--no-gpg-sign", "-m", msg)


def _stage_map(payload: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {stage["name"]: stage for stage in payload["stages"]}


# ---------------------------------------------------------------------------
# 1. Direct Helper Contract: No TS Files & Untouched Legacy Debt Ignored
# ---------------------------------------------------------------------------


class TestGateShapesBypassAndLegacyIsolation:
    def test_no_ts_files_changed_passes_immediately(self, tmp_path: Path) -> None:
        mod = _load_gate_shapes()
        repo = tmp_path / "no-ts-diff"
        _init_git_repo(
            repo,
            {
                "tsconfig.json": "{}\n",
                "README.md": "# Baseline\n",
                "src/legacy/a.ts": (
                    "export interface LegacyAlpha {\n"
                    "  customerId: string;\n"
                    "  branchId: string;\n"
                    "  eventDate: string;\n"
                    "  staffId: string;\n"
                    "}\n"
                ),
                "src/legacy/b.ts": (
                    "export interface LegacyBeta {\n"
                    "  customerId: string;\n"
                    "  branchId: string;\n"
                    "  eventDate: string;\n"
                    "  staffId: string;\n"
                    "}\n"
                ),
            },
        )

        res_empty = mod.check_shape_clones(repo, "HEAD~1", [])
        assert isinstance(res_empty, GateResult)
        assert res_empty.passed is True

        res_non_ts = mod.check_shape_clones(repo, "HEAD~1", ["README.md", "scripts/tool.py"])
        assert isinstance(res_non_ts, GateResult)
        assert res_non_ts.passed is True

    def test_preexisting_untouched_debt_ignored_when_unrelated_ts_edited(
        self, tmp_path: Path
    ) -> None:
        mod = _load_gate_shapes()
        repo = tmp_path / "legacy-ignored"
        _init_git_repo(
            repo,
            {
                "tsconfig.json": "{}\n",
                "src/legacy/alpha.ts": (
                    "export interface LegacyOrderInput {\n"
                    "  orderCode: string;\n"
                    "  warehouseId: string;\n"
                    "  dispatchDate: string;\n"
                    "  carrierId: string;\n"
                    "}\n"
                ),
                "src/legacy/beta.ts": (
                    "export interface LegacyInvoiceInput {\n"
                    "  orderCode: string;\n"
                    "  warehouseId: string;\n"
                    "  dispatchDate: string;\n"
                    "  carrierId: string;\n"
                    "}\n"
                ),
                "src/utils/format.ts": "export function formatLabel(raw: string): string {\n  return raw.trim();\n}\n",
            },
        )
        _commit_files(
            repo,
            {
                "src/utils/format.ts": (
                    "export function formatLabel(raw: string): string {\n"
                    "  return raw.trim().toUpperCase();\n"
                    "}\n"
                ),
            },
            "feat: touch unrelated clean TS file",
        )

        res = mod.check_shape_clones(repo, "HEAD~1", ["src/utils/format.ts"])
        assert isinstance(res, GateResult)
        assert res.passed is True, f"Expected untouched legacy clones to be ignored: {res}"

    def test_added_lines_by_file_scopes_to_touched_declarations(self, tmp_path: Path) -> None:
        mod = _load_gate_shapes()
        repo = tmp_path / "added-lines-scope"
        _init_git_repo(
            repo,
            {
                "tsconfig.json": "{}\n",
                "src/lib/agent/reschedule.ts": (
                    "export interface RescheduleAgentPayload {\n"
                    "  appointmentId: string;\n"
                    "  eventId: string;\n"
                    "  notes?: string;\n"
                    "  newEventDate: string;\n"
                    "}\n"
                ),
                "src/lib/agent/cancel.ts": (
                    "export interface CancelAgentPayload {\n"
                    "  appointmentId: string;\n"
                    "  eventId: string;\n"
                    "  notes?: string;\n"
                    "}\n\n"
                    "// line 7 comment\n"
                ),
            },
        )

        # Touching only comment line 7 outside declaration passes
        res_comment_only = mod.check_shape_clones(
            repo,
            "HEAD",
            ["src/lib/agent/cancel.ts"],
            added_lines_by_file={"src/lib/agent/cancel.ts": {7}},
        )
        assert isinstance(res_comment_only, GateResult)
        assert res_comment_only.passed is True

        # Touching lines 1-5 of the duplicate declaration fails closed
        res_decl = mod.check_shape_clones(
            repo,
            "HEAD",
            ["src/lib/agent/cancel.ts"],
            added_lines_by_file={"src/lib/agent/cancel.ts": {1, 2, 3, 4, 5}},
        )
        assert isinstance(res_decl, GateResult)
        assert res_decl.passed is False
        joined = "\n".join(res_decl.details)
        assert "RULE-TS-SIBLING-TYPE" in joined


# ---------------------------------------------------------------------------
# 2. Diff-Introduced Clones Fail Closed (All 4 Core Rule Families)
# ---------------------------------------------------------------------------


class TestGateShapesFailClosed:
    def test_new_zod_interface_dup_fails_with_rule_location_counterpart_and_fix(
        self, tmp_path: Path
    ) -> None:
        mod = _load_gate_shapes()
        repo = tmp_path / "zod-dup"
        _init_git_repo(
            repo,
            {
                "tsconfig.json": "{}\n",
                "src/bookings/schema.ts": (
                    'import { z } from "zod";\n\n'
                    "export const createBookingSchema = z.object({\n"
                    "  customerId: z.string(),\n"
                    "  branchId: z.string(),\n"
                    "  eventDate: z.string(),\n"
                    "  staffId: z.string(),\n"
                    "});\n"
                ),
            },
        )
        _commit_files(
            repo,
            {
                "src/bookings/input.ts": (
                    "export interface CreateBookingInput {\n"
                    "  customerId: string;\n"
                    "  branchId: string;\n"
                    "  eventDate: string;\n"
                    "  staffId: string;\n"
                    "}\n"
                ),
            },
            "feat: add duplicated interface mirroring createBookingSchema",
        )

        res = mod.check_shape_clones(repo, "HEAD~1", ["src/bookings/input.ts"])
        assert isinstance(res, GateResult)
        assert res.passed is False
        joined = "\n".join(res.details)
        assert "RULE-TS-ZOD-INTERFACE-DUP" in joined
        assert "src/bookings/input.ts:1" in joined
        assert "createBookingSchema" in joined
        assert "z.infer" in joined

    def test_new_sibling_type_fails_with_rule_location_counterpart_and_fix(
        self, tmp_path: Path
    ) -> None:
        mod = _load_gate_shapes()
        repo = tmp_path / "sibling-type"
        _init_git_repo(
            repo,
            {
                "tsconfig.json": "{}\n",
                "src/lib/agent/reschedule.ts": (
                    "export interface RescheduleAgentPayload {\n"
                    "  appointmentId: string;\n"
                    "  eventId: string;\n"
                    "  notes?: string;\n"
                    "  newEventDate: string;\n"
                    "}\n"
                ),
            },
        )
        _commit_files(
            repo,
            {
                "src/lib/agent/cancel.ts": (
                    "export interface CancelAgentPayload {\n"
                    "  appointmentId: string;\n"
                    "  eventId: string;\n"
                    "  notes?: string;\n"
                    "}\n"
                ),
            },
            "feat: add sibling CancelAgentPayload",
        )

        res = mod.check_shape_clones(repo, "HEAD~1", ["src/lib/agent/cancel.ts"])
        assert isinstance(res, GateResult)
        assert res.passed is False
        joined = "\n".join(res.details)
        assert "RULE-TS-SIBLING-TYPE" in joined
        assert "src/lib/agent/cancel.ts:1" in joined
        assert "RescheduleAgentPayload" in joined
        assert any(tok in joined for tok in ("Base & Delta", "Pick", "Omit"))

    def test_new_ui_props_clone_fails_with_rule_location_counterpart_and_fix(
        self, tmp_path: Path
    ) -> None:
        mod = _load_gate_shapes()
        repo = tmp_path / "ui-props-clone"
        _init_git_repo(
            repo,
            {
                "tsconfig.json": "{}\n",
                "src/components/BranchAlerts.tsx": (
                    "export interface BranchAlertsProps {\n"
                    "  branchId: string;\n"
                    "  departmentId: string;\n"
                    "  selectedDate: string;\n"
                    "  onRefresh: () => void;\n"
                    "  alertSeverity: string;\n"
                    "}\n\n"
                    "export function BranchAlerts(props: BranchAlertsProps) {\n"
                    "  return <div>{props.branchId}</div>;\n"
                    "}\n"
                ),
            },
        )
        _commit_files(
            repo,
            {
                "src/components/DepartmentFeedback.tsx": (
                    "export interface DepartmentFeedbackProps {\n"
                    "  branchId: string;\n"
                    "  departmentId: string;\n"
                    "  selectedDate: string;\n"
                    "  onRefresh: () => void;\n"
                    "}\n\n"
                    "export function DepartmentFeedback(props: DepartmentFeedbackProps) {\n"
                    "  return <section>{props.departmentId}</section>;\n"
                    "}\n"
                ),
            },
            "feat: add unrelated component with cloned Props",
        )

        res = mod.check_shape_clones(repo, "HEAD~1", ["src/components/DepartmentFeedback.tsx"])
        assert isinstance(res, GateResult)
        assert res.passed is False
        joined = "\n".join(res.details)
        assert "RULE-TS-UI-PROPS-CLONE" in joined
        assert "src/components/DepartmentFeedback.tsx:1" in joined
        assert "BranchAlertsProps" in joined
        assert any(tok in joined.lower() for tok in ("props", "compose", "base", "share"))

    def test_new_micro_helper_clone_fails_with_rule_location_counterpart_and_fix(
        self, tmp_path: Path
    ) -> None:
        mod = _load_gate_shapes()
        repo = tmp_path / "micro-clone"
        base_helper = (
            "export function readString(record: Record<string, unknown>, targetKey: string): string | null {\n"
            "  const normalized = targetKey.trim().toLowerCase();\n"
            "  const entry = Object.entries(record).find(([k]) => k.toLowerCase() === normalized);\n"
            "  if (!entry) {\n"
            "    return null;\n"
            "  }\n"
            "  const value = entry[1];\n"
            '  return typeof value === "string" ? value.trim() : null;\n'
            "}\n"
        )
        _init_git_repo(
            repo,
            {
                "tsconfig.json": "{}\n",
                "src/lib/snapshot-readers.ts": base_helper,
            },
        )
        _commit_files(
            repo,
            {
                "src/lib/snapshot-readers.ts": (
                    base_helper
                    + "\n"
                    + "export function readNumber(record: Record<string, unknown>, targetKey: string): number | null {\n"
                    + "  const normalized = targetKey.trim().toLowerCase();\n"
                    + "  const entry = Object.entries(record).find(([k]) => k.toLowerCase() === normalized);\n"
                    + "  if (!entry) {\n"
                    + "    return null;\n"
                    + "  }\n"
                    + "  const value = entry[1];\n"
                    + '  return typeof value === "number" ? value : null;\n'
                    + "}\n"
                ),
            },
            "feat: add duplicate readNumber micro-helper",
        )

        res = mod.check_shape_clones(repo, "HEAD~1", ["src/lib/snapshot-readers.ts"])
        assert isinstance(res, GateResult)
        assert res.passed is False
        joined = "\n".join(res.details)
        assert "RULE-TS-MICRO-CLONE" in joined
        assert "src/lib/snapshot-readers.ts:11" in joined
        assert "readString" in joined
        assert any(tok in joined.lower() for tok in ("helper", "reusable", "extract", "utility"))


# ---------------------------------------------------------------------------
# 3. Escape Hatch Validation & Advisory Parent-Child Non-Blocking Semantics
# ---------------------------------------------------------------------------


class TestGateShapesEscapeHatchAndAdvisory:
    def test_valid_escape_hatch_with_reason_passes(self, tmp_path: Path) -> None:
        mod = _load_gate_shapes()
        repo = tmp_path / "escape-valid"
        _init_git_repo(
            repo,
            {
                "tsconfig.json": "{}\n",
                "src/lib/agent/reschedule.ts": (
                    "export interface RescheduleAgentPayload {\n"
                    "  appointmentId: string;\n"
                    "  eventId: string;\n"
                    "  notes?: string;\n"
                    "  newEventDate: string;\n"
                    "}\n"
                ),
            },
        )
        _commit_files(
            repo,
            {
                "src/lib/agent/cancel.ts": (
                    "// edge-allow: sibling-shape distinct public webhook wire payload\n"
                    "export interface CancelAgentPayload {\n"
                    "  appointmentId: string;\n"
                    "  eventId: string;\n"
                    "  notes?: string;\n"
                    "}\n"
                ),
            },
            "feat: add explicitly allowed sibling payload",
        )

        res = mod.check_shape_clones(repo, "HEAD~1", ["src/lib/agent/cancel.ts"])
        assert isinstance(res, GateResult)
        assert res.passed is True, f"Valid escape hatch should pass: {res}"

    def test_empty_escape_hatch_without_reason_fails(self, tmp_path: Path) -> None:
        mod = _load_gate_shapes()
        for label, directive in (
            ("empty", "// edge-allow: sibling-shape"),
            ("spaces", "// edge-allow: sibling-shape   "),
        ):
            repo = tmp_path / f"escape-{label}"
            _init_git_repo(
                repo,
                {
                    "tsconfig.json": "{}\n",
                    "src/lib/agent/reschedule.ts": (
                        "export interface RescheduleAgentPayload {\n"
                        "  appointmentId: string;\n"
                        "  eventId: string;\n"
                        "  notes?: string;\n"
                        "  newEventDate: string;\n"
                        "}\n"
                    ),
                },
            )
            _commit_files(
                repo,
                {
                    "src/lib/agent/cancel.ts": (
                        f"{directive}\n"
                        "export interface CancelAgentPayload {\n"
                        "  appointmentId: string;\n"
                        "  eventId: string;\n"
                        "  notes?: string;\n"
                        "}\n"
                    ),
                },
                "feat: add empty escape hatch without reason",
            )

            res = mod.check_shape_clones(repo, "HEAD~1", ["src/lib/agent/cancel.ts"])
            assert isinstance(res, GateResult)
            assert res.passed is False, f"Empty escape hatch ({label}) MUST FAIL"
            assert "RULE-TS-SIBLING-TYPE" in "\n".join(res.details)

    def test_direct_parent_child_ui_props_advisory_does_not_block(self, tmp_path: Path) -> None:
        mod = _load_gate_shapes()
        repo = tmp_path / "parent-child-advisory"
        _init_git_repo(
            repo,
            {
                "tsconfig.json": "{}\n",
                "src/components/ChildRow.tsx": (
                    "export interface ChildRowProps {\n"
                    "  data: string[];\n"
                    "  currency: string;\n"
                    "  isPending: boolean;\n"
                    "  branchId: string;\n"
                    "}\n\n"
                    "export function ChildRow(props: ChildRowProps) {\n"
                    "  return <tr><td>{props.branchId}</td></tr>;\n"
                    "}\n"
                ),
            },
        )
        _commit_files(
            repo,
            {
                "src/components/ParentTable.tsx": (
                    'import { ChildRow } from "./ChildRow";\n\n'
                    "export interface ParentTableProps {\n"
                    "  data: string[];\n"
                    "  currency: string;\n"
                    "  isPending: boolean;\n"
                    "  branchId: string;\n"
                    "  tableTitle: string;\n"
                    "}\n\n"
                    "export function ParentTable(props: ParentTableProps) {\n"
                    "  return (\n"
                    "    <table>\n"
                    "      <tbody>\n"
                    "        <ChildRow\n"
                    "          data={props.data}\n"
                    "          currency={props.currency}\n"
                    "          isPending={props.isPending}\n"
                    "          branchId={props.branchId}\n"
                    "        />\n"
                    "      </tbody>\n"
                    "    </table>\n"
                    "  );\n"
                    "}\n"
                ),
            },
            "feat: add parent table passing props directly to ChildRow",
        )

        res = mod.check_shape_clones(repo, "HEAD~1", ["src/components/ParentTable.tsx"])
        assert isinstance(res, GateResult)
        assert res.passed is True, f"Direct parent-child UI props must stay advisory PASS: {res}"


# ---------------------------------------------------------------------------
# 4. Integration into `gate_mixin.py` & `gate.py` (`EdgeVerificationGate`)
# ---------------------------------------------------------------------------


class TestEdgeVerificationGateShapeIntegration:
    def test_gate_enforces_shape_clones_on_typescript_repo_for_all_and_feature_tracks(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "ts-gate-integration"
        _init_git_repo(
            repo,
            {
                "tsconfig.json": "{}\n",
                "src/lib/agent/reschedule.ts": (
                    "export interface RescheduleAgentPayload {\n"
                    "  appointmentId: string;\n"
                    "  eventId: string;\n"
                    "  notes?: string;\n"
                    "  newEventDate: string;\n"
                    "}\n"
                ),
            },
        )
        _commit_files(
            repo,
            {
                "src/lib/agent/cancel.ts": (
                    "export interface CancelAgentPayload {\n"
                    "  appointmentId: string;\n"
                    "  eventId: string;\n"
                    "  notes?: string;\n"
                    "}\n"
                ),
            },
            "feat: introduce sibling type clone in TS repo",
        )

        gate = EdgeVerificationGate(repo)
        assert hasattr(gate, "check_shape_clones"), "EdgeVerificationGate must expose check_shape_clones"

        direct = gate.check_shape_clones(base_ref="HEAD~1")
        assert isinstance(direct, GateResult)
        assert direct.passed is False
        assert "RULE-TS-SIBLING-TYPE" in "\n".join(direct.details)

        for track, is_refactor in (("all", True), ("feature", False)):
            payload = gate.run_all_structured(
                base_ref="HEAD~1",
                is_refactor=is_refactor,
                skip_verification=True,
                track=track,
            )
            stages = _stage_map(payload)
            assert "Shape Clone Gate" in stages, f"Missing Shape Clone Gate in track={track}"
            assert stages["Shape Clone Gate"]["passed"] is False
            assert payload["all_passed"] is False

    def test_gate_skips_shape_clones_on_python_only_repo(self, tmp_path: Path) -> None:
        repo = tmp_path / "python-only-repo"
        _init_git_repo(
            repo,
            {
                "pyproject.toml": '[project]\nname = "pure-py"\nversion = "0.1.0"\n',
                "tools/calc.py": "def add(a: int, b: int) -> int:\n    return a + b\n",
            },
        )
        _commit_files(
            repo,
            {
                "tools/calc.py": "def add(a: int, b: int) -> int:\n    return a + b + 0\n",
            },
            "feat: touch python file only",
        )

        payload = EdgeVerificationGate(repo).run_all_structured(
            base_ref="HEAD~1",
            is_refactor=True,
            skip_verification=True,
            track="all",
        )
        stages = _stage_map(payload)
        assert "Shape Clone Gate" in stages
        assert stages["Shape Clone Gate"]["passed"] is True
        assert stages["Shape Clone Gate"]["message"] == "Skipped (inactive profile)"
        assert payload["all_passed"] is True
