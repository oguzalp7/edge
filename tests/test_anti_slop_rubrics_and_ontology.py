"""
Hermetic RED TDD contract tests for Slice 3 (#18 — Parent Spec #15:
Visual-First 30-60s Spec Rubrics, Artifact Approval Gate & Ontology Sync).

Covers all 3 Slice 3 acceptance criteria without contradicting existing preserved
contracts in `test_d4_docs_rubrics_sync.py`, `test_tracker_docs_ontology.py`,
`test_context_system.py`, `test_navigation.py`, and `test_brigade.py`:
1. Approval Gate & Anti-Slop Density Budgets (`agents/spec-writer.md <= 60L`,
   `agents/spec-critic.md <= 60L`, `skills/edge-{orchestrator,ship,technical-writing}/SKILL.md`).
2. Station Prompts Alignment (`tools/brigade/station_prompts_plan.py`,
   `tools/brigade/station_prompts_review.py`).
3. Ontology & Living Deeds (`CONTEXT.md` registering `artifact-approval-gate`,
   `human-first-pr-briefing`, `omit-empty-artifacts` with AST-verified symbols;
   `docs/{orchestration,brigade,delivery,drift}/DOMAIN.md` 100% code-free with
   `validate_ontology` reporting 0 errors / 0 warnings).
"""

import ast
import re
import sys
from pathlib import Path
from typing import Dict, Set, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools.brigade.models import Ticket
from tools.brigade.station_prompts_plan import build_spec_writer_prompt
from tools.brigade.station_prompts_review import build_examiner_prompt
from tools.distill.state import check_line_budget
from tools.drift.models import parse_canonical_domain_doc, parse_context_glossary
from tools.drift.scanner import validate_ontology


def _read_utf8(rel_path: str) -> str:
    target = ROOT_DIR / rel_path
    assert target.is_file(), f"Expected file does not exist: {target}"
    return target.read_text(encoding="utf-8-sig")


def _extract_glossary_rows(context_text: str) -> Dict[str, Tuple[str, str]]:
    rows: Dict[str, Tuple[str, str]] = {}
    in_glossary = False
    for line in context_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("## "):
            in_glossary = "Closed Concept Glossary" in stripped
            continue
        if not in_glossary or not stripped.startswith("|"):
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if len(cells) < 3 or cells[0].startswith("---") or cells[0].lower() == "concept":
            continue
        concept = cells[0].strip("`").strip()
        if concept:
            rows[concept] = (cells[1], cells[2])
    return rows


def _ast_defined_symbols(py_path: Path) -> Set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    names: Set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(node.name)
        elif isinstance(node, ast.ClassDef):
            names.add(node.name)
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    names.add(f"{node.name}.{child.name}")
                    names.add(child.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def _sample_ticket() -> Ticket:
    return Ticket(
        ticket_id="TICK-FEAT-SAMPLE",
        track="feature",
        domain="delivery",
        rule_id="SLICE-SAMPLE",
        severity="NORMAL",
        target_file="tools/brigade/ship/render_sections.py",
        line_number=1,
        fingerprint="fp-sample",
        description="Sample feature slice",
        suggested_fix="Implement sample slice",
        expected_files=["tools/brigade/ship/render_sections.py"],
    )


# =============================================================================
# 1. Approval Gate & Anti-Slop Density Budgets
# =============================================================================


class TestApprovalGateAndDensityRubrics:
    def test_spec_writer_and_spec_critic_rubrics_approval_gate_budgets_and_line_caps(self) -> None:
        for rel in ("agents/spec-writer.md", "agents/spec-critic.md"):
            ok, line_count, limit = check_line_budget(ROOT_DIR / rel, max_lines=60)
            assert ok and line_count <= 60, f"{rel} exceeded {limit}-line budget ({line_count} lines)"

        sw = _read_utf8("agents/spec-writer.md")
        sw_low = sw.lower()
        assert "requestfeedback: true" in sw_low, "agents/spec-writer.md must mandate RequestFeedback: true gate"
        assert "p2p" in sw_low or "<->" in sw_low, "agents/spec-writer.md must mandate silent spec_writer <-> spec_critic P2P loop"
        assert "<details>" in sw_low and "audit" in sw_low, "agents/spec-writer.md must mandate embedded <details> Critic Audit"
        assert ".edge/specs/" in sw and any(tok in sw_low for tok in ("zero", "never", "no ", "forbid")), (
            "agents/spec-writer.md must forbid creating new .edge/specs/*.md files"
        )
        assert "150" in sw, "agents/spec-writer.md must enforce <= 150-line spec budget"
        assert "1,000" in sw or "1000" in sw, "agents/spec-writer.md must enforce <= 1,000-word spec budget"
        assert "25" in sw and "cell" in sw_low, "agents/spec-writer.md must enforce <= 25-word cell budget"
        assert ("file-tree" in sw_low or "file tree" in sw_low) and "mermaid" in sw_low, (
            "agents/spec-writer.md must require File-Tree and Mermaid visuals"
        )
        assert "erdiagram" in sw_low and "fk" in sw_low, (
            "agents/spec-writer.md must specify conditional erDiagram ERD-Diff with FK blast radius (DB only)"
        )
        assert "lavish" in sw_low and ("ui" in sw_low and ("only" in sw_low or "if ui" in sw_low)), (
            "agents/spec-writer.md must specify conditional Lavish UI gate (UI only)"
        )
        assert "spec" in sw_low and "ticket" in sw_low, (
            "agents/spec-writer.md must reference GitHub spec + ticket creation after approval"
        )

        sc = _read_utf8("agents/spec-critic.md")
        sc_low = sc.lower()
        assert "p2p" in sc_low or "<->" in sc_low, "agents/spec-critic.md must document silent P2P loop with spec_writer"
        assert "<details>" in sc_low and "artifact" in sc_low, (
            "agents/spec-critic.md must mandate single Brain Artifact <details> Critic Audit embedding"
        )
        assert ".edge/specs/" in sc and any(tok in sc_low for tok in ("zero", "never", "no ", "forbid", ".edge/cache/critiques")), (
            "agents/spec-critic.md must forbid polluting .edge/specs/ with sibling critique files"
        )
        assert "swarm" in sc_low and "neon" in sc_low, (
            "agents/spec-critic.md must document native Swarm default with Gemini 4 Neon (Claude optional override)"
        )
        assert "claude" in sc_low and "optional" in sc_low, (
            "agents/spec-critic.md must mark Claude as optional override only"
        )

    def test_technical_writing_skill_enforces_visual_first_density_budgets_and_conditional_rules(
        self,
    ) -> None:
        tw = _read_utf8("skills/edge-technical-writing/SKILL.md")
        tw_lines = tw.splitlines()
        assert len(tw_lines) < 120, f"skills/edge-technical-writing/SKILL.md must stay < 120 lines (got {len(tw_lines)})"

        tw_low = tw.lower()
        assert "150" in tw, "edge-technical-writing must enforce <= 150-line spec budget"
        assert "1,000" in tw or "1000" in tw, "edge-technical-writing must enforce <= 1,000-word spec budget"
        assert "25" in tw and "cell" in tw_low, "edge-technical-writing must enforce <= 25-word cell budget"
        assert ("file-tree" in tw_low or "file tree" in tw_low) and "mermaid" in tw_low, (
            "edge-technical-writing must mandate File-Tree and Mermaid visuals"
        )
        assert "erdiagram" in tw_low and "fk" in tw_low, (
            "edge-technical-writing must document conditional erDiagram with FK blast radius (DB only)"
        )
        assert "lavish" in tw_low and "ui" in tw_low, (
            "edge-technical-writing must document conditional Lavish UI rule (UI only)"
        )
        assert "requestfeedback: true" in tw_low or ("<details>" in tw_low and "artifact" in tw_low), (
            "edge-technical-writing must document the single Brain Artifact / approval gate workflow"
        )

    def test_orchestrator_skill_enforces_single_artifact_p2p_approval_gate_and_gh_fallback(
        self,
    ) -> None:
        orch = _read_utf8("skills/edge-orchestrator/SKILL.md")
        orch_low = orch.lower()
        assert "requestfeedback: true" in orch_low, (
            "skills/edge-orchestrator/SKILL.md must mandate RequestFeedback: true approval gate"
        )
        assert ("<details>" in orch_low and ("artifact" in orch_low or "critic" in orch_low)), (
            "skills/edge-orchestrator/SKILL.md must mandate single Brain Artifact with embedded <details> Critic Audit"
        )
        assert "spec_writer" in orch_low and "spec_critic" in orch_low and ("p2p" in orch_low or "<->" in orch_low), (
            "skills/edge-orchestrator/SKILL.md must document silent spec_writer <-> spec_critic P2P loop"
        )
        assert ".edge/specs/" in orch and any(tok in orch_low for tok in ("zero", "sıfır", "never", "asla", "yasak", "no ")), (
            "skills/edge-orchestrator/SKILL.md must forbid creating new .edge/specs/*.md files"
        )
        assert "gh-axi" in orch and "github-mcp-server" in orch, (
            "skills/edge-orchestrator/SKILL.md must document gh-axi -> gh -> github-mcp-server fallback"
        )

    def test_ship_skill_documents_anti_slop_briefing_numstat_zero_disk_dedup_and_ac_evidence(
        self,
    ) -> None:
        ship = _read_utf8("skills/edge-ship/SKILL.md")
        ship_low = ship.lower()
        assert "### 1-minute briefing" in ship_low and "8" in ship, (
            "skills/edge-ship/SKILL.md must document <= 8-line ### 1-Minute Briefing"
        )
        assert "numstat" in ship_low and "prod" in ship_low and "test" in ship_low and "docs" in ship_low, (
            "skills/edge-ship/SKILL.md must document Prod/Test/Docs numstat split"
        )
        assert ("anchor-only" in ship_low or "zero-disk" in ship_low) and ("trailer" in ship_low or "brigade.json" in ship_low), (
            "skills/edge-ship/SKILL.md must document anchor-only / zero-disk Tier 2 discovery"
        )
        assert "dedup" in ship_low or ("included specs & realization" in ship_low and "compact" in ship_low), (
            "skills/edge-ship/SKILL.md must document deduplicated spec lists and compact #N evidence refs"
        )
        assert "unverified — check diff" in ship_low or ("120" in ship and "concrete" in ship_low), (
            "skills/edge-ship/SKILL.md must document concrete AC evidence and <= 120-char cell caps"
        )


# =============================================================================
# 2. Station Prompts Alignment (`station_prompts_{plan,review}.py`)
# =============================================================================


class TestStationPromptsAlignment:
    def test_station_prompts_plan_enforces_p2p_approval_gate_density_conditional_visuals_and_gh_fallback(
        self,
    ) -> None:
        prompt = build_spec_writer_prompt(_sample_ticket(), "Add visual billing analytics", repo_path=None)
        low = prompt.lower()

        assert "requestfeedback: true" in low, "build_spec_writer_prompt must enforce RequestFeedback: true gate"
        assert ("p2p" in low or "<->" in low) and "<details>" in low, (
            "build_spec_writer_prompt must mandate silent P2P single-artifact <details> Critic Audit loop"
        )
        assert ".edge/specs/" in prompt and any(tok in low for tok in ("zero", "never", "no ", "forbid")), (
            "build_spec_writer_prompt must forbid writing new .edge/specs/*.md files"
        )
        assert "150" in prompt and ("1,000" in prompt or "1000" in prompt), (
            "build_spec_writer_prompt must enforce <= 150 lines / <= 1,000 words density budgets"
        )
        assert ("file-tree" in low or "file tree" in low) and "mermaid" in low, (
            "build_spec_writer_prompt must require File-Tree and Mermaid visuals"
        )
        assert "erdiagram" in low and "fk" in low, (
            "build_spec_writer_prompt must document conditional erDiagram with FK blast radius (DB only)"
        )
        assert "lavish" in low and "ui" in low, (
            "build_spec_writer_prompt must document conditional Lavish UI gate (UI only)"
        )
        assert "gh-axi" in prompt and "github-mcp-server" in prompt, (
            "build_spec_writer_prompt must note gh-axi -> gh -> github-mcp-server fallback"
        )

    def test_station_prompts_review_prioritizes_brain_artifact_and_cache_and_checks_anti_slop(
        self,
    ) -> None:
        prompt = build_examiner_prompt(_sample_ticket(), "main", repo_path=None)
        low = prompt.lower()

        assert ".edge/cache/issues/" in prompt, (
            "build_examiner_prompt must reference .edge/cache/issues/ as primary tracker spec source"
        )
        assert "brain artifact" in low or "artifact" in low, (
            "build_examiner_prompt must reference Brain Artifact spec source"
        )
        if ".edge/specs/" in prompt:
            assert prompt.index(".edge/cache/issues/") < prompt.index(".edge/specs/"), (
                "build_examiner_prompt must prioritize .edge/cache/issues/ ahead of legacy .edge/specs/"
            )
        assert any(tok in low for tok in ("anti-slop", "omit-empty", "1-minute briefing")), (
            "build_examiner_prompt must include anti-slop / omit-empty PR hygiene verification"
        )


# =============================================================================
# 3. Ontology & Living Deeds (`CONTEXT.md`, `docs/*/DOMAIN.md`)
# =============================================================================


class TestOntologyAndLivingDeedsSync:
    def test_context_md_registers_slice3_concepts_with_ast_verified_symbols(self) -> None:
        context_text = _read_utf8("CONTEXT.md")
        _, context_concepts = parse_context_glossary(context_text)
        glossary_rows = _extract_glossary_rows(context_text)

        required_concepts = {
            "artifact-approval-gate": ("spec_critic.py", "station_dispatch.py", "station_prompts_plan.py"),
            "human-first-pr-briefing": ("tools/brigade/ship/", "ship_prep.py", "ship_tracker.py"),
            "omit-empty-artifacts": ("flight_recorder.py", "diff_checks.py"),
        }

        for concept, expected_file_hints in required_concepts.items():
            assert concept in context_concepts, f"CONTEXT.md missing Closed Concept Glossary entry '{concept}'"
            assert concept in glossary_rows, f"CONTEXT.md missing glossary table row for '{concept}'"
            symbol_col, meaning = glossary_rows[concept]
            assert meaning.strip(), f"Empty meaning for glossary concept '{concept}'"

            cited_files = re.findall(r"tools/[a-zA-Z0-9_/]+\.py", symbol_col)
            assert cited_files, f"Glossary row '{concept}' must cite real tools/.../*.py file path(s): {symbol_col!r}"

            if concept == "omit-empty-artifacts":
                assert any("flight_recorder.py" in f for f in cited_files) and any(
                    "diff_checks.py" in f for f in cited_files
                ), f"'omit-empty-artifacts' must cite both flight_recorder.py and diff_checks.py, got {cited_files}"
            else:
                assert any(
                    any(hint in f for hint in expected_file_hints) for f in cited_files
                ), f"Glossary row '{concept}' must cite files matching {expected_file_hints}, got {cited_files}"

            defined_pool: Set[str] = set()
            for rel_file in cited_files:
                py_path = ROOT_DIR / rel_file
                assert py_path.is_file(), f"Glossary row '{concept}' cites nonexistent file '{rel_file}'"
                defined_pool.update(_ast_defined_symbols(py_path))

            backticked = re.findall(r"`([^`]+)`", symbol_col)
            cited_symbols = [tok for tok in backticked if not tok.startswith("tools/")]
            assert cited_symbols, f"Glossary row '{concept}' must cite at least one real symbol: {symbol_col!r}"
            for sym in cited_symbols:
                assert sym in defined_pool, (
                    f"Glossary row '{concept}' cites symbol '{sym}' not found in AST of {cited_files}"
                )

    def test_domain_deeds_adopt_slice3_concepts_invariants_and_pass_zero_error_ontology_validation(
        self,
    ) -> None:
        report = validate_ontology(ROOT_DIR)
        assert not report.skipped, "Repo ontology validation must not be skipped"
        assert not report.has_errors, f"Ontology validation failed with errors: {report.issues}"
        assert report.issues == [], (
            f"Expected 0 ontology errors and 0 warnings (0 CODE_LEAK_IN_DOMAIN_DOC / 0 GLOB_MISMATCH), "
            f"got: {report.issues}"
        )

        expected_domain_concepts = {
            "orchestration": "artifact-approval-gate",
            "delivery": "human-first-pr-briefing",
            "brigade": "omit-empty-artifacts",
            "drift": "omit-empty-artifacts",
        }

        for domain, concept in expected_domain_concepts.items():
            rel = f"docs/{domain}/DOMAIN.md"
            text = _read_utf8(rel)
            parsed = parse_canonical_domain_doc(text, doc_path=rel, fallback_domain=domain)
            assert concept in parsed.concepts, f"{rel} missing concept '{concept}' in - **Concepts:** header"
            assert parsed.tracked_paths == [], f"{rel} must not declare - **Paths:**"
            assert parsed.enforced_by == [], f"{rel} must not declare *Enforced by:*"
            assert ".edge/" not in text, f"{rel} must stay 100% code-free (leaked .edge/ path)"
            assert ".py" not in text, f"{rel} must stay 100% code-free (leaked .py path)"

        orch_low = _read_utf8("docs/orchestration/DOMAIN.md").lower()
        assert "artifact" in orch_low and "approval" in orch_low, (
            "docs/orchestration/DOMAIN.md must capture the single-artifact approval gate invariant/pattern"
        )

        delivery_low = _read_utf8("docs/delivery/DOMAIN.md").lower()
        assert ("anchor" in delivery_low or "dedup" in delivery_low or "numstat" in delivery_low) and "briefing" in delivery_low, (
            "docs/delivery/DOMAIN.md must capture the human-first briefing & anchor-only PR hygiene invariant"
        )

        brigade_low = _read_utf8("docs/brigade/DOMAIN.md").lower()
        assert "omit" in brigade_low or ("empty" in brigade_low and "learning" in brigade_low), (
            "docs/brigade/DOMAIN.md must capture the omit-empty learnings invariant"
        )

        drift_low = _read_utf8("docs/drift/DOMAIN.md").lower()
        assert ("omit" in drift_low or "clean" in drift_low) and ("detail" in drift_low or "empty" in drift_low), (
            "docs/drift/DOMAIN.md must capture the omit-empty clean drift report invariant"
        )
