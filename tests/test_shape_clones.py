"""
RED Contract & Integration Tests for the Deterministic TypeScript AST Shape,
Zod-vs-Interface, UI Props, and Micro-Helper Clone Engine (`tools/audit/shape_clones.py`,
`tools/audit/ts_shape_extractor.mjs`, and `tools/audit/cli_tracks.py:run_clones_track`).

Epic #74 / Slice 1 (`oguzalp7/edge#75`, `--slice shape-clones-engine`).
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Dict

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools.audit.cli_tracks import run_clones_track

_MS_MONOLITH_TS_PKG = Path("/home/oguz/MS-Randevu-monolith/node_modules/typescript")


def _load_shape_clones():
    """Import the target engine lazily so pytest collects all RED tests cleanly."""
    import tools.audit.shape_clones as mod

    return mod


def _write_files(root: Path, files: Dict[str, str]) -> None:
    for rel_path, content in files.items():
        full = root / rel_path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(content, encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. Public Exports & Canonical Rule Constants
# ---------------------------------------------------------------------------


class TestExportsAndConstants:
    def test_public_exports_and_rule_constants(self) -> None:
        mod = _load_shape_clones()

        assert mod.RULE_ZOD_INTERFACE_DUP == "RULE-TS-ZOD-INTERFACE-DUP"
        assert mod.RULE_ZOD_CLONE == "RULE-TS-ZOD-CLONE"
        assert mod.RULE_SIBLING_TYPE == "RULE-TS-SIBLING-TYPE"
        assert mod.RULE_UI_PROPS_CLONE == "RULE-TS-UI-PROPS-CLONE"
        assert mod.RULE_MICRO_CLONE == "RULE-TS-MICRO-CLONE"

        for symbol in (
            "ShapeCloneScanner",
            "ShapeCloneFinding",
            "ShapeCloneReport",
            "extract_allow_reason",
            "format_shape_clones_toon",
            "format_shape_clones_markdown",
            "format_shape_clones_human",
        ):
            assert hasattr(mod, symbol), f"Missing required public export: {symbol}"


# ---------------------------------------------------------------------------
# 2. All 5 Detection Rules (Pure-Python Fallback — Hermetic, No node_modules)
# ---------------------------------------------------------------------------


class TestDetectionRules:
    def test_rule_zod_interface_dup_detected_and_suggests_z_infer(self, tmp_path: Path) -> None:
        mod = _load_shape_clones()
        _write_files(
            tmp_path,
            {
                "src/bookings/create.ts": (
                    'import { z } from "zod";\n\n'
                    "export const createBookingSchema = z.object({\n"
                    "  customerId: z.string(),\n"
                    "  branchId: z.string(),\n"
                    "  eventDate: z.string(),\n"
                    "  staffId: z.string(),\n"
                    "});\n\n"
                    "export interface CreateBookingInput {\n"
                    "  customerId: string;\n"
                    "  branchId: string;\n"
                    "  eventDate: string;\n"
                    "  staffId: string;\n"
                    "}\n"
                ),
            },
        )

        report = mod.ShapeCloneScanner(prefer_ts_ast=False).scan(tmp_path)
        assert isinstance(report, mod.ShapeCloneReport)
        matches = [f for f in report.findings if f.rule_id == mod.RULE_ZOD_INTERFACE_DUP]
        assert len(matches) == 1
        finding = matches[0]
        assert isinstance(finding, mod.ShapeCloneFinding)
        assert finding.score >= 0.80
        assert finding.advisory is False
        assert {finding.left_symbol, finding.right_symbol} == {
            "createBookingSchema",
            "CreateBookingInput",
        }
        assert "z.infer" in finding.suggested_fix

        # Clean control: deriving via z.infer<typeof ...> must NOT trigger RULE-TS-ZOD-INTERFACE-DUP
        clean_dir = tmp_path / "clean_repo"
        _write_files(
            clean_dir,
            {
                "src/bookings/create.ts": (
                    'import { z } from "zod";\n\n'
                    "export const createBookingSchema = z.object({\n"
                    "  customerId: z.string(),\n"
                    "  branchId: z.string(),\n"
                    "  eventDate: z.string(),\n"
                    "  staffId: z.string(),\n"
                    "});\n\n"
                    "export type CreateBookingInput = z.infer<typeof createBookingSchema>;\n"
                ),
            },
        )
        clean_report = mod.ShapeCloneScanner(prefer_ts_ast=False).scan(clean_dir)
        assert [f for f in clean_report.findings if f.rule_id == mod.RULE_ZOD_INTERFACE_DUP] == []

    def test_rule_zod_clone_detected_and_suggests_composition(self, tmp_path: Path) -> None:
        mod = _load_shape_clones()
        _write_files(
            tmp_path,
            {
                "src/bookings/schemas.ts": (
                    'import { z } from "zod";\n\n'
                    "export const createReservationSchema = z.object({\n"
                    "  customerId: z.string(),\n"
                    "  branchId: z.string(),\n"
                    "  eventDate: z.string(),\n"
                    "  staffId: z.string(),\n"
                    "});\n\n"
                    "export const updateReservationSchema = z.object({\n"
                    "  customerId: z.string(),\n"
                    "  branchId: z.string(),\n"
                    "  eventDate: z.string(),\n"
                    "  staffId: z.string(),\n"
                    "  overrideReason: z.string().optional(),\n"
                    "});\n"
                ),
            },
        )

        report = mod.ShapeCloneScanner(prefer_ts_ast=False).scan(tmp_path)
        matches = [f for f in report.findings if f.rule_id == mod.RULE_ZOD_CLONE]
        assert len(matches) == 1
        finding = matches[0]
        assert finding.score >= 0.70
        assert finding.advisory is False
        assert {finding.left_symbol, finding.right_symbol} == {
            "createReservationSchema",
            "updateReservationSchema",
        }
        assert any(
            token in finding.suggested_fix for token in (".partial()", ".omit()", ".extend()")
        )

    def test_rule_sibling_type_detected_and_suggests_base_delta(self, tmp_path: Path) -> None:
        mod = _load_shape_clones()
        # 3 shared non-generic keys / 4 total keys = 0.75 Jaccard overlap
        _write_files(
            tmp_path,
            {
                "src/lib/agent/action-adapter.ts": (
                    "export interface RescheduleAgentPayload {\n"
                    "  appointmentId: string;\n"
                    "  eventId: string;\n"
                    "  notes?: string;\n"
                    "  newEventDate: string;\n"
                    "}\n\n"
                    "export interface CancelAgentPayload {\n"
                    "  appointmentId: string;\n"
                    "  eventId: string;\n"
                    "  notes?: string;\n"
                    "}\n"
                ),
            },
        )

        report = mod.ShapeCloneScanner(prefer_ts_ast=False).scan(tmp_path)
        matches = [f for f in report.findings if f.rule_id == mod.RULE_SIBLING_TYPE]
        assert len(matches) == 1
        finding = matches[0]
        assert finding.score >= 0.70
        assert finding.advisory is False
        assert {finding.left_symbol, finding.right_symbol} == {
            "RescheduleAgentPayload",
            "CancelAgentPayload",
        }
        assert any(
            token in finding.suggested_fix for token in ("Base & Delta", "Pick", "Omit")
        )

    def test_rule_ui_props_clone_detected_across_unrelated_components(self, tmp_path: Path) -> None:
        mod = _load_shape_clones()
        # 4 shared non-generic props / 5 total props = 0.80 Jaccard overlap across unrelated TSX files
        _write_files(
            tmp_path,
            {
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
        )

        report = mod.ShapeCloneScanner(prefer_ts_ast=False).scan(tmp_path)
        matches = [f for f in report.findings if f.rule_id == mod.RULE_UI_PROPS_CLONE]
        assert len(matches) == 1
        finding = matches[0]
        assert finding.score >= 0.70
        assert finding.advisory is False
        assert {finding.left_symbol, finding.right_symbol} == {
            "BranchAlertsProps",
            "DepartmentFeedbackProps",
        }

    def test_rule_micro_clone_detected_for_same_file_helpers(self, tmp_path: Path) -> None:
        mod = _load_shape_clones()
        _write_files(
            tmp_path,
            {
                "src/lib/snapshot-readers.ts": (
                    "export function readString(record: Record<string, unknown>, targetKey: string): string | null {\n"
                    "  const normalized = targetKey.trim().toLowerCase();\n"
                    "  const entry = Object.entries(record).find(([k]) => k.toLowerCase() === normalized);\n"
                    "  if (!entry) {\n"
                    "    return null;\n"
                    "  }\n"
                    "  const value = entry[1];\n"
                    '  return typeof value === "string" ? value.trim() : null;\n'
                    "}\n\n"
                    "export function readNumber(record: Record<string, unknown>, targetKey: string): number | null {\n"
                    "  const normalized = targetKey.trim().toLowerCase();\n"
                    "  const entry = Object.entries(record).find(([k]) => k.toLowerCase() === normalized);\n"
                    "  if (!entry) {\n"
                    "    return null;\n"
                    "  }\n"
                    "  const value = entry[1];\n"
                    '  return typeof value === "number" ? value : null;\n'
                    "}\n"
                ),
            },
        )

        report = mod.ShapeCloneScanner(prefer_ts_ast=False).scan(tmp_path)
        matches = [f for f in report.findings if f.rule_id == mod.RULE_MICRO_CLONE]
        assert len(matches) == 1
        finding = matches[0]
        assert finding.score >= 0.75
        assert finding.advisory is False
        assert {finding.left_symbol, finding.right_symbol} == {"readString", "readNumber"}


# ---------------------------------------------------------------------------
# 3. Empirical Calibration Filters
# ---------------------------------------------------------------------------


class TestEmpiricalCalibrationFilters:
    def test_generic_key_noise_suppression(self, tmp_path: Path) -> None:
        mod = _load_shape_clones()
        _write_files(
            tmp_path,
            {
                "src/domain/catalog-refs.ts": (
                    "export interface BranchRef {\n"
                    "  id: string;\n"
                    "  code: string;\n"
                    "  name: string;\n"
                    "}\n\n"
                    "export interface DepartmentRef {\n"
                    "  id: string;\n"
                    "  code: string;\n"
                    "  name: string;\n"
                    "}\n"
                ),
            },
        )

        report = mod.ShapeCloneScanner(prefer_ts_ast=False).scan(tmp_path)
        sibling_findings = [
            f
            for f in (*report.findings, *report.advisory_findings)
            if f.rule_id == mod.RULE_SIBLING_TYPE
        ]
        assert sibling_findings == []

    def test_thin_action_wrappers_with_distinct_callees_excluded(self, tmp_path: Path) -> None:
        mod = _load_shape_clones()
        _write_files(
            tmp_path,
            {
                "src/actions/bookings.ts": (
                    'import { requireSession } from "@/lib/auth";\n'
                    'import { createPhoneBooking, getBookingCalendarDots } from "@/lib/bookings/service";\n\n'
                    "export async function createPhoneBookingAction(input: { customerId: string; branchId: string }) {\n"
                    "  const session = await requireSession();\n"
                    "  if (!session.userId) {\n"
                    '    return { ok: false, error: "UNAUTHORIZED" };\n'
                    "  }\n"
                    "  const data = await createPhoneBooking(session.tenantId, input);\n"
                    "  return { ok: true, data };\n"
                    "}\n\n"
                    "export async function getBookingCalendarDotsAction(input: { monthKey: string; branchId: string }) {\n"
                    "  const session = await requireSession();\n"
                    "  if (!session.userId) {\n"
                    '    return { ok: false, error: "UNAUTHORIZED" };\n'
                    "  }\n"
                    "  const data = await getBookingCalendarDots(session.tenantId, input);\n"
                    "  return { ok: true, data };\n"
                    "}\n"
                ),
            },
        )

        report = mod.ShapeCloneScanner(prefer_ts_ast=False).scan(tmp_path)
        micro_findings = [f for f in report.findings if f.rule_id == mod.RULE_MICRO_CLONE]
        assert micro_findings == []

    def test_direct_parent_child_ui_props_downgraded_to_advisory(self, tmp_path: Path) -> None:
        mod = _load_shape_clones()
        _write_files(
            tmp_path,
            {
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
        )

        report = mod.ShapeCloneScanner(prefer_ts_ast=False).scan(tmp_path)
        blocking_ui = [f for f in report.findings if f.rule_id == mod.RULE_UI_PROPS_CLONE]
        advisory_ui = [f for f in report.advisory_findings if f.rule_id == mod.RULE_UI_PROPS_CLONE]

        assert blocking_ui == []
        assert len(advisory_ui) == 1
        assert advisory_ui[0].advisory is True
        assert {advisory_ui[0].left_symbol, advisory_ui[0].right_symbol} == {
            "ParentTableProps",
            "ChildRowProps",
        }


# ---------------------------------------------------------------------------
# 4. Transparent Escape Hatch (`// edge-allow: sibling-shape <reason>`)
# ---------------------------------------------------------------------------


class TestEscapeHatch:
    def test_extract_allow_reason_valid_and_empty(self) -> None:
        mod = _load_shape_clones()

        assert (
            mod.extract_allow_reason("// edge-allow: sibling-shape distinct API wire contract")
            == "distinct API wire contract"
        )
        assert (
            mod.extract_allow_reason(
                "export interface Foo { // edge-allow: sibling-shape legacy v1 contract"
            )
            == "legacy v1 contract"
        )
        assert mod.extract_allow_reason("// edge-allow: sibling-shape") is None
        assert mod.extract_allow_reason("// edge-allow: sibling-shape   ") is None
        assert mod.extract_allow_reason("// ordinary comment") is None

    def test_escape_hatch_suppresses_above_and_inline_declarations(self, tmp_path: Path) -> None:
        mod = _load_shape_clones()

        above_dir = tmp_path / "above"
        _write_files(
            above_dir,
            {
                "src/agent.ts": (
                    "export interface RescheduleAgentPayload {\n"
                    "  appointmentId: string;\n"
                    "  eventId: string;\n"
                    "  notes?: string;\n"
                    "  newEventDate: string;\n"
                    "}\n\n"
                    "// edge-allow: sibling-shape distinct API wire contract\n"
                    "export interface CancelAgentPayload {\n"
                    "  appointmentId: string;\n"
                    "  eventId: string;\n"
                    "  notes?: string;\n"
                    "}\n"
                ),
            },
        )
        report_above = mod.ShapeCloneScanner(prefer_ts_ast=False).scan(above_dir)
        assert [f for f in report_above.findings if f.rule_id == mod.RULE_SIBLING_TYPE] == []

        inline_dir = tmp_path / "inline"
        _write_files(
            inline_dir,
            {
                "src/agent.ts": (
                    "export interface RescheduleAgentPayload {\n"
                    "  appointmentId: string;\n"
                    "  eventId: string;\n"
                    "  notes?: string;\n"
                    "  newEventDate: string;\n"
                    "}\n\n"
                    "export interface CancelAgentPayload { // edge-allow: sibling-shape distinct API wire contract\n"
                    "  appointmentId: string;\n"
                    "  eventId: string;\n"
                    "  notes?: string;\n"
                    "}\n"
                ),
            },
        )
        report_inline = mod.ShapeCloneScanner(prefer_ts_ast=False).scan(inline_dir)
        assert [f for f in report_inline.findings if f.rule_id == mod.RULE_SIBLING_TYPE] == []

    def test_escape_hatch_empty_reason_rejected(self, tmp_path: Path) -> None:
        mod = _load_shape_clones()

        for label, comment in (
            ("bare", "// edge-allow: sibling-shape"),
            ("whitespace", "// edge-allow: sibling-shape   "),
        ):
            case_dir = tmp_path / label
            _write_files(
                case_dir,
                {
                    "src/agent.ts": (
                        "export interface RescheduleAgentPayload {\n"
                        "  appointmentId: string;\n"
                        "  eventId: string;\n"
                        "  notes?: string;\n"
                        "  newEventDate: string;\n"
                        "}\n\n"
                        f"{comment}\n"
                        "export interface CancelAgentPayload {\n"
                        "  appointmentId: string;\n"
                        "  eventId: string;\n"
                        "  notes?: string;\n"
                        "}\n"
                    ),
                },
            )
            report = mod.ShapeCloneScanner(prefer_ts_ast=False).scan(case_dir)
            matches = [f for f in report.findings if f.rule_id == mod.RULE_SIBLING_TYPE]
            assert len(matches) == 1, f"Empty escape hatch ({label}) must NOT suppress finding"


# ---------------------------------------------------------------------------
# 5. Diff-Scoping Hook for Slice 2 (`scoped_files` + `added_lines_by_file`)
# ---------------------------------------------------------------------------


class TestDiffScopingHook:
    def test_scoped_files_and_added_lines_filter_preexisting_clones(self, tmp_path: Path) -> None:
        mod = _load_shape_clones()
        _write_files(
            tmp_path,
            {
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
                "src/existing/booking-base.ts": (
                    "export interface BookingCreatePayload {\n"
                    "  customerId: string;\n"
                    "  branchId: string;\n"
                    "  eventDate: string;\n"
                    "  staffId: string;\n"
                    "}\n"
                ),
                "src/new/booking-clone.ts": (
                    "export interface BookingDuplicatePayload {\n"
                    "  customerId: string;\n"
                    "  branchId: string;\n"
                    "  eventDate: string;\n"
                    "  staffId: string;\n"
                    "}\n"
                    "\n"
                    "// unrelated trailing note on line 8\n"
                ),
            },
        )

        scanner = mod.ShapeCloneScanner(prefer_ts_ast=False)

        # Unscoped scan finds BOTH the legacy pair and the newly added pair
        full_report = scanner.scan(tmp_path)
        full_pairs = {
            frozenset((f.left_symbol, f.right_symbol))
            for f in full_report.findings
            if f.rule_id == mod.RULE_SIBLING_TYPE
        }
        assert frozenset(("LegacyOrderInput", "LegacyInvoiceInput")) in full_pairs
        assert frozenset(("BookingCreatePayload", "BookingDuplicatePayload")) in full_pairs

        # Scoped scan targeting ONLY newly modified file & added declaration lines
        scoped_report = scanner.scan(
            tmp_path,
            scoped_files=["src/new/booking-clone.ts"],
            added_lines_by_file={"src/new/booking-clone.ts": {1, 2, 3, 4, 5, 6}},
        )
        scoped_pairs = {
            frozenset((f.left_symbol, f.right_symbol))
            for f in scoped_report.findings
            if f.rule_id == mod.RULE_SIBLING_TYPE
        }
        assert frozenset(("BookingCreatePayload", "BookingDuplicatePayload")) in scoped_pairs
        assert frozenset(("LegacyOrderInput", "LegacyInvoiceInput")) not in scoped_pairs

        # Scoped scan touching only an unrelated line outside the declaration emits nothing
        comment_only_report = scanner.scan(
            tmp_path,
            scoped_files=["src/new/booking-clone.ts"],
            added_lines_by_file={"src/new/booking-clone.ts": {8}},
        )
        assert [f for f in comment_only_report.findings if f.rule_id == mod.RULE_SIBLING_TYPE] == []


# ---------------------------------------------------------------------------
# 6. TS AST Extractor File Existence & Node Integration Check
# ---------------------------------------------------------------------------


class TestTsAstExtractorAndFallback:
    def test_ts_shape_extractor_mjs_exists(self) -> None:
        extractor = ROOT_DIR / "tools" / "audit" / "ts_shape_extractor.mjs"
        assert extractor.is_file(), f"Missing TS AST extractor script: {extractor}"

    def test_python_fallback_mode_without_node_modules_or_when_disabled(self, tmp_path: Path) -> None:
        mod = _load_shape_clones()
        _write_files(
            tmp_path,
            {
                "package.json": '{"name": "hermetic-no-ts", "private": true}\n',
                "src/types.ts": (
                    "export interface AlphaPayload {\n"
                    "  appointmentId: string;\n"
                    "  eventId: string;\n"
                    "  branchId: string;\n"
                    "}\n"
                ),
            },
        )

        # No node_modules/typescript -> falls back cleanly to python-fallback
        report_auto = mod.ShapeCloneScanner(prefer_ts_ast=True).scan(tmp_path)
        assert report_auto.extractor_mode == "python-fallback"

        # Explicitly disabled -> python-fallback
        report_disabled = mod.ShapeCloneScanner(prefer_ts_ast=False).scan(tmp_path)
        assert report_disabled.extractor_mode == "python-fallback"

    @pytest.mark.skipif(
        shutil.which("node") is None or not _MS_MONOLITH_TS_PKG.is_dir(),
        reason="node or /home/oguz/MS-Randevu-monolith/node_modules/typescript unavailable",
    )
    def test_ts_ast_mode_detects_inline_tsx_props(self, tmp_path: Path) -> None:
        mod = _load_shape_clones()
        (tmp_path / "node_modules").mkdir(parents=True, exist_ok=True)
        (tmp_path / "node_modules" / "typescript").symlink_to(_MS_MONOLITH_TS_PKG)
        _write_files(
            tmp_path,
            {
                "package.json": '{"name": "hermetic-ts-ast", "private": true}\n',
                "src/components/BookingCard.tsx": (
                    "export function BookingCard({\n"
                    "  customerId,\n"
                    "  branchId,\n"
                    "  eventDate,\n"
                    "  staffId,\n"
                    "  serviceTitle,\n"
                    "}: {\n"
                    "  customerId: string;\n"
                    "  branchId: string;\n"
                    "  eventDate: string;\n"
                    "  staffId: string;\n"
                    "  serviceTitle: string;\n"
                    "}) {\n"
                    "  return <div>{serviceTitle}</div>;\n"
                    "}\n"
                ),
                "src/components/AppointmentCard.tsx": (
                    "export function AppointmentCard({\n"
                    "  customerId,\n"
                    "  branchId,\n"
                    "  eventDate,\n"
                    "  staffId,\n"
                    "}: {\n"
                    "  customerId: string;\n"
                    "  branchId: string;\n"
                    "  eventDate: string;\n"
                    "  staffId: string;\n"
                    "}) {\n"
                    "  return <section>{customerId}</section>;\n"
                    "}\n"
                ),
            },
        )

        ast_report = mod.ShapeCloneScanner(prefer_ts_ast=True).scan(tmp_path)
        assert ast_report.extractor_mode == "ts-ast"
        ui_matches = [f for f in ast_report.findings if f.rule_id == mod.RULE_UI_PROPS_CLONE]
        assert len(ui_matches) >= 1
        assert ui_matches[0].score >= 0.70
        matched_symbols = {ui_matches[0].left_symbol, ui_matches[0].right_symbol}
        assert any("BookingCard" in sym for sym in matched_symbols)
        assert any("AppointmentCard" in sym for sym in matched_symbols)

        # Explicitly disabling TS AST on the same repo uses python-fallback
        fallback_report = mod.ShapeCloneScanner(prefer_ts_ast=False).scan(tmp_path)
        assert fallback_report.extractor_mode == "python-fallback"


# ---------------------------------------------------------------------------
# 7. Formatters & `run_clones_track` Integration (`tools/audit/cli_tracks.py`)
# ---------------------------------------------------------------------------


class TestClonesTrackAndFormattersIntegration:
    def _seed_clone_repo(self, root: Path) -> None:
        _write_files(
            root,
            {
                "src/bookings/create.ts": (
                    'import { z } from "zod";\n\n'
                    "export const createBookingSchema = z.object({\n"
                    "  customerId: z.string(),\n"
                    "  branchId: z.string(),\n"
                    "  eventDate: z.string(),\n"
                    "  staffId: z.string(),\n"
                    "});\n\n"
                    "export interface CreateBookingInput {\n"
                    "  customerId: string;\n"
                    "  branchId: string;\n"
                    "  eventDate: string;\n"
                    "  staffId: string;\n"
                    "}\n"
                ),
                "src/lib/agent/action-adapter.ts": (
                    "export interface RescheduleAgentPayload {\n"
                    "  appointmentId: string;\n"
                    "  eventId: string;\n"
                    "  notes?: string;\n"
                    "  newEventDate: string;\n"
                    "}\n\n"
                    "export interface CancelAgentPayload {\n"
                    "  appointmentId: string;\n"
                    "  eventId: string;\n"
                    "  notes?: string;\n"
                    "}\n"
                ),
            },
        )

    def test_shape_clone_formatters_direct(self, tmp_path: Path) -> None:
        mod = _load_shape_clones()
        self._seed_clone_repo(tmp_path)
        report = mod.ShapeCloneScanner(prefer_ts_ast=False).scan(tmp_path)

        toon_out = mod.format_shape_clones_toon(report)
        md_out = mod.format_shape_clones_markdown(report)
        human_out = mod.format_shape_clones_human(report)

        for rendered in (toon_out, md_out, human_out):
            assert isinstance(rendered, str) and rendered.strip()
            assert "RULE-TS-" in rendered

    def test_run_clones_track_json_preserves_clones_and_adds_shape_clones(
        self, tmp_path: Path
    ) -> None:
        self._seed_clone_repo(tmp_path)
        raw = run_clones_track(str(tmp_path), "json")
        payload = json.loads(raw)

        # Existing DRYER keys preserved
        assert "clones" in payload
        assert "clusters" in payload["clones"]
        assert "pairs" in payload["clones"]

        # New shape_clones payload present with findings & inventory_counts
        assert "shape_clones" in payload
        shape_clones = payload["shape_clones"]
        assert isinstance(shape_clones["inventory_counts"], dict)
        assert isinstance(shape_clones["findings"], list)
        assert len(shape_clones["findings"]) >= 2
        rule_ids = {item["rule_id"] for item in shape_clones["findings"]}
        assert "RULE-TS-ZOD-INTERFACE-DUP" in rule_ids
        assert "RULE-TS-SIBLING-TYPE" in rule_ids

    def test_run_clones_track_toon_markdown_human(self, tmp_path: Path) -> None:
        self._seed_clone_repo(tmp_path)

        toon_out = run_clones_track(str(tmp_path), "toon")
        assert isinstance(toon_out, str) and toon_out.strip()
        assert "RULE-TS-" in toon_out

        md_out = run_clones_track(str(tmp_path), "markdown")
        assert "shape" in md_out.lower()
        assert "RULE-TS-" in md_out

        human_out = run_clones_track(str(tmp_path), "human")
        assert "shape" in human_out.lower()
        assert "RULE-TS-" in human_out
