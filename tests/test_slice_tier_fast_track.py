"""RED contract tests for Slice 4: 3-Tier Blast Radius Classifier, Trivial Fast-Track + Auto-Escalation, brigade fast-close, and Ontology ([AC-01]..[AC-04], [AC-06])."""

import io
import json
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any, Dict, Tuple
from unittest.mock import patch

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr}"
    return proc.stdout.strip()


def _init_git_repo(repo: Path, files: Dict[str, str], branch: str = "main") -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "checkout", "-B", branch)
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Edge Test")
    for rel, content in files.items():
        fp = repo / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "--no-gpg-sign", "-m", "chore: baseline")


def _commit_files(repo: Path, files: Dict[str, str], msg: str) -> None:
    for rel, content in files.items():
        fp = repo / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "--no-gpg-sign", "-m", msg)


# =============================================================================
# [AC-01] Deterministic 3-Tier Blast Radius Classifier (tools/brigade/slice_tier.py)
# =============================================================================


def test_ac01_classify_slice_tier_and_check_trivial_diff_bounds() -> None:
    from tools.brigade.slice_tier import (
        VALID_SLICE_TIERS,
        check_trivial_diff_bounds,
        classify_slice_tier,
    )

    assert VALID_SLICE_TIERS == ("trivial", "standard", "critical")

    # 1. <= 2 benign files with 0 triggers -> trivial
    r_triv = classify_slice_tier(["src/utils/format.ts", "tests/test_format.ts"], spec_text="Trim whitespace helper")
    assert r_triv["tier"] == "trivial"
    assert json.loads(json.dumps(r_triv)) == r_triv

    # 2. Empty paths -> NEVER trivial (defaults to standard)
    r_empty = classify_slice_tier([], spec_text="Small helper")
    assert r_empty["tier"] == "standard"

    # 3. 3..15 benign files -> standard
    r_std = classify_slice_tier([f"src/utils/mod_{i}.ts" for i in range(4)], spec_text="Refactor string helpers")
    assert r_std["tier"] == "standard"

    # 4. > 15 files -> critical
    r_big = classify_slice_tier([f"src/utils/mod_{i}.ts" for i in range(16)], spec_text="Bulk helper cleanup")
    assert r_big["tier"] == "critical"

    # 5. Auth, schema/migration, core contract/ontology paths -> critical
    for crit_path in (
        "drizzle/0003_add_orders.sql",
        "src/db/schema/users.ts",
        "src/middleware/auth.ts",
        "CONTEXT.md",
        "docs/brigade/DOMAIN.md",
        "hooks.json",
        "tools/gate.py",
    ):
        res = classify_slice_tier([crit_path], spec_text="Update file")
        assert res["tier"] == "critical", f"Path '{crit_path}' must classify as critical, got: {res}"

    # 6. Critical E2E triggers escalate even a single benign-looking path to critical
    r_money = classify_slice_tier(["src/services/calc.ts"], spec_text="Mutate payment billing checkout ledger")
    assert r_money["tier"] == "critical"

    # 7. check_trivial_diff_bounds enforces 1..2 files, no critical/auth/schema/core paths
    ok_1, reasons_1 = check_trivial_diff_bounds(["src/utils/format.ts"])
    assert ok_1 is True and reasons_1 == []

    ok_0, reasons_0 = check_trivial_diff_bounds([])
    assert ok_0 is False and reasons_0

    ok_3, reasons_3 = check_trivial_diff_bounds(["src/a.ts", "src/b.ts", "src/c.ts"])
    assert ok_3 is False and reasons_3

    ok_auth, reasons_auth = check_trivial_diff_bounds(["src/middleware/auth.ts"])
    assert ok_auth is False and reasons_auth

    ok_sql, reasons_sql = check_trivial_diff_bounds(["drizzle/0001_init.sql"])
    assert ok_sql is False and reasons_sql

    ok_ctx, reasons_ctx = check_trivial_diff_bounds(["CONTEXT.md"])
    assert ok_ctx is False and reasons_ctx


# =============================================================================
# [AC-02] Ticket.tier Backward Compatibility & start-slice --tier Flag
# =============================================================================


def test_ac02_ticket_tier_backward_compat_and_start_slice_tier_routing(tmp_path: Path) -> None:
    from tools.brigade.cli_ops.parser import build_parser
    from tools.brigade.fsm import BrigadeFSM
    from tools.brigade.models import CycleState, Ticket

    # 1. Legacy Ticket JSON without "tier" defaults cleanly to "standard"
    legacy_ticket = Ticket.from_dict({
        "ticket_id": "TICK-LEG-1",
        "track": "feature",
        "domain": "utils",
        "rule_id": "SLICE-LEG",
        "severity": "NORMAL",
        "target_file": "src/utils/a.ts",
        "line_number": 1,
        "fingerprint": "fp-leg",
        "description": "Legacy ticket",
        "suggested_fix": "Fix",
    })
    assert legacy_ticket.tier == "standard"
    assert legacy_ticket.to_dict()["tier"] == "standard"

    # 2. CLI parser exposes --tier {auto,trivial,standard,critical} on start-slice
    parser = build_parser()
    parsed_def = parser.parse_args(["start-slice", str(tmp_path), "--name", "tiny-fix"])
    assert parsed_def.tier == "auto"
    parsed_triv = parser.parse_args(["start-slice", str(tmp_path), "--name", "tiny-fix", "--tier", "trivial"])
    assert parsed_triv.tier == "trivial"

    # 3. Trivial slice enters SURGERY directly (skipping RED_TEST)
    repo = tmp_path / "repo_tier"
    _init_git_repo(repo, {"README.md": "# Repo\n"})
    fsm = BrigadeFSM(repo, auto_resolve=False)
    fsm.state.base_branch = "main"
    fsm.save()

    ok, ticket, msg = fsm.start_slice(
        name="tiny-helper",
        track="feature",
        expected_files=["src/utils/format.ts"],
        auto_lease_worktree=False,
        tier="trivial",
    )
    assert ok is True and ticket is not None, msg
    assert ticket.tier == "trivial"
    assert fsm.state.current_state == CycleState.SURGERY, (
        f"Trivial slice must enter SURGERY directly, got {fsm.state.current_state}"
    )

    # 4. Explicit trivial with auth path auto-escalates to critical and enters RED_TEST
    fsm2 = BrigadeFSM(repo, auto_resolve=False)
    fsm2.state.base_branch = "main"
    ok2, ticket2, msg2 = fsm2.start_slice(
        name="auth-fix",
        track="feature",
        expected_files=["src/middleware/auth.ts"],
        auto_lease_worktree=False,
        tier="trivial",
    )
    assert ok2 is True and ticket2 is not None, msg2
    assert ticket2.tier == "critical", f"Auth path must auto-escalate trivial -> critical, got {ticket2.tier}"
    assert fsm2.state.current_state == CycleState.RED_TEST


# =============================================================================
# [AC-03] GATE Diff-Verified Trivial Fast-Track & Auto-Escalation
# =============================================================================


def test_ac03_gate_trivial_fast_track_and_diff_auto_escalation(tmp_path: Path) -> None:
    from tools.brigade.fsm import BrigadeFSM
    from tools.brigade.models import CycleState

    def _setup_gate_fsm(
        sub_name: str,
        track: str = "feature",
        tier: str = "trivial",
        changed_files: Dict[str, str] | None = None,
    ) -> Tuple[BrigadeFSM, Path]:
        repo = tmp_path / sub_name
        _init_git_repo(repo, {"README.md": "# Init\n"})
        fsm = BrigadeFSM(repo, auto_resolve=False)
        fsm.state.base_branch = "main"
        fsm.save()
        ok, ticket, msg = fsm.start_slice(
            name=sub_name,
            track=track,
            expected_files=["src/utils/a.ts"],
            auto_lease_worktree=False,
            tier=tier,
        )
        assert ok and ticket is not None, msg
        _git(repo, "checkout", "-B", ticket.branch_name or f"feat/{sub_name}")
        if changed_files:
            _commit_files(repo, changed_files, "feat: slice change")
        fsm.state.current_state = CycleState.GATE
        fsm.save()
        return fsm, repo

    # 1. Genuine trivial feature slice (1 benign file, gate PASS) -> fast-tracks GATE -> STAGING
    fsm_ok, _ = _setup_gate_fsm(
        "triv_ok",
        track="feature",
        tier="trivial",
        changed_files={"src/utils/a.ts": "export const trim = (s: string): string => s.trim();\n"},
    )
    with patch.object(fsm_ok, "guard_gate_to_next", return_value=(True, "Gate passed", {"output": "ok"})):
        ok, new_state, adv_msg = fsm_ok.advance()
    assert ok is True
    assert new_state == CycleState.STAGING, f"Expected GATE -> STAGING fast-track, got {new_state} ({adv_msg})"
    assert any(
        "fast-tracking GATE to STAGING" in h.message for h in fsm_ok.state.history
    ), f"Missing fast-track transition log: {[h.message for h in fsm_ok.state.history]}"

    # And finish_slice(open_pr=True) succeeds without ExaminerReceipt on trivial feature slice
    def _fake_pr_cmd(cmd: list[str], cwd: Any = None, timeout: int = 300) -> Tuple[int, str, str]:
        joined = " ".join(cmd)
        if "git push" in joined:
            return 0, "pushed", ""
        if "gh pr create" in joined:
            return 0, "https://github.com/org/repo/pull/99\n", ""
        if "gh pr merge" in joined:
            return 0, "merged", ""
        if "gh pr view" in joined:
            return 0, json.dumps({"state": "MERGED", "url": "https://github.com/org/repo/pull/99"}), ""
        return 0, "", ""

    with (
        patch("tools.brigade.fsm.run_command", side_effect=_fake_pr_cmd),
        patch("tools.brigade.fsm_ops.ship_pr.run_command", side_effect=_fake_pr_cmd),
    ):
        fin_ok, fin_msg = fsm_ok.finish_slice(open_pr=True, offline=True)
    assert fin_ok is True, f"Trivial feature slice PR finish should succeed without ExaminerReceipt: {fin_msg}"

    # 2. 0 changed files on trivial slice -> auto-escalates to standard and routes GATE -> REVIEW (NOT STAGING!)
    fsm_zero, _ = _setup_gate_fsm("triv_zero", track="feature", tier="trivial", changed_files=None)
    with patch.object(fsm_zero, "guard_gate_to_next", return_value=(True, "Gate passed", {"output": "ok"})):
        ok_z, st_z, _ = fsm_zero.advance()
    assert ok_z is True
    assert st_z == CycleState.REVIEW, f"0-file diff must NOT fast-track to STAGING, got {st_z}"
    assert fsm_zero.state.active_ticket is not None and fsm_zero.state.active_ticket.tier == "standard"

    # 3. >= 3 changed files on trivial slice -> auto-escalates to standard -> REVIEW
    fsm_3, _ = _setup_gate_fsm(
        "triv_three",
        track="feature",
        tier="trivial",
        changed_files={
            "src/utils/a.ts": "export const a = 1;\n",
            "src/utils/b.ts": "export const b = 2;\n",
            "src/utils/c.ts": "export const c = 3;\n",
        },
    )
    with patch.object(fsm_3, "guard_gate_to_next", return_value=(True, "Gate passed", {"output": "ok"})):
        ok_3, st_3, _ = fsm_3.advance()
    assert ok_3 is True
    assert st_3 == CycleState.REVIEW, f">=3 files must auto-escalate to REVIEW, got {st_3}"
    assert fsm_3.state.active_ticket is not None and fsm_3.state.active_ticket.tier == "standard"

    # 4. Auth path touched on trivial slice -> auto-escalates to critical -> REVIEW
    fsm_auth, _ = _setup_gate_fsm(
        "triv_auth",
        track="feature",
        tier="trivial",
        changed_files={"src/middleware/auth.ts": "export const ok = true;\n"},
    )
    with patch.object(fsm_auth, "guard_gate_to_next", return_value=(True, "Gate passed", {"output": "ok"})):
        ok_a, st_a, _ = fsm_auth.advance()
    assert ok_a is True
    assert st_a == CycleState.REVIEW, f"Auth path must auto-escalate to REVIEW, got {st_a}"
    assert fsm_auth.state.active_ticket is not None and fsm_auth.state.active_ticket.tier == "critical"

    # 5. core refactor track NEVER skips REVIEW even if tier="trivial"
    fsm_core, _ = _setup_gate_fsm(
        "triv_core",
        track="core",
        tier="trivial",
        changed_files={"src/utils/a.ts": "export const a = 1;\n"},
    )
    with (
        patch.object(fsm_core, "guard_gate_to_next", return_value=(True, "Gate passed", {"output": "ok"})),
        patch.object(fsm_core, "_synthesize_refactor_receipt", return_value=None),
    ):
        ok_c, st_c, _ = fsm_core.advance()
    assert ok_c is True
    assert st_c == CycleState.REVIEW, f"core refactor track must never skip REVIEW, got {st_c}"

    # 6. Failing gate.py blocks trivial slice at GATE (never skips GATE!)
    fsm_fail, _ = _setup_gate_fsm(
        "triv_gate_fail",
        track="feature",
        tier="trivial",
        changed_files={"src/utils/a.ts": "export const a = 1;\n"},
    )
    with patch.object(fsm_fail, "guard_gate_to_next", return_value=(False, "Gate failed", {})):
        ok_f, st_f, _ = fsm_fail.advance()
    assert ok_f is False
    assert st_f == CycleState.GATE


# =============================================================================
# [AC-04] Post-Research / Pre-Surgery Exit Ramp (brigade fast-close)
# =============================================================================


def test_ac04_brigade_fast_close_returns_worktree_preserves_commits_and_refuses_awaiting_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.brigade.cli_ops.parser import build_parser, dispatch_command
    from tools.brigade.fsm import BrigadeFSM
    from tools.brigade.models import CycleState

    monkeypatch.setenv("EDGE_WORKTREE_BACKEND", "git")
    monkeypatch.setenv("EDGE_HOME", str(tmp_path / "edge_home"))

    repo = tmp_path / "fast_close_repo"
    _init_git_repo(repo, {"README.md": "# Init\n"})
    fsm = BrigadeFSM(repo, auto_resolve=False)
    fsm.state.base_branch = "main"
    fsm.save()

    ok, ticket, msg = fsm.start_slice(
        name="research-exit",
        track="feature",
        expected_files=["src/a.ts"],
        auto_lease_worktree=True,
        tier="standard",
    )
    assert ok and ticket is not None and ticket.worktree_path, msg
    wt_dir = Path(ticket.worktree_path)
    assert wt_dir.is_dir()

    # Commit WIP work inside the leased worktree so fast-close must preserve it on edge/aborted/*
    _commit_files(wt_dir, {"src/a.ts": "export const draft = 1;\n"}, "wip: draft spike")

    parser = build_parser()
    args = parser.parse_args([
        "fast-close",
        str(repo),
        "--slice",
        "research-exit",
        "--reason",
        "No code change needed after research",
    ])
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = dispatch_command(args.command, args)
    assert rc == 0, f"brigade fast-close failed (rc={rc}): {buf.getvalue()}"
    assert not wt_dir.exists(), "Worktree directory should be cleanly returned/removed by fast-close"

    # Unmerged commit preserved on an edge/aborted/* recovery branch
    branches = _git(repo, "branch", "--list", "edge/aborted/*")
    assert "edge/aborted/" in branches, f"Expected preserved recovery branch under edge/aborted/*, got: {branches!r}"

    # Slice state reset cleanly with no active slice residue and FAST_CLOSED compacted into shared history
    from tools.brigade.slice_store import brigade_state_path, list_active_slices

    assert list_active_slices(repo) == [], "fast-close must leave zero active slice residue"
    shared_state = json.loads(brigade_state_path(repo).read_text(encoding="utf-8"))
    assert any(
        (h.get("details") or {}).get("outcome") == "FAST_CLOSED" or "FAST_CLOSED" in str(h)
        for h in shared_state.get("history", [])
    ), f"Expected FAST_CLOSED compacted in shared history, got: {shared_state.get('history')}"

    # Refuses slice in AWAITING_MERGE without --force
    fsm_block = BrigadeFSM(repo, auto_resolve=False)
    fsm_block.state.base_branch = "main"
    ok_b, tick_b, msg_b = fsm_block.start_slice(
        name="awaiting-slice",
        track="feature",
        expected_files=["src/b.ts"],
        auto_lease_worktree=False,
        tier="standard",
    )
    assert ok_b and tick_b is not None, msg_b
    fsm_block.state.current_state = CycleState.AWAITING_MERGE
    fsm_block.save()

    refused_args = parser.parse_args(["fast-close", str(repo), "--slice", "awaiting-slice"])
    buf_ref = io.StringIO()
    with redirect_stdout(buf_ref):
        rc_ref = dispatch_command(refused_args.command, refused_args)
    assert rc_ref != 0, f"fast-close must refuse AWAITING_MERGE without --force, got rc=0: {buf_ref.getvalue()}"


# =============================================================================
# [AC-06] Skills, Rules & Ontology Updates
# =============================================================================


def test_ac06_docs_skills_and_ontology_clean_with_zero_code_leaks() -> None:
    from tools.drift.domain_doc import parse_canonical_domain_doc
    from tools.drift.models import parse_context_v1_2
    from tools.drift.ontology_validator import validate_ontology

    for rel in (
        "skills/edge-orchestrator/SKILL.md",
        "skills/edge-brigade/SKILL.md",
        "rules/feature.md",
    ):
        text = (ROOT_DIR / rel).read_text(encoding="utf-8").lower()
        assert "trivial" in text and "standard" in text and "critical" in text, (
            f"{rel} must document 3-tier slice routing (trivial/standard/critical)"
        )
        assert "fast-close" in text, f"{rel} must document brigade fast-close"

    context_text = (ROOT_DIR / "CONTEXT.md").read_text(encoding="utf-8-sig")
    meta = parse_context_v1_2(context_text)
    for concept in ("tiered-blast-radius", "post-research-exit-ramp", "goldfish-unique-handle"):
        assert concept in meta.concept_ids, f"CONTEXT.md missing closed concept '{concept}'"

    brigade_text = (ROOT_DIR / "docs" / "brigade" / "DOMAIN.md").read_text(encoding="utf-8-sig")
    brigade_doc = parse_canonical_domain_doc(brigade_text, doc_path="docs/brigade/DOMAIN.md", fallback_domain="brigade")
    assert "tiered-blast-radius" in brigade_doc.concepts
    assert "post-research-exit-ramp" in brigade_doc.concepts
    assert "IDLE --> SURGERY" in brigade_text, "docs/brigade/DOMAIN.md stateDiagram-v2 must show IDLE --> SURGERY"
    assert "GATE --> STAGING" in brigade_text, "docs/brigade/DOMAIN.md stateDiagram-v2 must show GATE --> STAGING"

    orch_doc = parse_canonical_domain_doc(
        (ROOT_DIR / "docs" / "orchestration" / "DOMAIN.md").read_text(encoding="utf-8-sig"),
        doc_path="docs/orchestration/DOMAIN.md",
        fallback_domain="orchestration",
    )
    assert "goldfish-unique-handle" in orch_doc.concepts

    report = validate_ontology(ROOT_DIR)
    assert report.skipped is False
    assert report.has_errors is False, f"Ontology errors: {report.issues}"
    assert report.issues == [], f"Expected 0 ontology issues (including CODE_LEAK_IN_DOMAIN_DOC), got: {report.issues}"
