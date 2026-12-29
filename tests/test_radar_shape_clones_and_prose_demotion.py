"""
RED Contract & Integration Tests for Epic #74 Slice 3 (`oguzalp7/edge#77`,
`--slice radar-shapes-and-prose-demotion`):
1. Radar shape-clone ingestion (`tools/radar/scanner_rules.py:scan_shape_clones`
   + `RadarScanner.scan_core()`).
2. Radar ticket export metric target routing (`tools/radar/cli_export.py:_derive_metric_targets`).
3. TypeScript profile prose demotion (`profiles/typescript/PLAYBOOK.md`,
   `profiles/typescript/agents/{coder,surgeon,examiner}.md`) with `<= 40`-line budget.
4. `skills/edge-audit/SKILL.md` `--track clones` documentation.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Dict, List

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools.radar import cli_export, scanner_rules
from tools.radar.models import LedgerItem
from tools.radar.scanner import RadarScanner

PROFILE_OVERLAY_MAX_LINES = 40

SHAPE_CLONE_RULE_IDS = (
    "RULE-TS-ZOD-INTERFACE-DUP",
    "RULE-TS-ZOD-CLONE",
    "RULE-TS-SIBLING-TYPE",
    "RULE-TS-UI-PROPS-CLONE",
    "RULE-TS-MICRO-CLONE",
    "RULE-TS-SHAPE-CLONE",
)


def _write_files(root: Path, files: Dict[str, str]) -> None:
    for rel_path, content in files.items():
        full = root / rel_path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(content, encoding="utf-8")


def _seed_ts_shape_repo(root: Path) -> None:
    """Seed a hermetic TS repo with positive clones plus generic & allowed negative controls."""
    _write_files(
        root,
        {
            "tsconfig.json": "{}\n",
            # Positive 1: RULE-TS-ZOD-INTERFACE-DUP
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
            # Positive 2: RULE-TS-SIBLING-TYPE (3/4 = 75% non-generic overlap)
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
            # Negative control 1: Generic-key noise ({id, code, name} only) -> MUST NOT emit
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
            # Negative control 2: Explicit escape hatch with non-empty reason -> MUST NOT emit
            "src/domain/webhook-wire.ts": (
                "export interface InboundWebhookV1 {\n"
                "  webhookId: string;\n"
                "  signatureHash: string;\n"
                "  deliveryAttempt: number;\n"
                "  payloadChecksum: string;\n"
                "}\n\n"
                "// edge-allow: sibling-shape distinct external v2 webhook wire contract\n"
                "export interface InboundWebhookV2 {\n"
                "  webhookId: string;\n"
                "  signatureHash: string;\n"
                "  deliveryAttempt: number;\n"
                "  payloadChecksum: string;\n"
                "}\n"
            ),
        },
    )


def _extract_clones_skill_section(markdown: str) -> str:
    """Extract the `### 4.` `--track clones` section from `skills/edge-audit/SKILL.md`."""
    lines = markdown.splitlines()
    selected: List[str] = []
    in_section = False
    for line in lines:
        stripped = line.strip()
        if re.match(r"^###\s+.*clones", stripped, flags=re.IGNORECASE):
            in_section = True
            selected.append(line)
            continue
        if in_section:
            if stripped.startswith("### ") or stripped == "---":
                break
            selected.append(line)
    return "\n".join(selected)


# ---------------------------------------------------------------------------
# 1. Radar Ingestion (`tools/radar/scanner_rules.py` & `RadarScanner`)
# ---------------------------------------------------------------------------


class TestRadarShapeClonesIngestion:
    def test_scan_shape_clones_direct_emits_expected_and_filters_controls(
        self, tmp_path: Path
    ) -> None:
        assert hasattr(scanner_rules, "scan_shape_clones"), (
            "tools/radar/scanner_rules.py must expose scan_shape_clones(target_dir, file_paths, findings)"
        )
        _seed_ts_shape_repo(tmp_path)

        findings: List[LedgerItem] = []
        scanner_rules.scan_shape_clones(tmp_path / "src", None, findings)

        rule_ids = {item.rule_id for item in findings}
        assert "RULE-TS-ZOD-INTERFACE-DUP" in rule_ids
        assert "RULE-TS-SIBLING-TYPE" in rule_ids

        emitted_symbols = {item.symbol for item in findings if item.symbol}
        emitted_files = {item.file_path for item in findings}
        assert "BranchRef" not in emitted_symbols
        assert "DepartmentRef" not in emitted_symbols
        assert not any("catalog-refs.ts" in fp for fp in emitted_files)
        assert "InboundWebhookV1" not in emitted_symbols
        assert "InboundWebhookV2" not in emitted_symbols
        assert not any("webhook-wire.ts" in fp for fp in emitted_files)

    def test_radar_scanner_scan_core_ingests_shape_clones(self, tmp_path: Path) -> None:
        _seed_ts_shape_repo(tmp_path)
        findings = RadarScanner(tmp_path).scan_core()

        shape_items = [item for item in findings if item.rule_id in SHAPE_CLONE_RULE_IDS]
        rule_ids = {item.rule_id for item in shape_items}
        assert "RULE-TS-ZOD-INTERFACE-DUP" in rule_ids
        assert "RULE-TS-SIBLING-TYPE" in rule_ids

        # Negative controls must remain absent from shape-clone findings
        shape_files = {item.file_path for item in shape_items}
        assert not any("catalog-refs.ts" in fp for fp in shape_files)
        assert not any("webhook-wire.ts" in fp for fp in shape_files)


# ---------------------------------------------------------------------------
# 2. Radar Ticket Export Metric Targets (`tools/radar/cli_export.py`)
# ---------------------------------------------------------------------------


class TestRadarShapeCloneMetricTargets:
    @pytest.mark.parametrize("rule_id", SHAPE_CLONE_RULE_IDS)
    def test_derive_metric_targets_maps_shape_clone_rules_to_shape_clones_zero(
        self, rule_id: str
    ) -> None:
        item = SimpleNamespace(rule_id=rule_id, details={"score": 0.85})
        assert cli_export._derive_metric_targets(item) == {"shape_clones": 0}

    def test_derive_metric_targets_preserves_generic_ts_and_dryer_routing(self) -> None:
        ts_item = SimpleNamespace(rule_id="RULE-TS-EXPLICIT-ANY", details={"penalty": -20})
        assert cli_export._derive_metric_targets(ts_item) == {"type_score": 90}

        dryer_item = SimpleNamespace(rule_id="RULE-AST-DUPLICATE", details={"score": 0.91})
        assert cli_export._derive_metric_targets(dryer_item) == {"dryer_clones": 0}


# ---------------------------------------------------------------------------
# 3. TypeScript Profile Prose Demotion (`profiles/typescript/`)
# ---------------------------------------------------------------------------


class TestTypeScriptProfileProseDemotion:
    @pytest.mark.parametrize(
        "rel_path,is_overlay",
        [
            ("profiles/typescript/PLAYBOOK.md", False),
            ("profiles/typescript/agents/coder.md", True),
            ("profiles/typescript/agents/surgeon.md", True),
            ("profiles/typescript/agents/examiner.md", True),
        ],
    )
    def test_profile_docs_pointer_to_shape_clone_gate_and_escape_hatch(
        self, rel_path: str, is_overlay: bool
    ) -> None:
        text = (ROOT_DIR / rel_path).read_text(encoding="utf-8")
        lines = text.splitlines()
        if is_overlay:
            assert len(lines) <= PROFILE_OVERLAY_MAX_LINES, (
                f"{rel_path} exceeds <= {PROFILE_OVERLAY_MAX_LINES} line budget ({len(lines)})"
            )

        assert (
            "Shape Clone Gate" in text
            or "gate.py" in text
            or "RULE-TS-" in text
        ) and (
            "Shape Clone Gate" in text or "gate.py" in text
        ), f"{rel_path} must point to deterministic Shape Clone Gate / gate.py enforcement"
        assert "edge-allow: sibling-shape" in text, (
            f"{rel_path} must document the `// edge-allow: sibling-shape` escape hatch"
        )

    def test_examiner_overlay_audits_edge_allow_sibling_shape_suppressions(self) -> None:
        rel_path = "profiles/typescript/agents/examiner.md"
        text = (ROOT_DIR / rel_path).read_text(encoding="utf-8")
        matching_lines = [
            ln.lower() for ln in text.splitlines() if "edge-allow: sibling-shape" in ln
        ]
        assert matching_lines, f"{rel_path} must mention `edge-allow: sibling-shape`"
        assert any(
            any(verb in ln for verb in ("audit", "verify", "check", "reject", "scrutin", "review"))
            for ln in matching_lines
        ), f"{rel_path} must instruct examiner to audit `edge-allow: sibling-shape` suppressions"


# ---------------------------------------------------------------------------
# 4. Skill Documentation (`skills/edge-audit/SKILL.md`)
# ---------------------------------------------------------------------------


class TestEdgeAuditSkillClonesDoc:
    def test_clones_section_documents_shape_engine_toon_and_escape_hatch(self) -> None:
        skill_text = (ROOT_DIR / "skills/edge-audit/SKILL.md").read_text(encoding="utf-8")
        section = _extract_clones_skill_section(skill_text)
        section_low = section.lower()

        assert section, "Could not locate `--track clones` section in skills/edge-audit/SKILL.md"
        assert "shape" in section_low, "Clones section must document TypeScript AST Shape clone scanning"
        assert "zod" in section_low, "Clones section must mention Zod schema clone / Zod-vs-Interface detection"
        assert "props" in section_low, "Clones section must mention UI `*Props` clone detection"
        assert "micro" in section_low, "Clones section must mention Micro-Helper clone detection"
        assert "--format toon" in section_low, "Clones section must document `--track clones --format toon`"
        assert "edge-allow: sibling-shape" in section, (
            "Clones section must document the `// edge-allow: sibling-shape` escape hatch"
        )
