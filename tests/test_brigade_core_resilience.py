#!/usr/bin/env python3
"""
Hermetic RED contract tests for Brigade Core Resilience Pack (F2 / TICK-FEAT-BRIGADE-COR-LIENCE).

Covers:
- F2a: tools/brigade/fsm_ops/guards_entry.py (_collect_all_changed_files uses git status --porcelain -uall)
- F2b: tools/brigade/worktree.py & worktree_git.py (Treehouse auto-fallback + safe .env* hydration, no node_modules symlink)
- F2c: tools/common/runner.py (stdin=DEVNULL) & tools/brigade/spec_critic.py (timeout/auth/planning-trap native fallback)
- F2d: tools/brigade/ship/{paths_spec,specs_candidates,git_commits}.py (shared nav file exclusion)
- F2e: tools/brigade/fsm_ops/ship_pr.py (_handle_pr_automerge graceful fallback when auto-merge disallowed)
"""

import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple
import pytest

# Ensure worktree root is importable
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools.brigade import fsm as fsm_mod
from tools.brigade import spec_critic as spec_critic_mod
from tools.brigade import worktree as worktree_mod
from tools.brigade import worktree_git as worktree_git_mod
from tools.brigade.fsm import BrigadeFSM
from tools.brigade.fsm_ops import ship_pr as ship_pr_mod
from tools.brigade.models import CycleState, Ticket
from tools.brigade.ship.git_commits import _overlap_commit_owners
from tools.brigade.ship.models import SpecShipPlan
from tools.brigade.ship.specs_candidates import (
    _specific_matched_files,
    _unanchored_spec_eligible,
)
from tools.common import runner as runner_mod


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _init_git_repo(repo_dir: Path, base_branch: str = "main") -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    res = _git(repo_dir, "init")
    assert res.returncode == 0, res.stderr
    _git(repo_dir, "checkout", "-B", base_branch)
    _git(repo_dir, "config", "user.email", "edge-test@example.local")
    _git(repo_dir, "config", "user.name", "Edge Test")
    (repo_dir / "README.md").write_text("# Edge Resilience Test Repo\n", encoding="utf-8")
    _git(repo_dir, "add", "README.md")
    commit_res = _git(repo_dir, "commit", "--no-gpg-sign", "-m", "chore: initial commit")
    assert commit_res.returncode == 0, commit_res.stderr
    return repo_dir


def _isolate_critic_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    agy_dir = tmp_path / "antigravity"
    agy_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("EDGE_TIER_STATE_PATH", str(agy_dir / "edge_tier.json"))
    monkeypatch.setenv("EDGE_ANTIGRAVITY_DIR", str(agy_dir))
    monkeypatch.setenv("EDGE_ACTIVE_STATIONS_FILE", str(agy_dir / "edge_active_stations.json"))
    monkeypatch.setenv("EDGE_ACTIVE_SESSIONS_DIR", str(agy_dir / "edge_active_sessions"))


def _make_ticket(branch_name: str, ticket_id: str = "TICK-FEAT-F2E") -> Ticket:
    return Ticket(
        ticket_id=ticket_id,
        track="feature",
        domain="brigade",
        rule_id="SLICE-F2E",
        severity="NORMAL",
        target_file="tools/brigade/fsm_ops/ship_pr.py",
        line_number=1,
        fingerprint=f"fp-{ticket_id}",
        description="Graceful auto-merge fallback",
        suggested_fix="Fallback to direct merge or AWAITING_MERGE",
        branch_name=branch_name,
    )


# ---------------------------------------------------------------------------
# F2a: guards_entry._collect_all_changed_files uses -uall
# ---------------------------------------------------------------------------


def test_f2a_collect_all_changed_files_passes_uall_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    fsm = BrigadeFSM(repo)

    recorded_cmds: List[List[str]] = []

    def fake_run_cmd(
        cmd: List[str], cwd: Optional[Path] = None, timeout: Optional[int] = None
    ) -> Tuple[int, str, str]:
        recorded_cmds.append(list(cmd))
        if cmd[:2] == ["git", "status"]:
            return 0, "?? src/core/modules/agent/helper.ts\n", ""
        return 0, "", ""

    monkeypatch.setattr(fsm, "_run_cmd", fake_run_cmd)
    changed = fsm._collect_all_changed_files("main")

    status_cmds = [c for c in recorded_cmds if c[:2] == ["git", "status"]]
    assert len(status_cmds) == 1
    assert "--porcelain" in status_cmds[0]
    assert "-uall" in status_cmds[0]
    assert "src/core/modules/agent/helper.ts" in changed


def test_f2a_collect_all_changed_files_expands_untracked_nested_dir_real_git(
    tmp_path: Path,
) -> None:
    repo = _init_git_repo(tmp_path / "untracked-dir-repo", base_branch="main")
    nested_dir = repo / "src" / "core" / "modules" / "agent"
    nested_dir.mkdir(parents=True)
    (nested_dir / "helper.ts").write_text("export const helper = () => true;\n", encoding="utf-8")
    (nested_dir / "types.ts").write_text("export interface AgentConfig {}\n", encoding="utf-8")

    fsm = BrigadeFSM(repo)
    changed = fsm._collect_all_changed_files("main")

    assert "src/core/modules/agent/helper.ts" in changed
    assert "src/core/modules/agent/types.ts" in changed
    assert "src/core/modules/agent/" not in changed


# ---------------------------------------------------------------------------
# F2b: worktree auto-fallback & safe .env* hydration without node_modules symlink
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "backend_env",
    [None, "auto"],
    ids=["env_unset", "env_auto"],
)
def test_f2b_acquire_worktree_auto_falls_back_to_git_when_treehouse_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    backend_env: Optional[str],
) -> None:
    edge_home = tmp_path / "edge_home"
    edge_home.mkdir()
    monkeypatch.setenv("EDGE_HOME", str(edge_home))
    if backend_env is None:
        monkeypatch.delenv("EDGE_WORKTREE_BACKEND", raising=False)
    else:
        monkeypatch.setenv("EDGE_WORKTREE_BACKEND", backend_env)

    repo = _init_git_repo(tmp_path / "fallback-repo", base_branch="main")
    monkeypatch.setattr(worktree_mod, "is_treehouse_installed", lambda: True)
    monkeypatch.setattr(
        worktree_mod,
        "run_command",
        lambda *_a, **_kw: (
            1,
            "",
            "fatal: could not read Username for 'https://github.com': git fetch origin auth error",
        ),
    )

    ok, wt_path, msg = worktree_mod.acquire_worktree(repo, "feat/f2b-fallback")

    assert ok is True
    assert wt_path != ""
    wt_dir = Path(wt_path)
    assert wt_dir.is_dir()
    assert wt_dir.resolve().is_relative_to((edge_home / "worktrees").resolve())
    assert "fallback" in msg.lower()


def test_f2b_acquire_worktree_explicit_treehouse_backend_fails_hard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    edge_home = tmp_path / "edge_home"
    edge_home.mkdir()
    monkeypatch.setenv("EDGE_HOME", str(edge_home))
    monkeypatch.setenv("EDGE_WORKTREE_BACKEND", "treehouse")

    repo = _init_git_repo(tmp_path / "strict-th-repo", base_branch="main")
    monkeypatch.setattr(worktree_mod, "is_treehouse_installed", lambda: True)
    monkeypatch.setattr(
        worktree_mod,
        "run_command",
        lambda *_a, **_kw: (1, "", "git fetch origin authentication failed"),
    )

    def _forbid_git_fallback(*_a: Any, **_kw: Any) -> Tuple[bool, str, str]:
        assert False, "acquire_git_worktree must not be called when EDGE_WORKTREE_BACKEND=treehouse"

    monkeypatch.setattr(worktree_mod, "acquire_git_worktree", _forbid_git_fallback)

    ok, wt_path, msg = worktree_mod.acquire_worktree(repo, "feat/f2b-strict")

    assert ok is False
    assert wt_path == ""
    assert "authentication failed" in msg.lower()


def test_f2b_acquire_git_worktree_hydrates_env_files_without_overwrite_or_node_modules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    edge_home = tmp_path / "edge_home"
    edge_home.mkdir()
    monkeypatch.setenv("EDGE_HOME", str(edge_home))
    monkeypatch.setenv("EDGE_WORKTREE_BACKEND", "git")

    # Case A: missing root .env* regular files copied; node_modules & .env subdir never copied/symlinked
    repo_a = _init_git_repo(tmp_path / "repo-a", base_branch="main")
    (repo_a / ".env").write_text("API_URL=http://localhost:3000\n", encoding="utf-8")
    (repo_a / ".env.local").write_text("SECRET_KEY=local-123\n", encoding="utf-8")
    (repo_a / ".env.test").write_text("TEST_MODE=1\n", encoding="utf-8")
    env_subdir = repo_a / ".env.dir"
    env_subdir.mkdir()
    (env_subdir / "ignored.txt").write_text("nested\n", encoding="utf-8")
    nm_dir = repo_a / "node_modules" / "pkg"
    nm_dir.mkdir(parents=True)
    (nm_dir / "index.js").write_text("module.exports = 1;\n", encoding="utf-8")

    ok_a, wt_path_a, err_a = worktree_git_mod.acquire_git_worktree(repo_a, "feat/env-hydrate")
    assert ok_a is True, err_a
    wt_a = Path(wt_path_a)
    assert (wt_a / ".env").is_file()
    assert (wt_a / ".env").read_text(encoding="utf-8") == "API_URL=http://localhost:3000\n"
    assert (wt_a / ".env.local").read_text(encoding="utf-8") == "SECRET_KEY=local-123\n"
    assert (wt_a / ".env.test").read_text(encoding="utf-8") == "TEST_MODE=1\n"
    assert not (wt_a / ".env.dir").exists()
    assert not (wt_a / "node_modules").exists()
    assert not (wt_a / "node_modules").is_symlink()

    # Case B: committed .env in worktree MUST NOT be overwritten by primary's modified .env
    repo_b = _init_git_repo(tmp_path / "repo-b", base_branch="main")
    (repo_b / ".env").write_text("COMMITTED_ENV=keep\n", encoding="utf-8")
    _git(repo_b, "add", ".env")
    assert _git(repo_b, "commit", "--no-gpg-sign", "-m", "chore: commit default env").returncode == 0
    (repo_b / ".env").write_text("PRIMARY_LOCAL_OVERRIDE=do-not-clobber\n", encoding="utf-8")
    (repo_b / ".env.local").write_text("LOCAL_ONLY=copied\n", encoding="utf-8")

    ok_b, wt_path_b, err_b = worktree_git_mod.acquire_git_worktree(repo_b, "feat/env-no-clobber")
    assert ok_b is True, err_b
    wt_b = Path(wt_path_b)
    assert (wt_b / ".env").read_text(encoding="utf-8") == "COMMITTED_ENV=keep\n"
    assert (wt_b / ".env.local").read_text(encoding="utf-8") == "LOCAL_ONLY=copied\n"


# ---------------------------------------------------------------------------
# F2c: runner stdin=DEVNULL & spec_critic native fallback on timeout/auth/planning-trap
# ---------------------------------------------------------------------------


def test_f2c_run_command_passes_devnull_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured_kwargs: Dict[str, Any] = {}

    def fake_sub_run(cmd: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured_kwargs.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0, "ok\n", "")

    monkeypatch.setattr(runner_mod.subprocess, "run", fake_sub_run)
    code, out, err = runner_mod.run_command(["echo", "hi"], cwd=tmp_path, timeout=15)

    assert (code, out, err) == (0, "ok", "")
    assert captured_kwargs.get("stdin") == subprocess.DEVNULL


@pytest.mark.parametrize(
    "cli_return",
    [
        (124, "", "Error: Command timed out after 180 seconds"),
        (1, "Please sign in to continue using Antigravity CLI", ""),
        (1, "", "OAuth flow aborted: headless environment"),
        (1, "", "Error: user is not authenticated"),
    ],
    ids=[
        "timeout_124",
        "auth_please_sign_in",
        "auth_oauth",
        "auth_not_authenticated",
    ],
)
def test_f2c_spec_critic_timeout_and_auth_fallback_to_native_single_attempt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_return: Tuple[int, str, str],
) -> None:
    _isolate_critic_env(monkeypatch, tmp_path)
    repo = tmp_path / "repo"
    spec_file = repo / ".edge" / "specs" / "resilience.md"
    spec_file.parent.mkdir(parents=True)
    spec_file.write_text("# Resilience Spec\nAdd graceful fallbacks.\n", encoding="utf-8")

    # Even when agy binary IS installed on PATH, timeout/auth MUST fall back to native
    monkeypatch.setattr(shutil, "which", lambda _name: "/usr/local/bin/agy")

    calls: List[List[str]] = []

    def fake_run(cmd: List[str], **_kw: Any) -> Tuple[int, str, str]:
        calls.append(list(cmd))
        return cli_return

    monkeypatch.setattr(spec_critic_mod, "run_command", fake_run)
    result = spec_critic_mod.run_spec_critique(repo, spec_file, native=False)

    assert result.success is True
    assert result.fallback_triggered is True
    assert result.dispatch_mode != "cli"
    assert isinstance(result.dispatch_directive, dict) and bool(result.dispatch_directive)
    assert len(calls) == 1, "Timeout/auth errors must fall back immediately without a second hanging call"


def test_f2c_spec_critic_planning_trap_falls_back_to_native_even_with_agy_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_critic_env(monkeypatch, tmp_path)
    repo = tmp_path / "repo"
    spec_file = repo / ".edge" / "specs" / "trap-spec.md"
    spec_file.parent.mkdir(parents=True)
    spec_file.write_text("# Trap Spec\nBody content.\n", encoding="utf-8")

    monkeypatch.setattr(shutil, "which", lambda _name: "/usr/local/bin/agy")
    trap_stdout = "Planning mode is on, but your request was only '-'"
    monkeypatch.setattr(spec_critic_mod, "run_command", lambda *_a, **_kw: (0, trap_stdout, ""))

    result = spec_critic_mod.run_spec_critique(repo, spec_file, native=False)

    assert result.success is True
    assert result.fallback_triggered is True
    assert result.dispatch_mode != "cli"
    assert isinstance(result.dispatch_directive, dict) and bool(result.dispatch_directive)
    assert not (repo / ".edge" / "specs" / "trap-spec-critique.md").exists()
    assert not (repo / ".edge" / "cache" / "critiques" / "trap-spec-critique.md").exists()


def test_f2c_spec_critic_generic_cli_error_still_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_critic_env(monkeypatch, tmp_path)
    repo = tmp_path / "repo"
    spec_file = repo / ".edge" / "specs" / "generic-err.md"
    spec_file.parent.mkdir(parents=True)
    spec_file.write_text("# Generic Error Spec\n", encoding="utf-8")

    monkeypatch.setattr(shutil, "which", lambda _name: "/usr/local/bin/agy")
    monkeypatch.setattr(spec_critic_mod, "run_command", lambda *_a, **_kw: (1, "", "unknown flag --bogus"))

    result = spec_critic_mod.run_spec_critique(repo, spec_file, native=False)

    assert result.success is False
    assert result.dispatch_mode == "cli"
    assert result.dispatch_directive is None
    assert "unknown flag --bogus" in (result.error or "")


# ---------------------------------------------------------------------------
# F2d: shared nav file exclusion in spec matching & commit ownership
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "shared_nav_file",
    [
        "CONTEXT.md",
        "specs/INDEX.md",
        "AGENTS.md",
        "coding_standards.md",
    ],
    ids=[
        "context_md",
        "specs_index_md",
        "agents_md",
        "coding_standards_md",
    ],
)
def test_f2d_specific_matched_files_excludes_shared_nav_files_even_unanchored(
    tmp_path: Path, shared_nav_file: str
) -> None:
    repo = tmp_path / "nav-repo"
    spec_rel = ".edge/archive/specs/old-booking-slice.md"
    spec_file = repo / spec_rel
    spec_file.parent.mkdir(parents=True)
    spec_file.write_text(
        "---\n"
        "expected_files:\n"
        "  - CONTEXT.md\n"
        "  - specs/INDEX.md\n"
        "  - AGENTS.md\n"
        "  - coding_standards.md\n"
        "  - src/core/booking.ts\n"
        "---\n\n"
        "# Archived Booking Spec\n",
        encoding="utf-8",
    )

    # Shared nav file alone MUST NOT match or make an unanchored spec eligible
    assert _specific_matched_files(repo, spec_rel, [shared_nav_file]) == []
    assert (
        _unanchored_spec_eligible(
            repo,
            spec_rel,
            [shared_nav_file],
            covered_files=set(),
            base_ts=0,
            has_anchors=False,
            diff_proof_slugs=set(),
        )
        is False
    )

    # Domain code file changed alongside shared nav file STILL matches only the code file
    mixed_hits = _specific_matched_files(repo, spec_rel, [shared_nav_file, "src/core/booking.ts"])
    assert mixed_hits == ["src/core/booking.ts"]


def test_f2d_overlap_commit_owners_ignores_shared_nav_files() -> None:
    plan_a = SpecShipPlan(
        spec_slug="spec-alpha",
        spec_path=".edge/specs/spec-alpha.md",
        pr_branch="ship/spec-alpha",
        pr_title="feat(spec-alpha): alpha",
        expected_files=[
            "CONTEXT.md",
            "specs/INDEX.md",
            "AGENTS.md",
            "coding_standards.md",
            "src/core/alpha.ts",
        ],
    )
    plan_b = SpecShipPlan(
        spec_slug="spec-beta",
        spec_path=".edge/specs/spec-beta.md",
        pr_branch="ship/spec-beta",
        pr_title="feat(spec-beta): beta",
        expected_files=[
            "CONTEXT.md",
            "specs/INDEX.md",
            "src/core/beta.ts",
        ],
    )

    for nav_only in (
        ["CONTEXT.md"],
        ["specs/INDEX.md"],
        ["AGENTS.md"],
        ["coding_standards.md"],
        ["./CONTEXT.md", "specs/INDEX.md"],
    ):
        assert _overlap_commit_owners(nav_only, [plan_a, plan_b]) == []

    assert _overlap_commit_owners(["CONTEXT.md", "src/core/alpha.ts"], [plan_a, plan_b]) == [
        "ship/spec-alpha"
    ]


# ---------------------------------------------------------------------------
# F2e: ship_pr._handle_pr_automerge graceful fallback when auto-merge disallowed
# ---------------------------------------------------------------------------


def test_f2e_handle_pr_automerge_falls_back_to_direct_merge_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "pr-direct-repo"
    repo.mkdir()
    fsm = BrigadeFSM(repo)
    ticket = _make_ticket("feat/f2e-direct", ticket_id="TICK-F2E-1")
    fsm.state.base_branch = "main"
    fsm.state.current_state = CycleState.STAGING
    fsm.state.active_branch = "feat/f2e-direct"
    fsm.state.active_ticket = ticket
    fsm.save()

    calls: List[List[str]] = []

    def fake_run(cmd: List[str], **_kw: Any) -> Tuple[int, str, str]:
        calls.append(list(cmd))
        if "--auto" in cmd:
            return 1, "", "GraphQL: Auto merge is not allowed for this repository"
        if cmd[:3] == ["gh", "pr", "merge"]:
            return 0, "Merged pull request #42", ""
        if cmd[:3] == ["gh", "pr", "view"]:
            return 0, '{"state": "MERGED", "url": "https://github.com/org/repo/pull/42"}', ""
        return 0, "", ""

    monkeypatch.setattr(fsm_mod, "run_command", fake_run)
    monkeypatch.setattr(ship_pr_mod, "run_command", fake_run)

    ok, msg = fsm._handle_pr_automerge(
        ticket,
        repo,
        "feat/f2e-direct",
        "[TWO-WAY DOOR] feat/f2e-direct",
        "https://github.com/org/repo/pull/42",
        is_refactor_track=False,
        offline=True,
    )

    assert ok is True, msg
    assert ["gh", "pr", "merge", "feat/f2e-direct", "--merge"] in calls
    assert fsm.state.current_state != CycleState.AWAITING_MERGE
    assert fsm.state.current_state == CycleState.IDLE


def test_f2e_handle_pr_automerge_direct_merge_blocked_transitions_awaiting_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "pr-blocked-repo"
    repo.mkdir()
    fsm = BrigadeFSM(repo)
    ticket = _make_ticket("feat/f2e-blocked", ticket_id="TICK-F2E-2")
    fsm.state.base_branch = "main"
    fsm.state.current_state = CycleState.STAGING
    fsm.state.active_branch = "feat/f2e-blocked"
    fsm.state.active_ticket = ticket
    fsm.save()

    calls: List[List[str]] = []

    def fake_run(cmd: List[str], **_kw: Any) -> Tuple[int, str, str]:
        calls.append(list(cmd))
        if "--auto" in cmd:
            return 1, "", "GraphQL: Auto merge is not allowed for this repository"
        if cmd[:3] == ["gh", "pr", "merge"]:
            return 1, "", "GraphQL: Pull request is not mergeable: required status check pending"
        return 0, "", ""

    monkeypatch.setattr(fsm_mod, "run_command", fake_run)
    monkeypatch.setattr(ship_pr_mod, "run_command", fake_run)

    ok, msg = fsm._handle_pr_automerge(
        ticket,
        repo,
        "feat/f2e-blocked",
        "[TWO-WAY DOOR] feat/f2e-blocked",
        "https://github.com/org/repo/pull/77",
        is_refactor_track=False,
        offline=True,
    )

    assert ok is True, msg
    assert ["gh", "pr", "merge", "feat/f2e-blocked", "--merge"] in calls
    assert fsm.state.current_state == CycleState.AWAITING_MERGE
    assert ticket.pr_url == "https://github.com/org/repo/pull/77"
    reloaded = BrigadeFSM(repo)
    assert reloaded.state.current_state == CycleState.AWAITING_MERGE
    assert reloaded.state.active_ticket is not None
    assert reloaded.state.active_ticket.pr_url == "https://github.com/org/repo/pull/77"


def test_f2e_handle_pr_automerge_unrelated_error_still_returns_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "pr-500-repo"
    repo.mkdir()
    fsm = BrigadeFSM(repo)
    ticket = _make_ticket("feat/f2e-500", ticket_id="TICK-F2E-3")
    fsm.state.base_branch = "main"
    fsm.state.current_state = CycleState.STAGING
    fsm.state.active_branch = "feat/f2e-500"
    fsm.state.active_ticket = ticket
    fsm.save()

    calls: List[List[str]] = []

    def fake_run(cmd: List[str], **_kw: Any) -> Tuple[int, str, str]:
        calls.append(list(cmd))
        return 1, "", "HTTP 500 internal server error"

    monkeypatch.setattr(fsm_mod, "run_command", fake_run)
    monkeypatch.setattr(ship_pr_mod, "run_command", fake_run)

    ok, msg = fsm._handle_pr_automerge(
        ticket,
        repo,
        "feat/f2e-500",
        "[TWO-WAY DOOR] feat/f2e-500",
        "https://github.com/org/repo/pull/88",
        is_refactor_track=False,
        offline=True,
    )

    assert ok is False
    assert "500" in msg
    assert fsm.state.current_state != CycleState.AWAITING_MERGE
    assert len(calls) == 1
