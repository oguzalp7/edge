"""Hermetic RED/contract test suite for Slice 1 (Issue #65, Epic #64):
pstack engineering principles hub (`skills/edge-principles/SKILL.md`),
9 progressive-disclosure leaf references (`skills/edge-principles/references/*.md`),
Bounded Hillclimb playbook (`rules/playbooks/hillclimb.md`),
single refactoring SSOT upgrade (`rules/refactor.md`, forbidding `rules/playbooks/refactoring.md`),
and routing updates in `rules/AGENTS.md` and `skills/edge-orchestrator/SKILL.md`.
"""

from pathlib import Path
import re

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent

PRINCIPLES_HUB_REL = "skills/edge-principles/SKILL.md"
PRINCIPLES_HUB_MAX_LINES_EXCLUSIVE = 120
LEAF_MIN_LINES = 10

RULES_AGENTS_MAX_LINES = 55
RULES_AGENTS_MAX_CHARS = 3400

PRINCIPLE_LEAF_NAMES = (
    "explain-the-number.md",
    "subtract-and-laziness.md",
    "reader-load.md",
    "build-the-lever.md",
    "attack-the-premise.md",
    "blast-radius.md",
    "show-me-your-work.md",
    "boundary-and-behavior-tests.md",
    "migrate-then-delete.md",
)

MARKDOWN_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
WALL_CLOCK_TARGET_RE = re.compile(
    r"(?:<=?\s*30\s*(?:s\b|sec(?:ond)?s?)|under\s+30\s*(?:s\b|sec(?:ond)?s?)|30[-\s]second)",
    re.IGNORECASE,
)
LINE_REJECTION_RE = re.compile(
    r"\b(?:not|never|no|reject(?:s|ed|ing)?|avoid|ban(?:s|ned)?|forbid(?:s|den)?|"
    r"don't|do not|instead of|anti-pattern|against|guess(?:ing)?|myth|stop|replace|"
    r"yasak|değil|yerine)\b|❌",
    re.IGNORECASE,
)
HEADING_REJECTION_RE = re.compile(
    r"\b(?:anti-pattern|not|never|reject|avoid|forbid|ban|don't|do not|yasak)\b|❌",
    re.IGNORECASE,
)


def _read_utf8(rel_path: str) -> str:
    target = REPO_ROOT / rel_path
    assert target.is_file(), f"Required file missing: {rel_path}"
    return target.read_text(encoding="utf-8")


def _parse_frontmatter(text: str, rel_path: str) -> dict:
    assert text.startswith("---"), f"{rel_path} must start with YAML frontmatter delimiter '---'"
    parts = text.split("---", 2)
    assert len(parts) >= 3, f"{rel_path} has malformed YAML frontmatter"
    parsed = yaml.safe_load(parts[1])
    assert isinstance(parsed, dict), f"{rel_path} YAML frontmatter must parse to a mapping"
    return parsed


def _resolved_markdown_links(doc_rel: str, text: str) -> set[Path]:
    doc_dir = (REPO_ROOT / doc_rel).parent
    resolved: set[Path] = set()
    for raw_href in MARKDOWN_LINK_RE.findall(text):
        href = raw_href.strip().split("#", 1)[0].strip()
        if not href or href.startswith(("http://", "https://", "mailto:")):
            continue
        for candidate in ((doc_dir / href).resolve(), (REPO_ROOT / href).resolve()):
            resolved.add(candidate)
    return resolved


def _assert_links_target(doc_rel: str, text: str, target_rel: str) -> None:
    target_path = (REPO_ROOT / target_rel).resolve()
    links = _resolved_markdown_links(doc_rel, text)
    assert target_path in links or target_rel in text, (
        f"{doc_rel} must link to {target_rel}"
    )
    assert target_path.is_file(), f"Linked target missing on disk: {target_rel}"


# ============================================================================
# AC-1: Lean Principles Hub (skills/edge-principles/SKILL.md)
# ============================================================================


def test_principles_hub_frontmatter_line_budget_and_links_all_nine_leaves() -> None:
    text = _read_utf8(PRINCIPLES_HUB_REL)
    meta = _parse_frontmatter(text, PRINCIPLES_HUB_REL)

    assert meta.get("name") == "edge-principles", (
        f"{PRINCIPLES_HUB_REL} frontmatter 'name' must be 'edge-principles'"
    )
    description = meta.get("description")
    assert isinstance(description, str) and len(description.strip()) > 0, (
        f"{PRINCIPLES_HUB_REL} frontmatter must include a non-empty 'description'"
    )

    lines = text.splitlines()
    assert len(lines) < PRINCIPLES_HUB_MAX_LINES_EXCLUSIVE, (
        f"{PRINCIPLES_HUB_REL} must be strictly < {PRINCIPLES_HUB_MAX_LINES_EXCLUSIVE} lines "
        f"(got {len(lines)})"
    )

    for leaf in PRINCIPLE_LEAF_NAMES:
        leaf_rel = f"skills/edge-principles/references/{leaf}"
        _assert_links_target(PRINCIPLES_HUB_REL, text, leaf_rel)


# ============================================================================
# AC-2: All 9 Reference Leaves (skills/edge-principles/references/*.md)
# ============================================================================


@pytest.mark.parametrize("leaf_name", PRINCIPLE_LEAF_NAMES)
def test_principle_reference_leaf_exists_and_is_non_trivial(leaf_name: str) -> None:
    rel_path = f"skills/edge-principles/references/{leaf_name}"
    text = _read_utf8(rel_path)
    lines = text.splitlines()
    assert len(lines) >= LEAF_MIN_LINES, (
        f"{rel_path} must be non-trivial (>= {LEAF_MIN_LINES} lines), got {len(lines)}"
    )


def test_ref_explain_the_number_contract() -> None:
    low = _read_utf8("skills/edge-principles/references/explain-the-number.md").lower()
    assert "sensitivity" in low, "explain-the-number.md must cover sensitivity"
    assert "noise floor" in low or "noise-floor" in low, (
        "explain-the-number.md must cover noise floor"
    )
    assert "limiter" in low or "bottleneck" in low, (
        "explain-the-number.md must cover limiter/bottleneck identification"
    )


def test_ref_subtract_and_laziness_contract() -> None:
    low = _read_utf8("skills/edge-principles/references/subtract-and-laziness.md").lower()
    assert "subtract-before-you-add" in low or "subtract before you add" in low, (
        "subtract-and-laziness.md must cover subtract-before-you-add"
    )
    assert any(tok in low for tok in ("dead", "unused", "obsolete", "cruft")) and any(
        tok in low for tok in ("delete", "remove", "prune", "strip")
    ), "subtract-and-laziness.md must instruct deleting dead weight first"

    assert "laziness-protocol" in low or "laziness protocol" in low, (
        "subtract-and-laziness.md must cover laziness-protocol"
    )
    assert "revert" in low and any(
        tok in low for tok in ("speculative", "unearned", "unproven", "marginal", "tweak")
    ), "subtract-and-laziness.md must instruct reverting speculative tweaks"


def test_ref_reader_load_structural_and_rejects_wall_clock_target() -> None:
    text = _read_utf8("skills/edge-principles/references/reader-load.md")
    low = text.lower()

    assert "hop delta" in low, "reader-load.md must define Hop Delta"
    assert "state scope" in low, "reader-load.md must define Mutable State Scope (State Scope)"
    assert "human" in low or "reviewer" in low, (
        "reader-load.md must frame Reader-Load for human reviewers"
    )

    # Must explicitly reject wall-clock time guessing
    assert any(
        tok in low for tok in ("wall-clock", "wall clock", "reading time", "timer", "clock")
    ), "reader-load.md must explicitly address and reject wall-clock time heuristics"
    assert LINE_REJECTION_RE.search(text) is not None, (
        "reader-load.md must explicitly reject wall-clock heuristics"
    )

    # Must NOT prescribe a < 30s / 30-second timer target as an acceptance criterion
    current_heading = ""
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("#"):
            current_heading = stripped
        if WALL_CLOCK_TARGET_RE.search(line):
            is_rejected = bool(
                LINE_REJECTION_RE.search(line)
                or HEADING_REJECTION_RE.search(current_heading)
            )
            assert is_rejected, (
                f"reader-load.md line {lineno} prescribes a wall-clock 30s timer target "
                f"instead of rejecting it: {line!r}"
            )


def test_ref_build_the_lever_contract() -> None:
    low = _read_utf8("skills/edge-principles/references/build-the-lever.md").lower()
    assert "manual" in low and any(tok in low for tok in ("1 ", "one ", "first", "unit 1")), (
        "build-the-lever.md must start with 1 manual unit"
    )
    assert "script" in low or "codemod" in low, (
        "build-the-lever.md must prescribe a small rerunnable script or codemod"
    )
    assert any(tok in low for tok in ("rerunnable", "re-runnable", "idempotent", "repeatable")), (
        "build-the-lever.md must emphasize rerunnable/idempotent lever construction"
    )
    assert any(tok in low for tok in ("prove", "verify", "validate", "diff")) and any(
        tok in low for tok in ("unit 1", "first unit", "first case", "manual")
    ), "build-the-lever.md must prove the lever on unit 1 before scaling"
    assert any(tok in low for tok in ("apply", "batch", "remaining", "sweep", "rest")), (
        "build-the-lever.md must cover applying the proven lever across remaining units"
    )


def test_ref_attack_the_premise_contract() -> None:
    low = _read_utf8("skills/edge-principles/references/attack-the-premise.md").lower()
    assert any(tok in low for tok in ("2 ", "two ")) and any(
        tok in low for tok in ("consecutive", "in a row", "back-to-back")
    ), "attack-the-premise.md must trigger on 2 consecutive failures"
    assert "stop" in low and any(tok in low for tok in ("attempt 3", "3rd", "third")), (
        "attack-the-premise.md must STOP before attempt 3"
    )
    assert "premise" in low and any(
        tok in low for tok in ("1 sentence", "one sentence", "single sentence", "1-sentence")
    ), "attack-the-premise.md must require stating the premise in 1 sentence"
    assert any(tok in low for tok in ("test", "verify", "probe")) and "direct" in low, (
        "attack-the-premise.md must test the stated premise directly"
    )


def test_ref_blast_radius_contract() -> None:
    low = _read_utf8("skills/edge-principles/references/blast-radius.md").lower()
    assert "grep" in low, "blast-radius.md must require grepping beyond immediate edit sites"
    impact_domains = sum(
        1
        for group in (
            ("db", "database", "schema", "migration"),
            ("wire", "api", "contract", "payload", "serialization"),
            ("hydration", "ssr", "client"),
            ("consumer", "caller", "downstream"),
        )
        if any(tok in low for tok in group)
    )
    assert impact_domains >= 3, (
        "blast-radius.md must cover DB/wire/hydration/consumer blast-radius checks"
    )
    assert "safety fact" in low or "single safety" in low, (
        "blast-radius.md must define the single safety fact"
    )
    for level in range(1, 6):
        assert re.search(rf"\blevel\s*{level}\b", low), (
            f"blast-radius.md missing proof ladder Level {level}"
        )


def test_ref_show_me_your_work_contract() -> None:
    text = _read_utf8("skills/edge-principles/references/show-me-your-work.md")
    low = text.lower()
    assert "decision.tsv" in text, "show-me-your-work.md must mandate decision.tsv"
    assert "append-only" in low or "append only" in low, (
        "show-me-your-work.md must specify append-only logging"
    )
    assert "transcript" in low, "show-me-your-work.md must cover transcript verification"
    assert any(
        tok in low for tok in ("cross-model", "cross model", "different model", "independent model")
    ), "show-me-your-work.md must specify cross-model review/audit"
    assert "Attention" in text, "show-me-your-work.md must specify the 'Attention' section"


def test_ref_boundary_and_behavior_tests_contract() -> None:
    low = _read_utf8("skills/edge-principles/references/boundary-and-behavior-tests.md").lower()
    assert "parse" in low and any(tok in low for tok in ("perimeter", "boundary", "edge")), (
        "boundary-and-behavior-tests.md must cover parse-once-at-perimeter boundary discipline"
    )
    assert any(
        tok in low for tok in ("2-edit", "two-edit", "2 edit", "two edit")
    ), "boundary-and-behavior-tests.md must define the 2-edit litmus test"
    assert "litmus" in low or ("behavior" in low and "refactor" in low), (
        "boundary-and-behavior-tests.md must explain the behavior-vs-implementation litmus test"
    )


def test_ref_migrate_then_delete_contract() -> None:
    low = _read_utf8("skills/edge-principles/references/migrate-then-delete.md").lower()
    assert "migrate" in low and "caller" in low, (
        "migrate-then-delete.md must require migrating callers"
    )
    assert any(tok in low for tok in ("delete", "remove")) and "legacy" in low, (
        "migrate-then-delete.md must require deleting legacy APIs"
    )
    assert "shim" in low and any(
        tok in low for tok in ("zero", "no ", "never", "without", "forbid", "ban", "not ")
    ), "migrate-then-delete.md must forbid compatibility shims"


# ============================================================================
# AC-3: Recipe 1 — Bounded Hillclimb (rules/playbooks/hillclimb.md)
# ============================================================================


def test_hillclimb_playbook_contract() -> None:
    text = _read_utf8("rules/playbooks/hillclimb.md")
    low = text.lower()

    # Frozen single smooth metric + sensitivity proof + counter-metrics
    assert "frozen" in low and "metric" in low and ("smooth" in low or "single" in low), (
        "hillclimb.md must define a frozen single smooth metric"
    )
    assert "sensitivity" in low, "hillclimb.md must require a sensitivity proof"
    assert "counter-metric" in low or "counter metric" in low, (
        "hillclimb.md must require counter-metrics"
    )

    # Append-only decision log path
    assert ".edge/hillclimb/" in text and "decision.tsv" in text, (
        "hillclimb.md must specify .edge/hillclimb/<slug>/decision.tsv"
    )

    # 1-hypothesis keep/revert in isolated worktree
    assert "hypothesis" in low and "keep" in low and "revert" in low, (
        "hillclimb.md must define 1-hypothesis keep/revert loop"
    )
    assert "worktree" in low, "hillclimb.md must run inside an isolated worktree"

    # 2-reject attack-the-premise circuit breaker
    assert "attack-the-premise" in low, (
        "hillclimb.md must wire the attack-the-premise circuit breaker"
    )
    assert any(tok in low for tok in ("2", "two")) and any(
        tok in low for tok in ("reject", "fail")
    ), "hillclimb.md must trigger circuit breaker after 2 consecutive rejects/failures"

    # Goldfish EXAMINER trail audit + Attention
    assert "goldfish" in low or "fresh" in low, (
        "hillclimb.md must specify Goldfish/fresh EXAMINER audit"
    )
    assert "EXAMINER" in text or "examiner" in low, (
        "hillclimb.md must specify EXAMINER trail audit"
    )
    assert "Attention" in text, "hillclimb.md must require an 'Attention' section"

    # Explicit exclusion: NOT for structural God-file refactoring
    assert any(tok in low for tok in ("god-file", "god file")) or (
        "structural" in low and "refactor" in low
    ), "hillclimb.md must explicitly address structural God-file refactoring"
    assert any(
        tok in low for tok in ("not for", "never", "do not", "don't", "rules/refactor.md", "değil")
    ), "hillclimb.md must explicitly state it is NOT for structural God-file refactoring"


# ============================================================================
# AC-4: Single Refactoring SSOT (rules/refactor.md; NO rules/playbooks/refactoring.md)
# ============================================================================


def test_refactor_single_ssot_preserved_tokens_and_pstack_upgrades() -> None:
    duplicate_playbook = REPO_ROOT / "rules" / "playbooks" / "refactoring.md"
    assert not duplicate_playbook.exists(), (
        "Duplicate rules/playbooks/refactoring.md must NOT exist; rules/refactor.md is the single SSOT"
    )

    text = _read_utf8("rules/refactor.md")
    low = text.lower()

    # Preserve all existing required tokens
    for tok in (
        "tools/tracker",
        "status:done",
        "confirm-merge",
        "Closes #",
        "MigrationGate",
        "RefactorReceipt",
    ):
        assert tok in text, f"rules/refactor.md dropped required existing token: {tok}"
    assert "soft-deprecated" in low or "soft deprecated" in low, (
        "rules/refactor.md dropped required 'soft-deprecated' token"
    )

    # New pstack refactoring upgrades
    assert any(tok in low for tok in ("2-edit", "two-edit", "2 edit")), (
        "rules/refactor.md must add 2-edit behavior pin"
    )
    assert any(tok in low for tok in ("2-shape", "two-shape", "2 shape")), (
        "rules/refactor.md must add 2-shape sketch"
    )
    assert "subtract-before-you-add" in low, (
        "rules/refactor.md must add subtract-before-you-add"
    )
    assert (
        "migrate-callers-then-delete-legacy-apis" in low
        or "migrate-then-delete" in low
        or ("migrate" in low and "caller" in low and "delete" in low and "legacy" in low)
    ), "rules/refactor.md must add migrate-callers-then-delete-legacy-apis discipline"
    assert "build-the-lever" in low, "rules/refactor.md must add build-the-lever"
    assert "laziness-protocol" in low, "rules/refactor.md must add laziness-protocol"
    assert "hop delta" in low and "state scope" in low, (
        "rules/refactor.md must add structural Reader-Load (Hop Delta & State Scope)"
    )
    assert (
        "blast-radius" in low
        or "blast radius" in low
        or ("level 3" in low and "level 4" in low)
    ), "rules/refactor.md must add Blast-Radius proof ladder (Level 3 / Level 4 or blast-radius)"


# ============================================================================
# AC-5: Routing Updates (rules/AGENTS.md & skills/edge-orchestrator/SKILL.md)
# ============================================================================


def test_rules_agents_routing_and_budget_ceiling() -> None:
    rel = "rules/AGENTS.md"
    text = _read_utf8(rel)
    lines = text.splitlines()

    assert len(lines) <= RULES_AGENTS_MAX_LINES, (
        f"{rel} exceeds line ceiling: {len(lines)} > {RULES_AGENTS_MAX_LINES}"
    )
    assert len(text) <= RULES_AGENTS_MAX_CHARS, (
        f"{rel} exceeds char ceiling: {len(text)} > {RULES_AGENTS_MAX_CHARS}"
    )
    assert "rules/playbooks/refactoring.md" not in text, (
        f"{rel} must NOT link non-existent rules/playbooks/refactoring.md"
    )

    _assert_links_target(rel, text, "rules/playbooks/hillclimb.md")
    _assert_links_target(rel, text, "skills/edge-principles/SKILL.md")
    _assert_links_target(rel, text, "rules/refactor.md")


def test_edge_orchestrator_routing_and_figure_it_out_framing() -> None:
    rel = "skills/edge-orchestrator/SKILL.md"
    text = _read_utf8(rel)
    low = text.lower()

    assert "rules/playbooks/refactoring.md" not in text, (
        f"{rel} must NOT link non-existent rules/playbooks/refactoring.md"
    )

    _assert_links_target(rel, text, "rules/playbooks/hillclimb.md")
    _assert_links_target(rel, text, "rules/refactor.md")
    _assert_links_target(rel, text, "skills/edge-principles/SKILL.md")

    # Hillclimb vs Refactor split
    assert "hillclimb" in low and "refactor" in low, (
        f"{rel} must document the Hillclimb vs Refactor split"
    )

    # figure-it-out (Frame, Design, Loop, Encode) framing
    assert "figure-it-out" in low or "figure it out" in low, (
        f"{rel} must document the figure-it-out framing"
    )
    for stage in ("frame", "design", "loop", "encode"):
        assert re.search(rf"\b{stage}\b", low), (
            f"{rel} missing figure-it-out stage '{stage}'"
        )
