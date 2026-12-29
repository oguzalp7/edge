"""Hermetic RED/contract and runtime integration test suite for Slice 2
(Issue #66: `profile-hardening-ts-nextjs`, Epic #64):
- TypeScript profile hardening (`profiles/typescript/PLAYBOOK.md` & `agents/*.md` <= 40 lines)
- Next.js + Drizzle + Tailwind profile hardening (`profile.json` migration_globs,
  `PLAYBOOK.md`, `agents/{seam-architect,surgeon,examiner}.md` <= 40 lines)
- Core personas (`agents/{surgeon,examiner}.md` <= 60 lines) & `skills/edge-ui-refactor/SKILL.md`
- Runtime integration of `resolve_active_profiles` + `load_profile_station_overlays`
"""

import json
from pathlib import Path
import re
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.common.profiles import (
    load_profile_station_overlays,
    resolve_active_profiles,
)

PROFILE_OVERLAY_MAX_LINES = 40
CORE_AGENT_MAX_LINES = 60

WALL_CLOCK_TARGET_RE = re.compile(
    r"(?:<=?\s*30\s*(?:s\b|sec(?:ond)?s?)|under\s+30\s*(?:s\b|sec(?:ond)?s?)|30[-\s]second)",
    re.IGNORECASE,
)
LINE_REJECTION_RE = re.compile(
    r"\b(?:not|never|no|reject(?:s|ed|ing)?|avoid|ban(?:s|ned)?|forbid(?:s|den)?|"
    r"don't|do not|instead of|anti-pattern|against|guess(?:ing)?|myth|stop|drop|replace|"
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


def _assert_no_prescribed_wall_clock_target(text: str, rel_path: str) -> None:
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
                f"{rel_path}:{lineno} prescribes a wall-clock 30s target instead of "
                f"rejecting it: {line!r}"
            )


# ============================================================================
# AC-1: profiles/typescript/
# ============================================================================


def test_ts_playbook_hardening_contracts() -> None:
    rel = "profiles/typescript/PLAYBOOK.md"
    text = _read_utf8(rel)
    low = text.lower()

    # Constructive Modeling / Simplest Total Type
    assert (
        "[t, ...t[]]" in low
        or "simplest total type" in low
        or "constructive modeling" in low
    ), f"{rel} must cover Constructive Modeling / Simplest Total Type ([T, ...T[]])"
    assert "[t, ...t[]]" in low or "non-empty" in low or "nonempty" in low, (
        f"{rel} should show constructive modeling (e.g. [T, ...T[]] / non-empty tuple)"
    )

    # Narrowing Hierarchy & Honest Type Guards
    assert "narrowing" in low, f"{rel} must define the Narrowing Hierarchy"
    for tok in ("switch", "typeof", "instanceof"):
        assert tok in low, f"{rel} narrowing hierarchy missing '{tok}'"
    assert re.search(r"\bin\b", low), f"{rel} narrowing hierarchy missing 'in' operator"
    assert ("isx" in low or re.search(r"\bis\s+[A-Za-z_]", text)) and (
        "last resort" in low or "last-resort" in low
    ), f"{rel} must cover verifying type guard predicates (isX) and 'as' as last resort"

    assert ("lying" in low or "honest" in low) and ("guard" in low or "predicate" in low), (
        f"{rel} must cover Honest Type Guards (a lying guard is worse than 'as')"
    )
    assert "brand" in low and (".transform(" in text or "zod" in low), (
        f"{rel} must cover constructing brands via guard or Zod .transform(), never 'as Brand'"
    )

    # Schema-Derived Types
    for utility_tok in ("Pick", "Omit", "ReturnType", "typeof"):
        assert utility_tok in text, f"{rel} missing schema-derived type utility '{utility_tok}'"

    # Boundary Discipline
    assert "parse" in low and any(tok in low for tok in ("perimeter", "boundary")) and (
        "trust" in low or "internal" in low
    ), f"{rel} must cover Boundary Discipline (parse once at perimeter, trust internal types)"

    # 2-Edit Behavior-Not-Implementation Litmus Test
    assert any(tok in low for tok in ("2-edit", "two-edit", "2 edit")), (
        f"{rel} must cover the 2-Edit Behavior-Not-Implementation litmus test"
    )
    assert "behavior" in low and ("litmus" in low or "implementation" in low), (
        f"{rel} must explain behavior-not-implementation testing"
    )


def test_ts_coder_overlay_hardening_and_budget() -> None:
    rel = "profiles/typescript/agents/coder.md"
    text = _read_utf8(rel)
    lines = text.splitlines()
    low = text.lower()

    assert len(lines) <= PROFILE_OVERLAY_MAX_LINES, (
        f"{rel} exceeds <= {PROFILE_OVERLAY_MAX_LINES} line budget ({len(lines)})"
    )
    assert "narrowing" in low or ("switch" in low and "typeof" in low and "instanceof" in low), (
        f"{rel} must cover narrowing hierarchy"
    )
    assert ("honest" in low or "lying" in low) and ("guard" in low or "predicate" in low), (
        f"{rel} must cover honest type guards"
    )
    assert (
        "schema-derived" in low
        or "schema derived" in low
        or ("Pick" in text and "Omit" in text)
    ), f"{rel} must cover schema-derived types"
    assert "parse" in low and any(tok in low for tok in ("perimeter", "boundary")), (
        f"{rel} must cover boundary discipline (parse once at perimeter)"
    )


def test_ts_seam_architect_overlay_hardening_and_budget() -> None:
    rel = "profiles/typescript/agents/seam-architect.md"
    text = _read_utf8(rel)
    lines = text.splitlines()
    low = text.lower()

    assert len(lines) <= PROFILE_OVERLAY_MAX_LINES, (
        f"{rel} exceeds <= {PROFILE_OVERLAY_MAX_LINES} line budget ({len(lines)})"
    )
    assert any(tok in low for tok in ("2-shape", "two-shape", "2 shape")) and (
        "boundar" in low or "sketch" in low
    ), f"{rel} must cover 2-shape sketch across boundaries"
    assert any(tok in low for tok in ("2-edit", "two-edit", "2 edit")) and "behavior" in low, (
        f"{rel} must cover 2-edit behavior-not-implementation RED test check"
    )


def test_ts_surgeon_overlay_hardening_and_budget() -> None:
    rel = "profiles/typescript/agents/surgeon.md"
    text = _read_utf8(rel)
    lines = text.splitlines()
    low = text.lower()

    assert len(lines) <= PROFILE_OVERLAY_MAX_LINES, (
        f"{rel} exceeds <= {PROFILE_OVERLAY_MAX_LINES} line budget ({len(lines)})"
    )
    assert "subtract-before-you-add" in low, f"{rel} must cover subtract-before-you-add"
    assert (
        "migrate-callers-then-delete-legacy-apis" in low
        or "migrate-then-delete" in low
        or ("migrate" in low and "caller" in low and "delete" in low and "legacy" in low)
    ), f"{rel} must cover migrate-callers-then-delete-legacy-apis"
    assert "build-the-lever" in low, f"{rel} must cover build-the-lever"
    assert "laziness-protocol" in low, f"{rel} must cover laziness-protocol"


def test_ts_examiner_overlay_hardening_and_budget() -> None:
    rel = "profiles/typescript/agents/examiner.md"
    text = _read_utf8(rel)
    lines = text.splitlines()
    low = text.lower()

    assert len(lines) <= PROFILE_OVERLAY_MAX_LINES, (
        f"{rel} exceeds <= {PROFILE_OVERLAY_MAX_LINES} line budget ({len(lines)})"
    )
    assert ("lying" in low or "honest" in low) and ("guard" in low or "predicate" in low), (
        f"{rel} must include lying-guard check"
    )
    assert "hop delta" in low and "state scope" in low, (
        f"{rel} must include Human-Centered Structural Reader-Load (Hop Delta & State Scope)"
    )
    _assert_no_prescribed_wall_clock_target(text, rel)
    assert (
        "blast-radius" in low or "blast radius" in low or "proof ladder" in low
    ) and ("level 3" in low or "level 4" in low), (
        f"{rel} must include Blast-Radius Proof Ladder (Level 3 / Level 4)"
    )


# ============================================================================
# AC-2: profiles/nextjs-drizzle-tailwind/
# ============================================================================


def test_nextjs_profile_json_migration_globs_cover_both_canonical_paths() -> None:
    rel = "profiles/nextjs-drizzle-tailwind/profile.json"
    data = json.loads(_read_utf8(rel))
    migration_globs = data.get("paths", {}).get("migration_globs", [])

    assert "drizzle/*" in migration_globs, (
        f"{rel} paths.migration_globs must include 'drizzle/*'"
    )
    assert "src/db/migrations/*" in migration_globs, (
        f"{rel} paths.migration_globs must include 'src/db/migrations/*'"
    )


def test_nextjs_playbook_hardening_contracts() -> None:
    rel = "profiles/nextjs-drizzle-tailwind/PLAYBOOK.md"
    text = _read_utf8(rel)
    low = text.lower()

    # Blocking multi-state visual baseline (light/dark + empty/error)
    assert "baseline" in low and any(
        tok in low for tok in ("blocking", "block", "mandatory", "prerequisite", "required")
    ), f"{rel} must mandate a blocking visual baseline"
    for state_tok in ("light", "dark", "empty", "error"):
        assert state_tok in low, f"{rel} multi-state visual baseline missing '{state_tok}'"

    # Anti-shortcut clauses (no baseline/harness tampering)
    assert any(
        tok in low for tok in ("anti-shortcut", "tamper", "shortcut", "fabricat")
    ) and any(tok in low for tok in ("baseline", "harness", "diff")), (
        f"{rel} must include explicit anti-shortcut clauses prohibiting baseline/harness tampering"
    )

    # Primitive-first migration ordering
    assert "primitive-first" in low or "primitive first" in low or (
        "primitive" in low and "first" in low and "migrat" in low
    ), f"{rel} must enforce primitive-first migration ordering"

    # Grep-beyond blast-radius checklist
    assert "grep" in low and ("blast-radius" in low or "blast radius" in low), (
        f"{rel} must include grep-beyond blast-radius checklist"
    )
    assert any(tok in low for tok in ("db column", "database column", "schema", "column")), (
        f"{rel} blast-radius checklist must cover DB columns"
    )
    assert any(tok in low for tok in ("wire", "json", "payload")), (
        f"{rel} blast-radius checklist must cover JSON wire payloads"
    )
    assert "hydration" in low, f"{rel} blast-radius checklist must cover hydration"
    assert "revalidatePath" in text, f"{rel} blast-radius checklist must cover revalidatePath"


def test_nextjs_station_overlays_hardening_and_budgets() -> None:
    # seam-architect overlay
    seam_rel = "profiles/nextjs-drizzle-tailwind/agents/seam-architect.md"
    seam_text = _read_utf8(seam_rel)
    seam_low = seam_text.lower()
    assert len(seam_text.splitlines()) <= PROFILE_OVERLAY_MAX_LINES, (
        f"{seam_rel} exceeds <= {PROFILE_OVERLAY_MAX_LINES} lines"
    )
    assert "baseline" in seam_low and any(
        tok in seam_low for tok in ("blocking", "multi-state", "visual", "empty", "error")
    ), f"{seam_rel} must align on blocking visual baseline"
    for preserved in ("idempotency", "pagination", "abac", "rollback"):
        assert preserved in seam_low, f"{seam_rel} dropped required negative test '{preserved}'"

    # surgeon overlay
    surg_rel = "profiles/nextjs-drizzle-tailwind/agents/surgeon.md"
    surg_text = _read_utf8(surg_rel)
    surg_low = surg_text.lower()
    assert len(surg_text.splitlines()) <= PROFILE_OVERLAY_MAX_LINES, (
        f"{surg_rel} exceeds <= {PROFILE_OVERLAY_MAX_LINES} lines"
    )
    assert "primitive-first" in surg_low or "primitive first" in surg_low, (
        f"{surg_rel} must enforce primitive-first ordering"
    )
    assert "subtract" in surg_low and any(
        tok in surg_low for tok in ("legacy", "dead", "wrapper", "delete", "git rm")
    ), f"{surg_rel} must enforce subtract-first legacy/dead UI deletion"
    assert "MigrationGate" in surg_text, f"{surg_rel} dropped MigrationGate invariant"

    # examiner overlay
    exam_rel = "profiles/nextjs-drizzle-tailwind/agents/examiner.md"
    exam_text = _read_utf8(exam_rel)
    exam_low = exam_text.lower()
    assert len(exam_text.splitlines()) <= PROFILE_OVERLAY_MAX_LINES, (
        f"{exam_rel} exceeds <= {PROFILE_OVERLAY_MAX_LINES} lines"
    )
    assert ("blast-radius" in exam_low or "blast radius" in exam_low or "grep" in exam_low) and (
        "hydration" in exam_low or "wire" in exam_low or "revalidatePath" in exam_text
    ), f"{exam_rel} must enforce grep-beyond blast-radius review"
    assert "baseline" in exam_low or "anti-shortcut" in exam_low or "tamper" in exam_low, (
        f"{exam_rel} must verify blocking visual baseline / anti-shortcut compliance"
    )


# ============================================================================
# AC-3: Core Personas (agents/{surgeon,examiner}.md) & edge-ui-refactor/SKILL.md
# ============================================================================


def test_core_surgeon_rubric_hardening_budget_and_invariants() -> None:
    rel = "agents/surgeon.md"
    text = _read_utf8(rel)
    lines = text.splitlines()
    low = text.lower()

    assert len(lines) <= CORE_AGENT_MAX_LINES, (
        f"{rel} exceeds <= {CORE_AGENT_MAX_LINES} line budget ({len(lines)})"
    )
    assert "subtract-before-you-add" in low, f"{rel} must include subtract-before-you-add"
    assert any(tok in low for tok in ("2-shape", "two-shape", "2 shape")), (
        f"{rel} must include 2-shape sketch"
    )
    assert "build-the-lever" in low, f"{rel} must include build-the-lever"
    assert "laziness-protocol" in low, f"{rel} must include laziness-protocol"

    # Preserve [INV-ORCH-CLI-OWNERSHIP] and zero legacy UI stack leaks
    for forbidden_cli in ("brigade finish-slice", "brigade abort", "--action prune", "brigade worktree"):
        assert forbidden_cli not in low, f"{rel} leaked coordinator-only CLI: {forbidden_cli}"
    for forbidden_ui in ("modaldialog", "radix", "shadcn", "daisyui"):
        assert forbidden_ui not in low, f"{rel} leaked legacy UI stack token: {forbidden_ui}"


def test_core_examiner_rubric_hardening_budget_and_invariants() -> None:
    rel = "agents/examiner.md"
    text = _read_utf8(rel)
    lines = text.splitlines()
    low = text.lower()

    assert len(lines) <= CORE_AGENT_MAX_LINES, (
        f"{rel} exceeds <= {CORE_AGENT_MAX_LINES} line budget ({len(lines)})"
    )
    assert "hop delta" in low and "state scope" in low, (
        f"{rel} must include Human-Centered Structural Reader-Load (Hop Delta & State Scope)"
    )
    _assert_no_prescribed_wall_clock_target(text, rel)
    assert (
        "blast-radius" in low or "blast radius" in low
    ) and ("proof ladder" in low or "1–5" in text or "1-5" in text or "level 3" in low), (
        f"{rel} must include Blast-Radius Proof Ladder (1-5)"
    )
    assert "decision.tsv" in text and "Attention" in text, (
        f"{rel} must include optional decision.tsv Attention audit"
    )

    # Preserve existing tracker/review tokens & zero legacy UI stack leaks
    for preserved in ("Axis 3", "seal-review", "[READY_FOR_STAGING]", ".edge/cache/issues/"):
        assert preserved in text, f"{rel} dropped required token: {preserved}"
    for forbidden_ui in ("modaldialog", "radix", "shadcn", "daisyui"):
        assert forbidden_ui not in low, f"{rel} leaked legacy UI stack token: {forbidden_ui}"


def test_edge_ui_refactor_skill_blocking_baseline_anti_shortcut_and_preserved_tools() -> None:
    rel = "skills/edge-ui-refactor/SKILL.md"
    text = _read_utf8(rel)
    low = text.lower()

    # Negative: soft bypass fallback MUST be removed
    assert "or proceed to compiler checks" not in low, (
        f"{rel} must NOT contain soft bypass 'or proceed to compiler checks'"
    )

    # Blocking visual baseline prerequisite for parity claims
    assert "baseline" in low and "parity" in low and any(
        tok in low for tok in ("blocking", "prerequisite", "hard stop", "mandatory", "must not claim")
    ), f"{rel} must make visual baseline a blocking prerequisite for parity claims"

    # Anti-shortcut clauses
    assert any(
        tok in low for tok in ("anti-shortcut", "tamper", "shortcut", "fabricat")
    ), f"{rel} must include explicit anti-shortcut clauses"

    # Multi-state shots (light/dark + empty/error)
    for state_tok in ("light", "dark", "empty", "error"):
        assert state_tok in low, f"{rel} multi-state visual baseline missing '{state_tok}'"

    # Primitive-first blocking phase
    assert "primitive-first" in low or "primitive first" in low, (
        f"{rel} must enforce a primitive-first blocking phase"
    )

    # Preserved tool hierarchy
    for tool_tok in ("chrome-devtools-axi", "chrome-devtools-mcp", "browser"):
        assert tool_tok in text, f"{rel} dropped required tool token: {tool_tok}"


# ============================================================================
# AC-4: Runtime Profile Overlay Loader Integration
# ============================================================================


def test_runtime_profile_loader_topological_order_and_upgraded_overlays(tmp_path: Path) -> None:
    repo = tmp_path / "next-app"
    cfg_path = repo / ".edge" / "profile.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        json.dumps({"profile": "nextjs-drizzle-tailwind"}, indent=2),
        encoding="utf-8",
    )

    resolved = resolve_active_profiles(repo, profiles_dir=REPO_ROOT / "profiles")

    assert resolved.profile_ids == ["typescript", "nextjs-drizzle-tailwind"], (
        f"Expected topological order ['typescript', 'nextjs-drizzle-tailwind'], got {resolved.profile_ids}"
    )
    assert "drizzle/*" in resolved.paths.get("migration_globs", [])
    assert "src/db/migrations/*" in resolved.paths.get("migration_globs", [])

    role_expectations = {
        "coder": (
            lambda ts: ("narrowing" in ts or "typeof" in ts) and ("honest" in ts or "lying" in ts),
            lambda nx: len(nx) > 0,
        ),
        "seam-architect": (
            lambda ts: any(t in ts for t in ("2-shape", "two-shape", "2 shape"))
            and any(t in ts for t in ("2-edit", "two-edit", "2 edit")),
            lambda nx: "baseline" in nx,
        ),
        "surgeon": (
            lambda ts: "subtract-before-you-add" in ts
            and "build-the-lever" in ts
            and "laziness-protocol" in ts,
            lambda nx: ("primitive-first" in nx or "primitive first" in nx) and "subtract" in nx,
        ),
        "examiner": (
            lambda ts: "hop delta" in ts and "state scope" in ts and ("lying" in ts or "honest" in ts),
            lambda nx: "blast-radius" in nx or "blast radius" in nx or "grep" in nx,
        ),
    }

    for role, (check_ts, check_nx) in role_expectations.items():
        overlays = load_profile_station_overlays(role, resolved)
        assert [pid for pid, _ in overlays] == ["typescript", "nextjs-drizzle-tailwind"], (
            f"Expected topological overlays for role '{role}', got {[pid for pid, _ in overlays]}"
        )
        ts_content = overlays[0][1].lower()
        nx_content = overlays[1][1].lower()
        assert check_ts(ts_content), (
            f"Loaded 'typescript' overlay for '{role}' missing upgraded pstack clauses"
        )
        assert check_nx(nx_content), (
            f"Loaded 'nextjs-drizzle-tailwind' overlay for '{role}' missing upgraded clauses"
        )


# ============================================================================
# Slice 7 (#72): TS Sibling Type Duplication & Parameterized Clone Rule
# ============================================================================

SIBLING_RULE_LINE_RE = re.compile(
    r"sibling|70\s*%|jaccard|base\s*&\s*delta|parameteri[sz]|clone",
    re.IGNORECASE,
)


def _extract_sibling_rule_context(text: str) -> str:
    """Collect lines belonging to the Sibling Type / Parameterized Clone rule."""
    lines = text.splitlines()
    selected: list[str] = []
    in_matching_section = False
    section_level = 0
    in_matching_bullet = False
    bullet_indent = 0

    for line in lines:
        stripped = line.strip()
        heading_match = re.match(r"^(#+)\s+", stripped)
        if heading_match:
            level = len(heading_match.group(1))
            if in_matching_section and level <= section_level:
                in_matching_section = False
            if SIBLING_RULE_LINE_RE.search(line):
                in_matching_section = True
                section_level = level
                selected.append(line)
            in_matching_bullet = False
            continue

        if in_matching_section:
            selected.append(line)
            continue

        indent = len(line) - len(line.lstrip())
        if in_matching_bullet:
            if stripped and indent > bullet_indent:
                selected.append(line)
                continue
            if stripped:
                in_matching_bullet = False

        if SIBLING_RULE_LINE_RE.search(line):
            selected.append(line)
            if re.match(r"^[-*+]\s+|^\d+\.\s+", stripped):
                in_matching_bullet = True
                bullet_indent = indent

    return "\n".join(selected)


def test_ts_playbook_sibling_type_and_parameterized_clone_rule() -> None:
    rel = "profiles/typescript/PLAYBOOK.md"
    text = _read_utf8(rel)
    ctx = _extract_sibling_rule_context(text)
    ctx_low = ctx.lower()

    assert "sibling" in ctx_low, (
        f"{rel} must define the Sibling Type Duplication & Parameterized Clone rule"
    )
    assert re.search(r"70\s*%", ctx), (
        f"{rel} sibling type rule must specify the 70% overlap threshold (e.g. >=70% / Jaccard)"
    )
    assert "interface" in ctx_low or "type" in ctx_low, (
        f"{rel} sibling rule must cover collapsing sibling interfaces/types"
    )
    assert "base & delta" in ctx_low or ("base" in ctx_low and "delta" in ctx_low), (
        f"{rel} sibling type rule must cover collapsing via Base & Delta"
    )
    assert any(tok in ctx for tok in ("Pick", "Omit")) or re.search(r"\bextends\b", ctx_low), (
        f"{rel} sibling type rule must cover Pick / Omit / extends"
    )
    assert re.search(r"parameteri[sz]ed", ctx_low) and any(
        tok in ctx_low for tok in ("helper", "function")
    ), (
        f"{rel} must cover collapsing near-duplicate sibling helpers into a single parameterized helper"
    )


@pytest.mark.parametrize(
    "rel",
    [
        "profiles/typescript/agents/coder.md",
        "profiles/typescript/agents/surgeon.md",
        "profiles/typescript/agents/examiner.md",
    ],
)
def test_ts_agent_overlays_sibling_type_and_parameterized_clone_rule(rel: str) -> None:
    text = _read_utf8(rel)
    lines = text.splitlines()
    ctx = _extract_sibling_rule_context(text)
    ctx_low = ctx.lower()

    assert len(lines) <= PROFILE_OVERLAY_MAX_LINES, (
        f"{rel} exceeds <= {PROFILE_OVERLAY_MAX_LINES} line budget ({len(lines)})"
    )
    assert "sibling" in ctx_low, (
        f"{rel} must include the sibling type / parameterized clone rule"
    )
    assert re.search(r"70\s*%", ctx), (
        f"{rel} sibling type rule must specify the 70% overlap threshold"
    )
    assert (
        "base & delta" in ctx_low
        or ("base" in ctx_low and "delta" in ctx_low)
        or any(tok in ctx for tok in ("Pick", "Omit"))
        or bool(re.search(r"\bextends\b", ctx_low))
    ), (
        f"{rel} sibling type rule must specify Base & Delta / Pick / Omit / extends"
    )
    assert re.search(r"parameteri[sz]ed", ctx_low) and any(
        tok in ctx_low for tok in ("helper", "function")
    ), (
        f"{rel} must cover collapsing near-duplicate sibling helpers into a parameterized helper"
    )
