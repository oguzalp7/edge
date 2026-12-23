"""Hermetic RED/contract test suite for Slice 1 (#50, Parent Spec #49):
rules/AGENTS.md lossless unslop ceiling (<= 55 lines, <= 3,400 chars),
universal invariant preservation (§0–§4), and role-accurate relocation into
agents/{coder,surgeon,seam-architect,qa-engineer,spec-writer}.md (all <= 60 lines).
"""

from pathlib import Path
import re

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
RULES_AGENTS_PATH = REPO_ROOT / "rules" / "AGENTS.md"

RULES_AGENTS_MAX_LINES = 55
RULES_AGENTS_MAX_CHARS = 3400
AGENT_RUBRIC_MAX_LINES = 60


def _read_utf8(rel_path: str) -> str:
    target = REPO_ROOT / rel_path
    assert target.is_file(), f"Required file missing: {rel_path}"
    return target.read_text(encoding="utf-8")


# ============================================================================
# AC-1.1: Unified Hard Ceiling on always-on rules/AGENTS.md
# ============================================================================


def test_ac1_1_rules_agents_md_line_and_char_ceiling() -> None:
    text = _read_utf8("rules/AGENTS.md")
    lines = text.splitlines()
    assert len(lines) <= RULES_AGENTS_MAX_LINES, (
        f"rules/AGENTS.md exceeds line ceiling: {len(lines)} lines (max {RULES_AGENTS_MAX_LINES})"
    )
    assert len(text) <= RULES_AGENTS_MAX_CHARS, (
        f"rules/AGENTS.md exceeds char ceiling: {len(text)} chars (max {RULES_AGENTS_MAX_CHARS})"
    )


def test_ac1_1_rules_agents_md_preserves_universal_invariants_and_test_tokens() -> None:
    text = _read_utf8("rules/AGENTS.md")
    low = text.lower()

    # Portability negatives
    assert "oguz" not in low
    assert "file:///" not in low
    assert "Ubuntu-24.04" not in text
    assert "istisnasiz" not in low.replace("\u0307", "").replace("ı", "i")
    assert "<domain>-playbook.md" not in text

    # §0 Cross-OS Runtime Doctrine
    assert "windows" in low and "macos" in low and "linux" in low
    assert "machine.json" in text

    # §0.1 Worktree section delimited by \n--- or \n## (test_worktree_git.py compatibility)
    sec01_match = re.search(r"##\s+.*?0\.1\b(.*?)(?=\n---|\n##\s)", text, re.DOTALL)
    assert sec01_match is not None, "Missing Rule 0.1 section in rules/AGENTS.md"
    sec01 = sec01_match.group(1).lower()
    assert "<repo-root>" in text and "<worktree-path>" in text
    assert "git worktree" in sec01
    assert "workspace" in sec01 and "share" in sec01
    assert any(tok in sec01 for tok in ("fallback", "yedek", "alternatif"))
    assert any(tok in sec01 for tok in ("prune", "cleanup", "temiz", "iade", "abort"))

    # §1 Tracker, GitHub & Browser tokens
    for tok in (
        "tools/tracker/",
        ".edge/issues/",
        "gh-axi",
        "EDGE_TRACKER=local",
        "tasks-axi",
        "frontier-axi",
    ):
        assert tok in text, f"rules/AGENTS.md dropped required §1 token: {tok}"
    assert "soft-deprecated" in low or "soft deprecated" in low

    # §1C Visual QA subsection delimited by \n--- or \n## (test_native_critic_and_qa.py compatibility)
    sec1c_match = re.search(r"###\s+.*?C\.(.*?)(?=\n---|\n##\s)", text, re.DOTALL)
    assert sec1c_match is not None, "Missing ### ... C. subsection in rules/AGENTS.md"
    sec1c = sec1c_match.group(1).lower()
    assert "browser" in sec1c
    assert "chrome-devtools-mcp" in sec1c
    assert "chrome-devtools-axi" in sec1c or "chrome-dev-tools-axi" in sec1c
    assert "linux/wsl ortamında" not in sec1c

    # §2 Standards & Grilling (must never be dropped during condensation)
    for tok in ("coding_standards.md", ".agents/rules/", "CONTEXT.md", "/grill-me", "/grill-with-docs"):
        assert tok in text, f"rules/AGENTS.md dropped required §2 token: {tok}"

    # §3 Playbook Routing: all 6 relative links + .edge/stations/
    for rel_link in (
        "rules/context-system.md",
        "rules/refactor.md",
        "rules/feature.md",
        "rules/playbooks/pause-safely.md",
        "rules/playbooks/session-pickup.md",
        "rules/playbooks/swarm-vs-brigade.md",
    ):
        assert rel_link in text, f"rules/AGENTS.md missing playbook link: {rel_link}"
        assert (REPO_ROOT / rel_link).is_file(), f"Linked playbook missing on disk: {rel_link}"
    assert ".edge/stations/" in text

    # §4 Suggested Skills Protocol (sole repo-wide rule governing frontmatter suggested_skills)
    assert "suggested_skills" in text, "rules/AGENTS.md dropped §4 suggested_skills protocol"
    assert "SKILL.md" in text, "rules/AGENTS.md dropped §4 SKILL.md read requirement"


# ============================================================================
# AC-1.2: Role-Accurate Lossless Relocation & [INV-ORCH-CLI-OWNERSHIP] Hygiene
# ============================================================================


@pytest.mark.parametrize(
    "rel_path",
    (
        "agents/coder.md",
        "agents/surgeon.md",
        "agents/seam-architect.md",
    ),
)
def test_ac1_2_worker_rubrics_relocate_zero_touch_worktree_without_coordinator_cli(
    rel_path: str,
) -> None:
    text = _read_utf8(rel_path)
    lines = text.splitlines()
    low = text.lower()

    assert len(lines) <= AGENT_RUBRIC_MAX_LINES, (
        f"{rel_path} exceeds <= {AGENT_RUBRIC_MAX_LINES} line budget: {len(lines)} lines"
    )
    assert "<repo-root>" in text, f"{rel_path} must prohibit direct edits in <repo-root>"
    assert "<worktree-path>" in text, f"{rel_path} must require edits/tests inside <worktree-path>"
    assert "git worktree" in low or ".edge/worktrees" in low, (
        f"{rel_path} must document native git worktree fallback (~/.edge/worktrees/...)"
    )
    assert "workspace" in low and "share" in low and "branch" in low, (
        f"{rel_path} must document Swarm workspace='share'/'branch' isolation"
    )
    assert "kill" in low, f"{rel_path} must document merge-before-kill worktree safety"

    # [INV-ORCH-CLI-OWNERSHIP]: Worker rubrics must NOT instruct Coordinator-only cleanup commands
    assert "brigade finish-slice" not in low, f"{rel_path} must not instruct worker to run brigade finish-slice"
    assert "brigade abort" not in low, f"{rel_path} must not instruct worker to run brigade abort"
    assert "--action prune" not in low and "brigade worktree" not in low, (
        f"{rel_path} must not instruct worker to run Coordinator-only brigade worktree prune"
    )


def test_ac1_2_qa_engineer_rubric_relocates_visual_parity_chain_and_fixes_wsl_wording() -> None:
    rel_path = "agents/qa-engineer.md"
    text = _read_utf8(rel_path)
    lines = text.splitlines()
    low = text.lower()

    assert len(lines) <= AGENT_RUBRIC_MAX_LINES, (
        f"{rel_path} exceeds <= {AGENT_RUBRIC_MAX_LINES} line budget: {len(lines)} lines"
    )
    assert "chrome-devtools-axi" in low or "chrome-dev-tools-axi" in low, (
        f"{rel_path} must include chrome-devtools-axi / chrome-dev-tools-axi primary parity tool"
    )
    assert "chrome-devtools-mcp" in low, f"{rel_path} must include chrome-devtools-mcp fallback"
    for tool_tok in ("evaluate_script", "take_screenshot", "navigate_page"):
        assert tool_tok in text, f"{rel_path} missing chrome-devtools-mcp tool token: {tool_tok}"
    assert "browser" in low, f"{rel_path} must include built-in browser subagent fallback"
    assert "diff_image" in low and "fiber" in low, (
        f"{rel_path} must document diff_image and Fiber visual parity inspection"
    )
    assert "wsl shell command" not in low, (
        f"{rel_path} still contains stale 'WSL shell command' wording (must be cross-OS run_command)"
    )


def test_ac1_2_spec_writer_rubric_relocates_tracker_github_fallback_and_labels() -> None:
    rel_path = "agents/spec-writer.md"
    text = _read_utf8(rel_path)
    lines = text.splitlines()
    low = text.lower()

    assert len(lines) <= AGENT_RUBRIC_MAX_LINES, (
        f"{rel_path} exceeds <= {AGENT_RUBRIC_MAX_LINES} line budget: {len(lines)} lines"
    )
    assert "gh-axi" in text, f"{rel_path} must document gh-axi primary CLI"
    assert re.search(r"(?<![A-Za-z0-9_-])gh(?![A-Za-z0-9_-])", text), (
        f"{rel_path} must document standalone gh CLI fallback"
    )
    assert "github-mcp-server" in text, f"{rel_path} must document github-mcp-server fallback"
    assert "--offline" in text or "EDGE_TRACKER=local" in text, (
        f"{rel_path} must document --offline / EDGE_TRACKER=local local tracker mode"
    )
    assert ".edge/issues/" in text, f"{rel_path} must document .edge/issues/ local issue store"
    assert "fail-fast" in low and re.search(r"exit(?:\s+code)?\s+`?2`?", low), (
        f"{rel_path} must document fail-fast exit 2 on remote auth/network error"
    )
    for label in ("status:ready", "status:in-progress", "status:done"):
        assert label in text, f"{rel_path} missing child slice lifecycle label: {label}"
    assert "tasks-axi" in text and "frontier-axi" in text, (
        f"{rel_path} must document soft-deprecation of legacy tasks-axi and frontier-axi"
    )
    assert "soft-deprecat" in low or "soft deprecat" in low, (
        f"{rel_path} must explicitly mark tasks-axi/frontier-axi as soft-deprecated"
    )


# ============================================================================
# AC-1.3: Global Rubric Line-Budget & Zero Legacy UI Stack Leaks
# ============================================================================


def test_ac1_3_all_agent_rubrics_respect_line_budget_and_no_legacy_ui_leaks() -> None:
    agent_files = sorted((REPO_ROOT / "agents").glob("*.md"))
    assert agent_files, "Expected canonical agent rubric markdown files in agents/"
    for fpath in agent_files:
        text = fpath.read_text(encoding="utf-8")
        lines = text.splitlines()
        low = text.lower()
        assert len(lines) <= AGENT_RUBRIC_MAX_LINES, (
            f"{fpath.name} exceeds <= {AGENT_RUBRIC_MAX_LINES} line budget: {len(lines)} lines"
        )
        for forbidden in ("modaldialog", "radix", "shadcn", "daisyui"):
            assert forbidden not in low, f"{fpath.name} contains legacy UI stack leak: {forbidden}"
