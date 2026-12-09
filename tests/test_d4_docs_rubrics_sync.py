"""RED contract tests for Slice D4:
- D4.1: `docs/brigade/DOMAIN.md` Mermaid stateDiagram-v2 includes all live FSM transitions.
- D4.2: `docs/orchestration/DOMAIN.md` documents role-scoped Brigade CLI ownership and the
  Swarm narrator/monitor daemon ban while maintaining zero ontology errors/warnings.
- D4.3: `agents/spec-writer.md` replaces legacy `model: "flash"` with unified `swarm` /
  active-tier SSOT (`station_models.json` or Neon SSOT) within the `<= 60`-line budget.
- D4.4: `skills/edge-orchestrator/SKILL.md` removes legacy `--model flash`, `varsayılan: flash`,
  `invoke_subagent`, and `send_message`, aligning on `post_message` board reuse and
  Neon/Hydrogen SSOT (`station_models.json`).
"""

import re
import sys
from pathlib import Path
from typing import List, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools.distill.state import check_line_budget
from tools.drift.scanner import validate_ontology


def _read_repo_text(rel_path: str) -> str:
    target = ROOT_DIR / rel_path
    assert target.is_file(), f"Expected file does not exist: {target}"
    return target.read_text(encoding="utf-8-sig")


def _extract_state_diagram_block(markdown_text: str) -> str:
    blocks = re.findall(r"```mermaid\s*(.*?)```", markdown_text, flags=re.DOTALL)
    for block in blocks:
        if "stateDiagram-v2" in block:
            return block
    return ""


def test_d4_brigade_domain_md_mermaid_includes_all_live_fsm_transitions() -> None:
    text = _read_repo_text("docs/brigade/DOMAIN.md")
    diagram = _extract_state_diagram_block(text)
    assert diagram, "docs/brigade/DOMAIN.md must contain a ```mermaid stateDiagram-v2 block"

    required_transitions: Tuple[Tuple[str, str], ...] = (
        ("TRIAGE", "SURGERY"),
        ("RED_TEST", "SURGERY"),
        ("SURGERY", "VERIFY"),
        ("VERIFY", "GATE"),
        ("GATE", "QA"),
        ("GATE", "REVIEW"),
        ("QA", "REVIEW"),
        ("QA", "POLISH"),
        ("REVIEW", "POLISH"),
        ("REVIEW", "STAGING"),
        ("POLISH", "GATE"),
        ("STAGING", "COMPLETED"),
        ("STAGING", "AWAITING_MERGE"),
    )

    missing: List[str] = []
    for src, dst in required_transitions:
        pattern = rf"\b{re.escape(src)}\s*-->\s*{re.escape(dst)}\b"
        if not re.search(pattern, diagram):
            missing.append(f"{src} --> {dst}")

    assert missing == [], (
        f"docs/brigade/DOMAIN.md Mermaid stateDiagram-v2 is missing live transitions: {missing}"
    )


def test_d4_orchestration_domain_md_documents_cli_ownership_and_swarm_daemon_ban() -> None:
    text = _read_repo_text("docs/orchestration/DOMAIN.md")
    low = text.lower()

    has_cli_ownership = (
        "cli" in low
        and ("ownership" in low or "subcommand" in low or "role-scoped" in low)
        and ("brigade" in low or "lifecycle" in low or "station" in low)
    )
    assert has_cli_ownership, (
        "docs/orchestration/DOMAIN.md must document role-scoped Brigade CLI ownership enforcement"
    )

    assert "narrator" in low, "docs/orchestration/DOMAIN.md must document the Swarm narrator daemon ban"
    assert "monitor" in low, "docs/orchestration/DOMAIN.md must document the Swarm monitor daemon ban"
    has_ban_language = any(
        token in low for token in ("ban", "forbid", "prohibit", "block", "prevent", "disallow")
    )
    assert has_ban_language, (
        "docs/orchestration/DOMAIN.md must explicitly state that persistent narrator/monitor daemons are banned/blocked"
    )


def test_d4_repo_ontology_validation_zero_errors_and_zero_warnings() -> None:
    report = validate_ontology(ROOT_DIR)
    assert not report.skipped, "validate_ontology must not skip repository root"
    assert not report.has_errors, f"Ontology validation reported errors: {report.issues}"
    assert report.issues == [], f"Ontology validation reported issues/warnings: {report.issues}"


def test_d4_spec_writer_rubric_ssot_model_alignment_and_line_budget() -> None:
    spec_writer_path = ROOT_DIR / "agents" / "spec-writer.md"
    text = _read_repo_text("agents/spec-writer.md")
    low = text.lower()

    assert 'model: "flash"' not in text, "agents/spec-writer.md must remove legacy model: \"flash\" default"
    assert "model: 'flash'" not in text, "agents/spec-writer.md must remove legacy model: 'flash' default"
    assert "swarm" in low, "agents/spec-writer.md must reference unified swarm dispatch"
    assert "station_models.json" in text or "neon" in low, (
        "agents/spec-writer.md must reference active-tier SSOT (station_models.json or Neon SSOT)"
    )

    ok, line_count, limit = check_line_budget(spec_writer_path, max_lines=60)
    assert ok is True, f"agents/spec-writer.md exceeded {limit}-line budget ({line_count} lines)"
    assert line_count <= 60


def test_d4_orchestrator_skill_unified_swarm_post_message_and_ssot_alignment() -> None:
    text = _read_repo_text("skills/edge-orchestrator/SKILL.md")
    low = text.lower()

    assert "--model flash" not in text, "skills/edge-orchestrator/SKILL.md must remove legacy --model flash"
    assert "varsayılan: flash" not in low, "skills/edge-orchestrator/SKILL.md must remove legacy varsayılan: flash"
    assert "invoke_subagent" not in text, "skills/edge-orchestrator/SKILL.md must remove legacy invoke_subagent"
    assert "send_message" not in text, "skills/edge-orchestrator/SKILL.md must remove legacy send_message"

    assert "post_message" in text, "skills/edge-orchestrator/SKILL.md must document post_message board reuse"
    assert "station_models.json" in text, "skills/edge-orchestrator/SKILL.md must reference station_models.json SSOT"
    assert "neon" in low and "hydrogen" in low, (
        "skills/edge-orchestrator/SKILL.md must document Neon/Hydrogen SSOT models"
    )
