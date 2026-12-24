#!/usr/bin/env python3
"""RED Unit, Contract & Integration Tests for Slice 3 (#55: multislice-locks-landing).

Covers all Slice 3 contracts from Epic #52 (`multi-session-brigade-draft.md`):
1. `tools/brigade/locks.py` (reusing `tools/common/fs.py` stdlib lock primitives):
   - `merge.lock`: atomic `O_CREAT|O_EXCL` under `.edge/locks/merge.lock`, JSON
     metadata (`slice_id`, `pid`, `acquired_at`), bounded wait (default 15-30s,
     overridable), 60s TTL + immediate dead-PID reclaim, owner-checked release.
   - `qa.lock`: atomic `O_CREAT|O_EXCL` under `.edge/locks/qa.lock`, strictly
     `slice_id`-owned (NO PID check — exited CLI PID remains locked while holder
     slice exists in `.edge/slices/<id>.json` with `current_state == QA`),
     30m TTL reclaim, immediate self-healing reclaim if holder slice is absent
     or `current_state != QA`, and owner-checked release.
   - Lock wrappers (`brigade_lock`, `admission_lock`) + read-only `read_active_locks(repo)`
     surfaced in `brigade status` when locks are held.
2. Optimistic Rebase + Short Merge Lock (`staging_sync.py`, `ship_finish.py`, `ship_pr.py`):
   - Heavy `git rebase` + `_run_hermetic_verification` run OUTSIDE `merge.lock`.
   - Inside `merge.lock`: `is-ancestor` re-check + `git merge --ff-only` + `finalize_slice_record`.
   - Base-moved retry (`<= 2` retries): releases lock, rebases & verifies unlocked,
     re-acquires lock, lands; exceeding 2 retries fails cleanly with zero stale `merge.lock`.
   - Rebase conflict / verify failure aborts rebase and escalates ONLY that slice outside `merge.lock`.
   - `finish-slice --pr` NEVER acquires `merge.lock` (lock-free against primary checkout).
   - Real 2-slice git worktree E2E landing (`alpha` lands, `beta` auto-rebases & lands via `ff-only`).
3. Exclusive Live `QA` Slot & Single-Choke Auto-Release (`advance_dispatch.py`,
   `transitions.py`, `lifecycle_cmds.py`, `parser_core.py`):
   - `GATE -> QA` acquires `qa.lock`; second slice fails fast (stays in `GATE`, CLI exit 1).
   - `--allow-parallel-qa` (CLI + `fsm.advance(allow_parallel_qa=True)`) bypasses `qa.lock`
     without deleting the original holder's lock.
   - `_transition` auto-releases `qa.lock` whenever `from_state == QA` across ALL exit paths
     (`REVIEW`, `POLISH`, `--force`, `escalate -> PAUSED`, `pause -> PAUSED`, `abort -> IDLE`,
     `rollback_stagnated -> IDLE`) with owner-checked release.
   - Orphaned / left-QA / `>30m` stale `qa.lock` auto-reclaims on next `GATE -> QA`.
4. S2 Examiner Advisories:
   - `_check_file_overlaps` & `_check_identity_conflict` emit `[STALE]` + `brigade abort` hint
     when conflicting slice is `>24h` idle.
   - `guard_triage_to_surgery` (`guards_entry.py`) forwards `base_branch=self.state.base_branch or None`
     to `acquire_worktree`.
5. Ontology & Docs Sync (`CONTEXT.md`, `docs/brigade/DOMAIN.md`,
   `skills/edge-brigade/SKILL.md`, `skills/edge-orchestrator/SKILL.md`).

Explicit Seam Contracts (for CODER implementation):
- `tools.brigade.locks`:
    - `MERGE_LOCK_TTL_SECONDS: float = 60.0`
    - `MERGE_LOCK_DEFAULT_WAIT_SECONDS: float` (in `[15.0, 30.0]`)
    - `QA_LOCK_TTL_SECONDS: float = 1800.0`
    - `brigade_lock_path(repo_root: Path) -> Path`
    - `admission_lock_path(repo_root: Path) -> Path`
    - `merge_lock_path(repo_root: Path) -> Path`
    - `qa_lock_path(repo_root: Path) -> Path`
    - `@dataclass class LockAcquireResult`:
        acquired: bool
        lock_path: Path
        holder: Optional[Dict[str, Any]] = None
        reclaimed: bool = False
        reason: str = ""
    - `acquire_merge_lock(repo_root: Path, slice_id: str, *, wait_seconds: float = MERGE_LOCK_DEFAULT_WAIT_SECONDS, ttl_seconds: float = MERGE_LOCK_TTL_SECONDS) -> LockAcquireResult`
    - `release_merge_lock(repo_root: Path, slice_id: str, *, pid: Optional[int] = None) -> bool`
    - `acquire_qa_lock(repo_root: Path, slice_id: str, *, ttl_seconds: float = QA_LOCK_TTL_SECONDS) -> LockAcquireResult`
    - `release_qa_lock(repo_root: Path, slice_id: str) -> bool`
    - `brigade_lock(repo_root: Path, *, stale_ttl: float = 5.0, timeout: float = 5.0)` (contextmanager)
    - `admission_lock(repo_root: Path, *, stale_ttl: float = 5.0, timeout: float = 5.0)` (contextmanager)
    - `read_active_locks(repo_root: Path) -> Dict[str, Dict[str, Any]]`
- `tools.brigade.fsm_ops.transitions.FsmTransitionsMixin.advance`:
    - accepts `allow_parallel_qa: bool = False`
- `tools.brigade.cli_ops.parser_core`:
    - `advance` subcommand accepts `--allow-parallel-qa` (action="store_true", default=False)
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools.brigade.cli_ops.parser import build_parser, dispatch_command
import tools.brigade.fsm as brigade_fsm_mod
from tools.brigade.fsm import BrigadeFSM
from tools.brigade.models import (
    BrigadeState,
    CycleState,
    ExaminerReceipt,
    Station,
    Ticket,
    TransitionLog,
)
from tools.brigade import slice_guards, slice_store
from tools.brigade import worktree_git
from tools.common import fs as common_fs
from tools.drift.models import matches_tracked_paths, parse_canonical_domain_doc, parse_context_glossary
from tools.drift.scanner import validate_ontology


# ---------------------------------------------------------------------------
# Hermetic Helpers
# ---------------------------------------------------------------------------


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr}"
    return proc.stdout.strip()


def _init_git_repo(repo_dir: Path, branch: str = "main") -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init")
    _git(repo_dir, "checkout", "-B", branch)
    _git(repo_dir, "config", "user.email", "locks-test@example.com")
    _git(repo_dir, "config", "user.name", "Locks Test")
    (repo_dir / "README.md").write_text("# Locks Test Repo\n", encoding="utf-8")
    _git(repo_dir, "add", "README.md")
    _git(repo_dir, "commit", "--no-gpg-sign", "-m", "chore: initial commit")
    return repo_dir


def _get_dead_pid() -> int:
    """Spawn a no-op child process and wait for exit to guarantee a dead PID."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait(timeout=10)
    return int(proc.pid)


def _write_json(path: Path, data: Dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def _make_ticket(
    slug: str = "alpha",
    *,
    track: str = "feature",
    branch_name: Optional[str] = None,
    worktree_path: Optional[str] = None,
    issue_number: Optional[int] = None,
    parent_issue: Optional[int] = None,
    require_qa: Optional[bool] = None,
    expected_files: Optional[List[str]] = None,
    target_file: str = "src/app.py",
) -> Ticket:
    eff_branch = branch_name or f"feat/{slug}"
    return Ticket(
        ticket_id=f"TICK-FEAT-{slug.upper()}",
        track=track,
        domain=slug,
        rule_id=f"SLICE-{slug.upper()[:12]}",
        severity="NORMAL",
        target_file=target_file,
        line_number=1,
        fingerprint=f"slice-{slug}",
        description=f"Live slice: {slug}",
        suggested_fix=f"Implement {slug}",
        branch_name=eff_branch,
        test_seam_command="pytest -q",
        worktree_path=worktree_path,
        issue_number=issue_number,
        parent_issue=parent_issue,
        require_qa=require_qa,
        expected_files=list(expected_files or []),
        tracker_offline=True,
    )


def _seed_brigade_json(
    repo: Path,
    *,
    base_branch: str = "main",
    stage_branches: Optional[Dict[str, str]] = None,
    stations: Optional[Dict[str, Any]] = None,
) -> Path:
    now_iso = datetime.now(timezone.utc).isoformat()
    payload: Dict[str, Any] = {
        "version": "1.0.0",
        "repo_path": str(repo),
        "base_branch": base_branch,
        "current_state": "IDLE",
        "active_ticket": None,
        "active_branch": None,
        "active_worktree": None,
        "stations": stations or {},
        "review_findings": [],
        "examiner_receipt": None,
        "history": [],
        "blocked_reason": None,
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    if stage_branches is not None:
        payload["stage_branches"] = stage_branches
    return _write_json(repo / ".edge" / "brigade.json", payload)


def _seed_slice_file(
    repo: Path,
    slice_id: str,
    ticket: Ticket,
    *,
    current_state: CycleState = CycleState.STAGING,
    base_branch: str = "main",
    updated_at: Optional[str] = None,
    examiner_receipt: Optional[ExaminerReceipt] = None,
    history: Optional[List[TransitionLog]] = None,
) -> Path:
    now_iso = updated_at or datetime.now(timezone.utc).isoformat()
    st = BrigadeState(
        repo_path=str(repo),
        base_branch=base_branch,
        current_state=current_state,
        active_ticket=ticket,
        active_branch=ticket.branch_name,
        active_worktree=ticket.worktree_path,
        examiner_receipt=examiner_receipt,
        history=list(history or []),
        created_at=now_iso,
        updated_at=now_iso,
    )
    payload = st.to_dict()
    payload["slice_id"] = slice_id
    payload["updated_at"] = now_iso
    return _write_json(repo / ".edge" / "slices" / f"{slice_id}.json", payload)


def _run_cli(argv: List[str], capsys: pytest.CaptureFixture[str]) -> Tuple[int, str, str]:
    parser = build_parser()
    args = parser.parse_args(argv)
    rc = dispatch_command(args.command, args)
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


# ---------------------------------------------------------------------------
# 1. tools/brigade/locks.py — Merge Lock, QA Lock, Wrappers & Status Visibility
# ---------------------------------------------------------------------------


def test_merge_lock_acquire_metadata_contention_and_owner_checked_release(tmp_path: Path) -> None:
    """merge.lock writes JSON metadata via O_EXCL, blocks live holder, and enforces owner-checked release."""
    from tools.brigade import locks

    repo = tmp_path / "repo"
    repo.mkdir()
    assert 15.0 <= locks.MERGE_LOCK_DEFAULT_WAIT_SECONDS <= 30.0
    assert locks.MERGE_LOCK_TTL_SECONDS == 60.0

    res = locks.acquire_merge_lock(repo, "alpha", wait_seconds=0.05)
    assert res.acquired is True
    assert res.reclaimed is False
    mpath = locks.merge_lock_path(repo)
    assert mpath == repo / ".edge" / "locks" / "merge.lock"
    assert mpath.is_file()

    meta = json.loads(mpath.read_text(encoding="utf-8"))
    assert meta["slice_id"] == "alpha"
    assert meta["pid"] == os.getpid()
    assert isinstance(meta.get("acquired_at"), str) and meta["acquired_at"]

    # Contention while live PID holds fresh lock -> fails cleanly after bounded wait
    t0 = time.monotonic()
    res_blocked = locks.acquire_merge_lock(repo, "beta", wait_seconds=0.06)
    elapsed = time.monotonic() - t0
    assert res_blocked.acquired is False
    assert elapsed < 1.0
    assert res_blocked.holder is not None and res_blocked.holder.get("slice_id") == "alpha"

    # Negative test (ABAC / Ownership): wrong slice_id or wrong PID MUST NOT delete alpha's lock
    assert locks.release_merge_lock(repo, "beta") is False
    assert mpath.is_file()
    assert locks.release_merge_lock(repo, "alpha", pid=os.getpid() + 99999) is False
    assert mpath.is_file()

    # Proper owner releases cleanly, and repeated release is safely idempotent
    assert locks.release_merge_lock(repo, "alpha") is True
    assert not mpath.exists()
    assert locks.release_merge_lock(repo, "alpha") is False


def test_merge_lock_reclaims_immediately_on_dead_pid_and_on_60s_ttl_expiry(tmp_path: Path) -> None:
    """merge.lock self-heals immediately on dead PID OR when lock age exceeds 60s TTL."""
    from tools.brigade import locks

    repo = tmp_path / "repo"
    repo.mkdir()
    mpath = locks.merge_lock_path(repo)

    # 1. Fresh lock with DEAD PID -> immediate reclaim (well under 60s TTL!)
    dead_pid = _get_dead_pid()
    _write_json(
        mpath,
        {
            "slice_id": "crashed-slice",
            "pid": dead_pid,
            "acquired_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    res_dead = locks.acquire_merge_lock(repo, "beta", wait_seconds=0.05, ttl_seconds=60.0)
    assert res_dead.acquired is True
    assert res_dead.reclaimed is True
    assert json.loads(mpath.read_text(encoding="utf-8"))["slice_id"] == "beta"
    locks.release_merge_lock(repo, "beta")

    # 2. Live PID lock older than 60s TTL -> reclaims on TTL expiry
    old_ts = (datetime.now(timezone.utc) - timedelta(seconds=90)).isoformat()
    _write_json(
        mpath,
        {
            "slice_id": "hung-slice",
            "pid": os.getpid(),
            "acquired_at": old_ts,
        },
    )
    old_mtime = time.time() - 90.0
    os.utime(mpath, (old_mtime, old_mtime))

    res_ttl = locks.acquire_merge_lock(repo, "gamma", wait_seconds=0.05, ttl_seconds=60.0)
    assert res_ttl.acquired is True
    assert res_ttl.reclaimed is True
    assert json.loads(mpath.read_text(encoding="utf-8"))["slice_id"] == "gamma"
    locks.release_merge_lock(repo, "gamma")


def test_merge_lock_atomic_o_excl_concurrent_race_allows_exactly_one_holder(tmp_path: Path) -> None:
    """Concurrent threads racing acquire_merge_lock with short wait produce strictly 1 holder."""
    from tools.brigade import locks

    repo = tmp_path / "repo"
    repo.mkdir()

    def _race(idx: int) -> Tuple[str, bool]:
        sid = f"racer-{idx}"
        res = locks.acquire_merge_lock(repo, sid, wait_seconds=0.02)
        return sid, res.acquired

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_race, range(6)))

    winners = [sid for sid, ok in results if ok]
    assert len(winners) == 1
    assert locks.release_merge_lock(repo, winners[0]) is True
    assert not locks.merge_lock_path(repo).exists()


def test_qa_lock_ignores_dead_pid_while_holder_slice_in_qa_and_enforces_owner_release(tmp_path: Path) -> None:
    """qa.lock is strictly slice_id-owned (NO PID check): exited CLI PID MUST stay locked while holder is in QA."""
    from tools.brigade import locks

    repo = tmp_path / "repo"
    repo.mkdir()
    assert locks.QA_LOCK_TTL_SECONDS == 1800.0
    _seed_brigade_json(repo)
    _seed_slice_file(repo, "alpha", _make_ticket("alpha", require_qa=True), current_state=CycleState.QA)

    # Simulate qa.lock written by a now-exited `brigade advance` CLI process (dead PID!)
    dead_pid = _get_dead_pid()
    qpath = locks.qa_lock_path(repo)
    _write_json(
        qpath,
        {
            "slice_id": "alpha",
            "pid": dead_pid,
            "acquired_at": datetime.now(timezone.utc).isoformat(),
        },
    )

    # MUST remain locked despite dead PID because alpha is still in CycleState.QA!
    res_beta = locks.acquire_qa_lock(repo, "beta")
    assert res_beta.acquired is False
    assert res_beta.holder is not None and res_beta.holder.get("slice_id") == "alpha"
    assert "alpha" in res_beta.reason
    assert json.loads(qpath.read_text(encoding="utf-8"))["slice_id"] == "alpha"

    # Wrong owner MUST NOT delete alpha's qa.lock
    assert locks.release_qa_lock(repo, "beta") is False
    assert qpath.is_file()

    # Correct owner releases cleanly
    assert locks.release_qa_lock(repo, "alpha") is True
    assert not qpath.exists()


@pytest.mark.parametrize("orphan_mode", ["holder_missing", "holder_left_qa", "ttl_expired"])
def test_qa_lock_self_heals_when_holder_absent_left_qa_or_30m_expired(
    orphan_mode: str,
    tmp_path: Path,
) -> None:
    """qa.lock immediately reclaims if holder slice is missing, left QA, or exceeded 30m TTL."""
    from tools.brigade import locks

    repo = tmp_path / "repo"
    repo.mkdir()
    _seed_brigade_json(repo)
    qpath = locks.qa_lock_path(repo)

    acquired_at = datetime.now(timezone.utc)
    if orphan_mode == "holder_left_qa":
        _seed_slice_file(repo, "alpha", _make_ticket("alpha"), current_state=CycleState.REVIEW)
    elif orphan_mode == "ttl_expired":
        _seed_slice_file(repo, "alpha", _make_ticket("alpha"), current_state=CycleState.QA)
        acquired_at = datetime.now(timezone.utc) - timedelta(minutes=35)

    _write_json(qpath, {"slice_id": "alpha", "acquired_at": acquired_at.isoformat()})
    if orphan_mode == "ttl_expired":
        old_mtime = time.time() - 2100.0
        os.utime(qpath, (old_mtime, old_mtime))

    res = locks.acquire_qa_lock(repo, "beta", ttl_seconds=1800.0)
    assert res.acquired is True
    assert res.reclaimed is True
    assert json.loads(qpath.read_text(encoding="utf-8"))["slice_id"] == "beta"
    locks.release_qa_lock(repo, "beta")


def test_lock_wrappers_delegate_to_common_fs_and_status_surfaces_active_locks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """locks.py wrappers reuse common_fs.file_lock, and brigade status surfaces read_active_locks."""
    from tools.brigade import locks

    repo = tmp_path / "repo"
    repo.mkdir()
    _seed_brigade_json(repo, base_branch="main")
    _seed_slice_file(repo, "alpha", _make_ticket("alpha"), current_state=CycleState.QA)
    _seed_slice_file(repo, "beta", _make_ticket("beta"), current_state=CycleState.STAGING)

    # Wrappers delegate to tools.common.fs.file_lock
    seen_locks: List[Path] = []
    real_file_lock = common_fs.file_lock

    def _spy_file_lock(lock_path: Path, *args: Any, **kwargs: Any) -> Any:
        seen_locks.append(Path(lock_path))
        return real_file_lock(lock_path, *args, **kwargs)

    monkeypatch.setattr(common_fs, "file_lock", _spy_file_lock)
    with locks.brigade_lock(repo):
        assert locks.brigade_lock_path(repo).is_file()
    with locks.admission_lock(repo):
        assert locks.admission_lock_path(repo).is_file()
    assert locks.brigade_lock_path(repo) in seen_locks
    assert locks.admission_lock_path(repo) in seen_locks

    # When no locks held, read_active_locks is empty
    assert locks.read_active_locks(repo) == {}

    # Hold qa.lock + merge.lock -> read_active_locks + brigade status surface them
    assert locks.acquire_qa_lock(repo, "alpha").acquired is True
    assert locks.acquire_merge_lock(repo, "beta", wait_seconds=0.05).acquired is True

    active = locks.read_active_locks(repo)
    assert "qa" in active and active["qa"]["slice_id"] == "alpha"
    assert "merge" in active and active["merge"]["slice_id"] == "beta"

    rc_h, out_h, _ = _run_cli(["status", str(repo)], capsys)
    assert rc_h == 0
    assert "qa" in out_h.lower() and "merge" in out_h.lower()
    assert "alpha" in out_h and "beta" in out_h

    rc_j, out_j, _ = _run_cli(["status", str(repo), "--format", "json"], capsys)
    assert rc_j == 0
    payload = json.loads(out_j)
    assert "active_locks" in payload
    assert payload["active_locks"]["qa"]["slice_id"] == "alpha"
    assert payload["active_locks"]["merge"]["slice_id"] == "beta"

    locks.release_qa_lock(repo, "alpha")
    locks.release_merge_lock(repo, "beta")


# ---------------------------------------------------------------------------
# 2. Optimistic Rebase + Short Merge Lock (staging_sync, ship_finish, ship_pr)
# ---------------------------------------------------------------------------


def test_rebase_and_verify_execute_outside_merge_lock_while_ff_merge_and_finalize_hold_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Heavy git rebase & hermetic verify run UNLOCKED; merge.lock guards only is-ancestor + ff-merge + finalize."""
    from tools.brigade import locks

    primary = _init_git_repo(tmp_path / "primary", branch="main")
    wt = tmp_path / "wt-alpha"
    _git(primary, "worktree", "add", str(wt), "-b", "feat/alpha")

    # Commit on alpha worktree
    (wt / "alpha.txt").write_text("alpha change\n", encoding="utf-8")
    _git(wt, "add", "alpha.txt")
    _git(wt, "commit", "--no-gpg-sign", "-m", "feat: alpha")

    # Advance main so alpha MUST rebase before ff-merge
    (primary / "main_advance.txt").write_text("main moved\n", encoding="utf-8")
    _git(primary, "add", "main_advance.txt")
    _git(primary, "commit", "--no-gpg-sign", "-m", "chore: advance main")

    _seed_brigade_json(primary, base_branch="main", stage_branches={"integration": "main"})
    ticket = _make_ticket("alpha", worktree_path=str(wt), issue_number=53, parent_issue=52)
    _seed_slice_file(
        primary,
        "alpha",
        ticket,
        current_state=CycleState.STAGING,
        examiner_receipt=ExaminerReceipt(verdict="PASS", summary="ok", ticket_id=ticket.ticket_id),
    )

    mpath = locks.merge_lock_path(primary)
    observations: Dict[str, List[bool]] = {"rebase": [], "verify": [], "ff_merge": [], "finalize": []}

    real_run = brigade_fsm_mod.run_command

    def _spy_run(cmd: List[str], cwd: Optional[Path] = None, timeout: Optional[int] = None) -> Tuple[int, str, str]:
        if cmd[:2] == ["git", "rebase"]:
            observations["rebase"].append(mpath.is_file())
        elif cmd[:3] == ["git", "merge", "--ff-only"]:
            observations["ff_merge"].append(mpath.is_file())
        return real_run(cmd, cwd=cwd, timeout=timeout) if timeout is not None else real_run(cmd, cwd=cwd)

    monkeypatch.setattr(brigade_fsm_mod, "run_command", _spy_run)

    real_finalize = slice_store.finalize_slice_record

    def _spy_finalize(*args: Any, **kwargs: Any) -> None:
        observations["finalize"].append(mpath.is_file())
        return real_finalize(*args, **kwargs)

    monkeypatch.setattr(slice_store, "finalize_slice_record", _spy_finalize)
    from tools.brigade.fsm_ops import core_mixin

    monkeypatch.setattr(core_mixin, "finalize_slice_record", _spy_finalize)

    fsm = BrigadeFSM(primary, slice_id="alpha")
    monkeypatch.setattr(fsm, "_run_radar_rescan", lambda: None)

    def _spy_verify(work_dir: Optional[Path] = None) -> Tuple[bool, str]:
        observations["verify"].append(mpath.is_file())
        return True, "hermetic ok"

    monkeypatch.setattr(fsm, "_run_hermetic_verification", _spy_verify)

    ok, msg = fsm.finish_slice(open_pr=False, offline=True)
    assert ok is True, f"finish_slice failed: {msg}"
    assert observations["rebase"] == [False], "git rebase MUST run outside merge.lock"
    assert observations["verify"] == [False], "hermetic verification MUST run outside merge.lock"
    assert observations["ff_merge"] == [True], "git merge --ff-only MUST hold merge.lock"
    assert observations["finalize"] == [True], "finalize_slice_record MUST execute inside merge.lock"
    assert not mpath.exists(), "merge.lock must be released after landing"
    assert not (primary / ".edge" / "slices" / "alpha.json").exists()


def test_base_moved_between_verify_and_lock_retries_up_to_2_times_and_fails_cleanly_past_bound(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bounded retry (<=2): retries unlocked rebase+verify if base moved, fails cleanly after 2 retries."""
    from tools.brigade import locks

    # --- Case A: base moves once right before lock check -> succeeds on retry #1 ---
    primary = _init_git_repo(tmp_path / "primary_ok", branch="main")
    wt = tmp_path / "wt_ok"
    _git(primary, "worktree", "add", str(wt), "-b", "feat/retry-ok")
    (wt / "feature.txt").write_text("retry feature\n", encoding="utf-8")
    _git(wt, "add", "feature.txt")
    _git(wt, "commit", "--no-gpg-sign", "-m", "feat: retry-ok")

    _seed_brigade_json(primary, base_branch="main")
    ticket = _make_ticket("retry-ok", worktree_path=str(wt))
    _seed_slice_file(primary, "retry-ok", ticket, current_state=CycleState.STAGING)

    mpath = locks.merge_lock_path(primary)
    real_run = brigade_fsm_mod.run_command
    injected = {"done": False}
    rebase_lock_states: List[bool] = []

    def _inject_race_run(cmd: List[str], cwd: Optional[Path] = None, timeout: Optional[int] = None) -> Tuple[int, str, str]:
        if cmd[:3] == ["git", "merge-base", "--is-ancestor"] and mpath.is_file() and not injected["done"]:
            injected["done"] = True
            # Simulate another slice advancing main right before lock-held is-ancestor check!
            (primary / "raced_commit.txt").write_text("from concurrent land\n", encoding="utf-8")
            _git(primary, "add", "raced_commit.txt")
            _git(primary, "commit", "--no-gpg-sign", "-m", "feat: concurrent land")
        if cmd[:2] == ["git", "rebase"]:
            rebase_lock_states.append(mpath.is_file())
        return real_run(cmd, cwd=cwd, timeout=timeout) if timeout is not None else real_run(cmd, cwd=cwd)

    monkeypatch.setattr(brigade_fsm_mod, "run_command", _inject_race_run)
    fsm_ok = BrigadeFSM(primary, slice_id="retry-ok")
    monkeypatch.setattr(fsm_ok, "_run_radar_rescan", lambda: None)
    monkeypatch.setattr(fsm_ok, "_run_hermetic_verification", lambda work_dir=None: (True, "ok"))

    ok, msg = fsm_ok.finish_slice(open_pr=False, offline=True)
    assert ok is True, f"Expected retry #1 to succeed, got: {msg}"
    assert injected["done"] is True
    assert rebase_lock_states and all(held is False for held in rebase_lock_states)
    assert not mpath.exists()
    assert (primary / "feature.txt").is_file() and (primary / "raced_commit.txt").is_file()

    # --- Case B (Negative Bounds Test): base always moves -> fails after <= 2 retries, no stale lock ---
    primary2 = _init_git_repo(tmp_path / "primary_bound", branch="main")
    wt2 = tmp_path / "wt_bound"
    _git(primary2, "worktree", "add", str(wt2), "-b", "feat/retry-bound")
    (wt2 / "b.txt").write_text("bound\n", encoding="utf-8")
    _git(wt2, "add", "b.txt")
    _git(wt2, "commit", "--no-gpg-sign", "-m", "feat: bound")

    _seed_brigade_json(primary2, base_branch="main")
    _seed_slice_file(primary2, "retry-bound", _make_ticket("retry-bound", worktree_path=str(wt2)), current_state=CycleState.STAGING)

    mpath2 = locks.merge_lock_path(primary2)
    locked_is_ancestor_calls = {"count": 0}

    def _always_diverged_run(cmd: List[str], cwd: Optional[Path] = None, timeout: Optional[int] = None) -> Tuple[int, str, str]:
        if cmd[:3] == ["git", "merge-base", "--is-ancestor"] and mpath2.is_file():
            locked_is_ancestor_calls["count"] += 1
            return 1, "", ""  # pretend base moved every time inside lock
        return real_run(cmd, cwd=cwd, timeout=timeout) if timeout is not None else real_run(cmd, cwd=cwd)

    monkeypatch.setattr(brigade_fsm_mod, "run_command", _always_diverged_run)
    fsm_b = BrigadeFSM(primary2, slice_id="retry-bound")
    monkeypatch.setattr(fsm_b, "_run_radar_rescan", lambda: None)
    monkeypatch.setattr(fsm_b, "_run_hermetic_verification", lambda work_dir=None: (True, "ok"))

    ok2, msg2 = fsm_b.finish_slice(open_pr=False, offline=True)
    assert ok2 is False
    assert 1 <= locked_is_ancestor_calls["count"] <= 3, f"Expected <=2 retries (<=3 attempts), got {locked_is_ancestor_calls['count']}"
    assert not mpath2.exists(), "Retry exhaustion must leave zero stale merge.lock"
    assert (primary2 / ".edge" / "slices" / "retry-bound.json").is_file(), "Failed landing must not unlink slice"


def test_rebase_conflict_escalates_only_conflicting_slice_outside_merge_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Negative test (Failure Rollback): rebase conflict aborts rebase, escalates alpha unlocked, leaves beta intact."""
    from tools.brigade import locks

    primary = _init_git_repo(tmp_path / "primary", branch="main")
    (primary / "shared.txt").write_text("line 1\n", encoding="utf-8")
    _git(primary, "add", "shared.txt")
    _git(primary, "commit", "--no-gpg-sign", "-m", "base shared.txt")

    wt_alpha = tmp_path / "wt_alpha"
    _git(primary, "worktree", "add", str(wt_alpha), "-b", "feat/alpha-conflict")
    (wt_alpha / "shared.txt").write_text("alpha conflicting line\n", encoding="utf-8")
    _git(wt_alpha, "add", "shared.txt")
    _git(wt_alpha, "commit", "--no-gpg-sign", "-m", "feat: alpha edit")

    # Conflicting commit on main
    (primary / "shared.txt").write_text("main conflicting line\n", encoding="utf-8")
    _git(primary, "add", "shared.txt")
    _git(primary, "commit", "--no-gpg-sign", "-m", "main edit")

    _seed_brigade_json(primary, base_branch="main")
    _seed_slice_file(primary, "alpha-conflict", _make_ticket("alpha-conflict", worktree_path=str(wt_alpha)), current_state=CycleState.STAGING)
    beta_file = _seed_slice_file(primary, "beta-clean", _make_ticket("beta-clean"), current_state=CycleState.STAGING)
    beta_before = beta_file.read_bytes()

    fsm_a = BrigadeFSM(primary, slice_id="alpha-conflict")
    ok, _ = fsm_a.finish_slice(open_pr=False, offline=True)
    assert ok is False
    assert not locks.merge_lock_path(primary).exists()
    assert BrigadeFSM(primary, slice_id="alpha-conflict").state.current_state == CycleState.PAUSED
    assert (primary / ".edge" / "slices" / "alpha-conflict.checkpoint.json").is_file()
    assert beta_file.read_bytes() == beta_before


def test_finish_slice_pr_is_lock_free_while_merge_lock_held(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """finish-slice --pr NEVER acquires or blocks on merge.lock (even while another slice holds merge.lock)."""
    from tools.brigade import locks
    from tools.brigade import ship_prep

    repo = _init_git_repo(tmp_path / "repo", branch="main")
    _seed_brigade_json(repo, base_branch="main")
    ticket = _make_ticket("pr-slice", issue_number=70, parent_issue=52)
    _seed_slice_file(
        repo,
        "pr-slice",
        ticket,
        current_state=CycleState.STAGING,
        examiner_receipt=ExaminerReceipt(verdict="PASS", summary="ok", ticket_id=ticket.ticket_id),
    )

    # Another slice actively holds merge.lock with a live PID
    assert locks.acquire_merge_lock(repo, "other-landing", wait_seconds=0.05).acquired is True
    mpath = locks.merge_lock_path(repo)

    class _FakeShipRes:
        door_type = "Two-way"
        blast_radius = {"one_way_reasons": []}
        pr_body = "PR body"

    monkeypatch.setattr(ship_prep, "prepare_ship_payload", lambda *a, **kw: (True, _FakeShipRes(), ""))

    def _fake_pr_run(cmd: List[str], cwd: Optional[Path] = None, timeout: Optional[int] = None) -> Tuple[int, str, str]:
        if cmd[:2] == ["git", "push"]:
            return 0, "", ""
        if cmd[:3] == ["gh", "pr", "create"]:
            return 0, "https://github.com/org/repo/pull/123\n", ""
        return 0, "", ""

    monkeypatch.setattr(brigade_fsm_mod, "run_command", _fake_pr_run)

    fsm = BrigadeFSM(repo, slice_id="pr-slice")
    ok, msg = fsm.finish_slice(open_pr=True, auto_merge_two_way=False, offline=True)
    assert ok is True, f"finish_slice --pr must not block on merge.lock: {msg}"
    assert mpath.is_file()
    assert json.loads(mpath.read_text(encoding="utf-8"))["slice_id"] == "other-landing"
    locks.release_merge_lock(repo, "other-landing")


def test_real_two_slice_git_e2e_landing_with_auto_rebase_and_clean_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real 2-slice git E2E: alpha lands, beta auto-rebases onto alpha's commit, lands ff-only, slices empty."""
    from tools.brigade import locks

    primary = _init_git_repo(tmp_path / "primary", branch="main")
    stage_branches = {"integration": "main", "staging": "staging"}
    _seed_brigade_json(
        primary,
        base_branch="main",
        stage_branches=stage_branches,
        stations={"coder": Station(role="coder", conversation_id="cid-e2e").to_dict()},
    )

    ok_a, wt_a_str, err_a = worktree_git.acquire_git_worktree(primary, "feat/alpha-e2e", base_branch="main")
    assert ok_a, err_a
    ok_b, wt_b_str, err_b = worktree_git.acquire_git_worktree(primary, "feat/beta-e2e", base_branch="main")
    assert ok_b, err_b
    wt_a, wt_b = Path(wt_a_str), Path(wt_b_str)

    (wt_a / "alpha_feature.py").write_text("ALPHA = 1\n", encoding="utf-8")
    _git(wt_a, "add", "alpha_feature.py")
    _git(wt_a, "commit", "--no-gpg-sign", "-m", "feat: alpha e2e")

    (wt_b / "beta_feature.py").write_text("BETA = 2\n", encoding="utf-8")
    _git(wt_b, "add", "beta_feature.py")
    _git(wt_b, "commit", "--no-gpg-sign", "-m", "feat: beta e2e")

    gate_log = TransitionLog(
        from_state="GATE",
        to_state="REVIEW",
        timestamp=datetime.now(timezone.utc).isoformat(),
        success=True,
        message="Gate passed",
        details={},
    )
    t_a = _make_ticket("alpha-e2e", branch_name="feat/alpha-e2e", worktree_path=str(wt_a), issue_number=53, parent_issue=52)
    t_b = _make_ticket("beta-e2e", branch_name="feat/beta-e2e", worktree_path=str(wt_b), issue_number=54, parent_issue=52)
    _seed_slice_file(
        primary, "alpha-e2e", t_a, current_state=CycleState.STAGING,
        examiner_receipt=ExaminerReceipt(verdict="PASS", summary="alpha pass", ticket_id=t_a.ticket_id),
        history=[gate_log],
    )
    _seed_slice_file(
        primary, "beta-e2e", t_b, current_state=CycleState.STAGING,
        examiner_receipt=ExaminerReceipt(verdict="PASS", summary="beta pass", ticket_id=t_b.ticket_id),
        history=[gate_log],
    )

    # Land alpha first
    fsm_a = BrigadeFSM(primary, slice_id="alpha-e2e")
    monkeypatch.setattr(fsm_a, "_run_radar_rescan", lambda: None)
    monkeypatch.setattr(fsm_a, "_run_hermetic_verification", lambda work_dir=None: (True, "ok"))
    ok_fin_a, msg_a = fsm_a.finish_slice(open_pr=False, offline=True)
    assert ok_fin_a is True, msg_a
    assert (primary / "alpha_feature.py").is_file()

    # Land beta second -> MUST auto-rebase onto alpha's commit on main & ff-merge!
    fsm_b = BrigadeFSM(primary, slice_id="beta-e2e")
    monkeypatch.setattr(fsm_b, "_run_radar_rescan", lambda: None)
    monkeypatch.setattr(fsm_b, "_run_hermetic_verification", lambda work_dir=None: (True, "ok"))
    ok_fin_b, msg_b = fsm_b.finish_slice(open_pr=False, offline=True)
    assert ok_fin_b is True, msg_b

    # Both commits landed linearly, .edge/slices/ empty, zero locks left, valid history
    assert (primary / "alpha_feature.py").is_file()
    assert (primary / "beta_feature.py").is_file()
    merge_commits = _git(primary, "rev-list", "--merges", "HEAD")
    assert merge_commits == "", f"Expected linear ff-only history, got merges: {merge_commits}"
    assert slice_store.list_active_slices(primary) == []
    assert not locks.merge_lock_path(primary).exists()

    raw_brigade = json.loads((primary / ".edge" / "brigade.json").read_text(encoding="utf-8"))
    assert raw_brigade["stage_branches"] == stage_branches
    state = BrigadeState.from_dict(raw_brigade)
    finalized_ids = {h.details.get("slice_id") for h in state.history if isinstance(h.details, dict)}
    assert {"alpha-e2e", "beta-e2e"}.issubset(finalized_ids)


# ---------------------------------------------------------------------------
# 3. Exclusive Live QA Slot & Single-Choke Auto-Release
# ---------------------------------------------------------------------------


def _prep_gate_to_qa_fsm(
    repo: Path,
    slice_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> BrigadeFSM:
    fsm = BrigadeFSM(repo, slice_id=slice_id)
    monkeypatch.setattr(fsm, "guard_gate_to_next", lambda: (True, "gate passed", {}))
    monkeypatch.setattr(fsm, "_run_qa_db_drift_preflight", lambda: (True, "db clean"))
    return fsm


def test_gate_to_qa_acquires_qa_lock_blocks_second_slice_and_allows_parallel_qa_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """GATE -> QA acquires qa.lock; 2nd slice fails fast (stays GATE, exit 1); --allow-parallel-qa bypasses."""
    from tools.brigade import locks

    repo = tmp_path / "repo"
    repo.mkdir()
    _seed_brigade_json(repo, base_branch="main")
    _seed_slice_file(repo, "alpha", _make_ticket("alpha", require_qa=True), current_state=CycleState.GATE)
    _seed_slice_file(repo, "beta", _make_ticket("beta", require_qa=True), current_state=CycleState.GATE)

    # Parser accepts --allow-parallel-qa on advance subcommand
    parser = build_parser()
    assert getattr(parser.parse_args(["advance", str(repo), "--slice", "beta"]), "allow_parallel_qa", None) is False
    assert parser.parse_args(["advance", str(repo), "--slice", "beta", "--allow-parallel-qa"]).allow_parallel_qa is True

    # 1. alpha enters QA -> acquires qa.lock
    fsm_a = _prep_gate_to_qa_fsm(repo, "alpha", monkeypatch)
    ok_a, st_a, _ = fsm_a.advance()
    assert ok_a is True and st_a == CycleState.QA
    qpath = locks.qa_lock_path(repo)
    assert qpath.is_file()
    assert json.loads(qpath.read_text(encoding="utf-8"))["slice_id"] == "alpha"

    # 2. beta blocked via CLI (exit 1, names alpha, remains in GATE)
    monkeypatch.setattr(BrigadeFSM, "guard_gate_to_next", lambda self: (True, "gate passed", {}))
    monkeypatch.setattr(BrigadeFSM, "_run_qa_db_drift_preflight", lambda self: (True, "db clean"))
    rc_deny, out_deny, err_deny = _run_cli(["advance", str(repo), "--slice", "beta"], capsys)
    assert rc_deny == 1
    assert "alpha" in f"{out_deny}\n{err_deny}"
    assert BrigadeFSM(repo, slice_id="beta").state.current_state == CycleState.GATE
    assert json.loads(qpath.read_text(encoding="utf-8"))["slice_id"] == "alpha"

    # 3. beta with --allow-parallel-qa enters QA cleanly WITHOUT stealing alpha's qa.lock
    rc_par, _, _ = _run_cli(["advance", str(repo), "--slice", "beta", "--allow-parallel-qa"], capsys)
    assert rc_par == 0
    assert BrigadeFSM(repo, slice_id="beta").state.current_state == CycleState.QA
    assert json.loads(qpath.read_text(encoding="utf-8"))["slice_id"] == "alpha"

    # 4. Owner-checked auto-release: beta leaving QA MUST NOT delete alpha's qa.lock!
    fsm_b = BrigadeFSM(repo, slice_id="beta")
    fsm_b.advance(force=True)
    assert qpath.is_file()
    assert json.loads(qpath.read_text(encoding="utf-8"))["slice_id"] == "alpha"


@pytest.mark.parametrize(
    "exit_path",
    [
        "qa_to_review",
        "qa_to_polish",
        "qa_force_advance",
        "qa_escalate",
        "qa_pause",
        "qa_abort",
        "qa_rollback_stagnated",
    ],
)
def test_transition_auto_releases_qa_lock_across_all_exit_paths(
    exit_path: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Single-choke _transition(from==QA) releases qa.lock across all 7 exit paths (B4)."""
    from tools.brigade import locks

    repo = tmp_path / "repo"
    repo.mkdir()
    _seed_brigade_json(repo, base_branch="main")
    _seed_slice_file(repo, "alpha-qa", _make_ticket("alpha-qa", require_qa=True), current_state=CycleState.QA)
    assert locks.acquire_qa_lock(repo, "alpha-qa").acquired is True
    qpath = locks.qa_lock_path(repo)
    assert qpath.is_file()

    monkeypatch.setattr(brigade_fsm_mod, "run_command", lambda cmd, cwd=None, timeout=None: (0, "", ""))
    fsm = BrigadeFSM(repo, slice_id="alpha-qa")

    if exit_path == "qa_to_review":
        monkeypatch.setattr(fsm, "guard_qa_to_review", lambda: (True, "proof ok", {}))
        ok, st, _ = fsm.advance()
        assert ok is True and st == CycleState.REVIEW
    elif exit_path == "qa_to_polish":
        monkeypatch.setattr(fsm, "guard_qa_to_review", lambda: (False, "critical ux bug", {"critical_count": 1}))
        ok, st, _ = fsm.advance()
        assert ok is False and st == CycleState.POLISH
    elif exit_path == "qa_force_advance":
        monkeypatch.setattr(fsm, "guard_qa_to_review", lambda: (False, "bypassed", {}))
        ok, st, _ = fsm.advance(force=True)
        assert ok is True and st == CycleState.REVIEW
    elif exit_path == "qa_escalate":
        fsm.escalate("blocked in qa")
        assert fsm.state.current_state == CycleState.PAUSED
    elif exit_path == "qa_pause":
        fsm.pause("CONTEXT_LIMIT")
        assert fsm.state.current_state == CycleState.PAUSED
    elif exit_path == "qa_abort":
        fsm.abort("aborted in qa")
        assert fsm.state.current_state == CycleState.IDLE
    elif exit_path == "qa_rollback_stagnated":
        fsm.rollback_stagnated("stagnated in qa")
        assert fsm.state.current_state == CycleState.IDLE

    assert not qpath.exists(), f"qa.lock MUST be auto-released on exit path '{exit_path}'"


def test_gate_to_qa_auto_reclaims_orphaned_qa_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GATE -> QA auto-reclaims an orphaned qa.lock whose holder left QA or disappeared."""
    from tools.brigade import locks

    repo = tmp_path / "repo"
    repo.mkdir()
    _seed_brigade_json(repo, base_branch="main")
    _seed_slice_file(repo, "alpha", _make_ticket("alpha", require_qa=True), current_state=CycleState.REVIEW)
    _seed_slice_file(repo, "beta", _make_ticket("beta", require_qa=True), current_state=CycleState.GATE)

    qpath = locks.qa_lock_path(repo)
    _write_json(qpath, {"slice_id": "alpha", "acquired_at": datetime.now(timezone.utc).isoformat()})

    fsm_b = _prep_gate_to_qa_fsm(repo, "beta", monkeypatch)
    ok_b, st_b, _ = fsm_b.advance()
    assert ok_b is True and st_b == CycleState.QA
    assert json.loads(qpath.read_text(encoding="utf-8"))["slice_id"] == "beta"


# ---------------------------------------------------------------------------
# 4. S2 Examiner Advisories ([STALE] hint on conflict + triage base_branch)
# ---------------------------------------------------------------------------


def test_slice_guards_stale_conflict_hint_on_overlap_and_identity_deny(tmp_path: Path) -> None:
    """_check_file_overlaps & _check_identity_conflict include [STALE] + brigade abort hint when >24h idle."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _seed_brigade_json(repo, base_branch="main")

    stale_ts = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat()
    fresh_ts = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()

    t_stale = _make_ticket(
        "stale-owner",
        branch_name="feat/stale-owner",
        issue_number=91,
        expected_files=["src/stale_shared.py"],
        target_file="src/stale_shared.py",
    )
    t_fresh = _make_ticket(
        "fresh-owner",
        branch_name="feat/fresh-owner",
        issue_number=92,
        expected_files=["src/fresh_shared.py"],
        target_file="src/fresh_shared.py",
    )
    _seed_slice_file(repo, "stale-owner", t_stale, current_state=CycleState.SURGERY, updated_at=stale_ts)
    _seed_slice_file(repo, "fresh-owner", t_fresh, current_state=CycleState.SURGERY, updated_at=fresh_ts)

    # 1. File overlap against stale slice includes [STALE] + brigade abort --slice stale-owner
    res_ov = slice_guards.admit_and_claim_slice(
        repo, "challenger-ov", branch_name="feat/challenger-ov", expected_files=["src/stale_shared.py"]
    )
    assert res_ov.allowed is False
    assert "[STALE]" in res_ov.reason
    assert "brigade abort" in res_ov.reason
    assert "--slice stale-owner" in res_ov.reason

    # 2. Identity conflict (duplicate issue/branch/id) against stale slice includes [STALE] + abort hint
    res_id = slice_guards.admit_and_claim_slice(
        repo, "challenger-id", branch_name="feat/challenger-id", issue_number=91, expected_files=["src/other.py"]
    )
    assert res_id.allowed is False
    assert "[STALE]" in res_id.reason
    assert "brigade abort" in res_id.reason
    assert "--slice stale-owner" in res_id.reason

    # 3. Conflict against fresh (<24h) slice does NOT tag [STALE]
    res_fresh = slice_guards.admit_and_claim_slice(
        repo, "challenger-fr", branch_name="feat/challenger-fr", expected_files=["src/fresh_shared.py"]
    )
    assert res_fresh.allowed is False
    assert "[STALE]" not in res_fresh.reason


def test_guard_triage_to_surgery_forwards_base_branch_to_acquire_worktree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """guard_triage_to_surgery forwards base_branch=self.state.base_branch or None to acquire_worktree."""
    from tools.brigade.fsm_ops import guards_entry

    repo = _init_git_repo(tmp_path / "repo", branch="development")
    _seed_brigade_json(repo, base_branch="development")
    ticket = _make_ticket("triage-base", worktree_path=None)
    _seed_slice_file(repo, "triage-base", ticket, current_state=CycleState.TRIAGE, base_branch="development")

    monkeypatch.setattr(guards_entry, "should_lease_worktree", lambda _r: True)
    seen_kwargs: List[Dict[str, Any]] = []

    def _spy_acquire(*args: Any, **kwargs: Any) -> Tuple[bool, str, str]:
        seen_kwargs.append(dict(kwargs))
        return True, str(tmp_path / "leased-triage-wt"), ""

    monkeypatch.setattr(brigade_fsm_mod, "acquire_worktree", _spy_acquire)

    fsm = BrigadeFSM(repo, slice_id="triage-base")
    ok, msg, _ = fsm.guard_triage_to_surgery()
    assert ok is True, msg
    assert seen_kwargs and seen_kwargs[0].get("base_branch") == "development"


# ---------------------------------------------------------------------------
# 5. Ontology & Docs Sync (CONTEXT.md, DOMAIN.md, SKILL.md)
# ---------------------------------------------------------------------------


def test_context_and_brigade_domain_ontology_sync_and_drift_clean() -> None:
    """CONTEXT.md & docs/brigade/DOMAIN.md register multi-slice concepts/invariants and pass validate_ontology."""
    ctx_text = (ROOT_DIR / "CONTEXT.md").read_text(encoding="utf-8-sig")
    context_globs, context_concepts = parse_context_glossary(ctx_text)
    required_concepts = {
        "per-slice-state-store": "tools/brigade/slice_store.py",
        "slice-admission-guard": "tools/brigade/slice_guards.py",
        "self-healing-file-locks": "tools/brigade/locks.py",
    }
    for concept, rel_mod in required_concepts.items():
        assert concept in context_concepts, f"CONTEXT.md Closed Concept Glossary missing '{concept}'"
        assert rel_mod in ctx_text, f"CONTEXT.md missing path '{rel_mod}' for '{concept}'"

    assert matches_tracked_paths(
        list(required_concepts.values()),
        context_globs["brigade"],
    ) == list(required_concepts.values()), "CONTEXT.md brigade Domain Map must own slice_store/slice_guards/locks"

    domain_text = (ROOT_DIR / "docs" / "brigade" / "DOMAIN.md").read_text(encoding="utf-8-sig")
    brigade_doc = parse_canonical_domain_doc(
        domain_text, doc_path="docs/brigade/DOMAIN.md", fallback_domain="brigade"
    )
    assert set(required_concepts.keys()).issubset(set(brigade_doc.concepts))
    assert "- **[INV-BRIGADE-SLICE-ISOLATION]**" in domain_text
    assert "- **[INV-BRIGADE-LOCK-HYGIENE]**" in domain_text
    assert ".edge/" not in domain_text, "docs/brigade/DOMAIN.md must remain drift-clean (no .edge/ path leaks)"

    report = validate_ontology(ROOT_DIR)
    assert not report.skipped
    assert not report.has_errors, f"validate_ontology errors: {report.issues}"
    assert report.issues == [], f"Expected 0 ontology issues, got: {report.issues}"


@pytest.mark.parametrize(
    "skill_rel",
    [
        "skills/edge-brigade/SKILL.md",
        "skills/edge-orchestrator/SKILL.md",
    ],
)
def test_skills_document_multislice_cli_flags_and_cap_config(skill_rel: str) -> None:
    """skills/edge-brigade/SKILL.md and skills/edge-orchestrator/SKILL.md document multi-slice flags & cap."""
    text = (ROOT_DIR / skill_rel).read_text(encoding="utf-8-sig")
    for token in ("--slice", "--allow-overlap", "--allow-parallel-qa", "max_active_slices"):
        assert token in text, f"{skill_rel} missing multi-slice documentation token '{token}'"
