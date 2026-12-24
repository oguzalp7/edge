#!/usr/bin/env python3
"""RED Unit & Contract Tests for Slice 1 (#53: multislice-store-cli).

Covers all Slice 1 contracts from Epic #52 (`multi-session-brigade-draft.md`):
1. Shared stdlib lockfile primitives in `tools.common.fs` (`reap_stale_lock`,
   `acquire_lockfile`, `file_lock`, `locked_update_json`), re-exports & lazy
   delegation in `tools.brigade.guard.station_store` (<50ms, stdlib-only), and
   locked raw-dict RMW on `.edge/brigade.json` preserving unknown keys
   (`stage_branches`) under `.edge/locks/brigade.lock`.
2. `MachineConfig.max_active_slices` (default 4, safe coercion) &
   `get_max_active_slices()` precedence (`EDGE_MAX_ACTIVE_SLICES` > `machine.json` > 4).
3. Per-slice storage in `<primary-repo>/.edge/slices/<slice-id>.json` and
   `<slice-id>.checkpoint.json`, primary root anchoring via `resolve_target_repo_root`,
   unbound/IDLE legacy `state_file`/`checkpoint_file` vs slice-bound rebinding,
   and concurrent slice isolation (`alpha` vs `beta`, including pause/resume).
4. Idempotent write-path-only legacy migration of `.edge/brigade.json` (+ `PAUSED`
   `.edge/checkpoint.json`) into `.edge/slices/` while preserving `base_branch`,
   `stations`, `history`, and `stage_branches`.
5. 3-tier `--slice` resolver (`resolve_slice_ref`: Tier 1 `--slice`, Tier 2
   `EDGE_SLICE_ID` / worktree CWD or arg, Tier 3 exact-1 fallback), subcommand-only
   `--slice` across all 16 commands preserving `cli_guard.py`, fail-closed exit 1 on
   ambiguous `>=2` slices, and `--slice <slug>` emission in `start-slice`,
   `ticket --prompt`, `SWARM_RELAY`, and all `station_prompts_*.py` builders.
6. Unified terminal cleanup (`finalize_slice_record`) across local `finish_slice`,
   `abort`, `rollback_stagnated`, `confirm_merge`, and `_reset_after_slice_finish`:
   unlinking `.edge/slices/<id>.json` + `.checkpoint.json` and appending valid
   `TransitionLog`-deserializable `GATE` + terminal entries with metadata in `details`.
7. Multi-slice `status` dashboard (human / JSON / TOON with `active_slices`),
   `>24h` `[STALE]` flagging with non-destructive `brigade abort` hint, and
   `status --slice <id>` single-slice detail card.
8. Read-only downstream readers (`ship/brigade_snapshot.py`, `ship/tracker_refs.py`,
   `distill/harvester_matching.py`) with legacy fallback and zero migration mutation,
   plus `guard/afk_guard.py` denying AFK mutations to `.edge/slices/` & `.edge/locks/`.

Explicit Seam Contracts (for CODER implementation):
- `tools.common.fs`:
    - `reap_stale_lock(lock_path: Path, stale_ttl: float) -> bool`
    - `acquire_lockfile(lock_path: Path, stale_ttl: float = 5.0, timeout: float = 0.05) -> bool`
    - `file_lock(lock_path: Path, stale_ttl: float = 5.0, timeout: float = 5.0) -> Iterator[bool]`
    - `locked_update_json(target_path: Path, updater: Callable[[Dict[str, Any]], Dict[str, Any]], *, lock_path: Optional[Path] = None, default: Optional[Dict[str, Any]] = None) -> Dict[str, Any]`
- `tools.common.env`:
    - `MachineConfig.max_active_slices: int = 4`
    - `get_max_active_slices() -> int`
- `tools.brigade.slice_store`:
    - `resolve_slice_ref(repo_root: Path, slice_ref: Optional[str] = None, *, cwd: Optional[Path] = None, raw_repo_arg: Optional[Path] = None) -> Optional[str]`
    - `finalize_slice_record(repo_root: Path, slice_id: str, state: BrigadeState, message: str, *, from_state: Optional[str] = None, to_state: str = "IDLE", outcome: Optional[str] = None) -> None`
- `tools.brigade.fsm.BrigadeFSM`:
    - `__init__(self, target_repo_path=None, target_repo=None, *, slice_id: Optional[str] = None, auto_resolve: bool = True)`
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

import tools.brigade.cli as brigade_cli
from tools.brigade.cli_ops.lifecycle_cmds import _print_handoff_banner
from tools.brigade.cli_ops.parser import build_parser, dispatch_command
import tools.brigade.fsm as brigade_fsm_mod
from tools.brigade.fsm import BrigadeFSM
from tools.brigade.guard import afk_guard, cli_guard, station_store
from tools.brigade.models import (
    BrigadeState,
    Checkpoint,
    CycleState,
    ExaminerReceipt,
    ReviewFinding,
    Station,
    Ticket,
    TransitionLog,
)
from tools.brigade.ship import brigade_snapshot, tracker_refs
from tools.brigade import (
    station_prompts_coder,
    station_prompts_plan,
    station_prompts_qa,
    station_prompts_review,
    station_prompts_surgeon,
)
from tools.common import env as common_env
from tools.common import fs as common_fs
from tools.distill import harvester_matching


# ---------------------------------------------------------------------------
# Hermetic Fixture & Test Helpers
# ---------------------------------------------------------------------------

SLICE_16_COMMANDS: Tuple[str, ...] = (
    "advance",
    "ticket",
    "prompt",
    "add-finding",
    "clear-findings",
    "seal-review",
    "seal-refactor",
    "finish-slice",
    "confirm-merge",
    "abort",
    "escalate",
    "release",
    "pause",
    "resume",
    "status",
    "graph",
)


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
    _git(repo_dir, "config", "user.email", "multislice-test@example.com")
    _git(repo_dir, "config", "user.name", "Multislice Test")
    (repo_dir / "README.md").write_text("# Multislice Test Repo\n", encoding="utf-8")
    _git(repo_dir, "add", "README.md")
    _git(repo_dir, "commit", "--no-gpg-sign", "-m", "chore: initial commit")
    return repo_dir


def _make_ticket(
    slug: str = "alpha-api",
    *,
    ticket_id: Optional[str] = None,
    track: str = "feature",
    branch_name: Optional[str] = None,
    worktree_path: Optional[str] = None,
    issue_number: Optional[int] = None,
    parent_issue: Optional[int] = None,
    target_file: str = "tools/brigade/slice_store.py",
    tracker_offline: bool = True,
) -> Ticket:
    eff_tid = ticket_id or f"TICK-{track.upper()[:4]}-{slug.upper()}"
    eff_branch = branch_name or f"{'feat' if track == 'feature' else 'refactor'}/{slug}"
    return Ticket(
        ticket_id=eff_tid,
        track=track,
        domain=slug,
        rule_id=f"SLICE-{slug.upper()[:12]}",
        severity="NORMAL",
        target_file=target_file,
        line_number=1,
        fingerprint=f"slice-{slug}",
        description=f"Live slice: {slug}",
        suggested_fix=f"Implement slice {slug}",
        branch_name=eff_branch,
        test_seam_command="uv run --with pytest pytest tests/test_brigade_multislice.py -q",
        worktree_path=worktree_path,
        issue_number=issue_number,
        parent_issue=parent_issue,
        tracker_offline=tracker_offline,
    )


def _write_json(path: Path, data: Dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def _seed_brigade_json(
    repo: Path,
    *,
    base_branch: str = "main",
    current_state: str = "IDLE",
    active_ticket: Optional[Dict[str, Any]] = None,
    active_branch: Optional[str] = None,
    active_worktree: Optional[str] = None,
    stations: Optional[Dict[str, Any]] = None,
    review_findings: Optional[List[Dict[str, Any]]] = None,
    examiner_receipt: Optional[Dict[str, Any]] = None,
    history: Optional[List[Dict[str, Any]]] = None,
    stage_branches: Optional[Dict[str, str]] = None,
    extra_keys: Optional[Dict[str, Any]] = None,
) -> Path:
    now_iso = datetime.now(timezone.utc).isoformat()
    payload: Dict[str, Any] = {
        "version": "1.0.0",
        "repo_path": str(repo),
        "base_branch": base_branch,
        "current_state": current_state,
        "active_ticket": active_ticket,
        "active_branch": active_branch,
        "active_worktree": active_worktree,
        "stations": stations or {},
        "review_findings": review_findings or [],
        "examiner_receipt": examiner_receipt,
        "history": history or [],
        "blocked_reason": None,
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    if stage_branches is not None:
        payload["stage_branches"] = stage_branches
    if extra_keys:
        payload.update(extra_keys)
    return _write_json(repo / ".edge" / "brigade.json", payload)


def _seed_slice_file(
    repo: Path,
    slice_id: str,
    ticket: Ticket,
    *,
    current_state: CycleState = CycleState.RED_TEST,
    base_branch: str = "main",
    updated_at: Optional[str] = None,
    review_findings: Optional[List[ReviewFinding]] = None,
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
        review_findings=list(review_findings or []),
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


def _extract_active_slices_map(payload: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Normalize active_slices payload whether serialized as list[dict] or dict[id, dict]."""
    raw = payload.get("active_slices")
    if isinstance(raw, dict):
        return {str(k): v for k, v in raw.items() if isinstance(v, dict)}
    if isinstance(raw, list):
        mapped: Dict[str, Dict[str, Any]] = {}
        for item in raw:
            if isinstance(item, dict):
                sid = str(item.get("slice_id") or item.get("id") or item.get("slug") or "")
                if sid:
                    mapped[sid] = item
        return mapped
    return {}


def _build_minimal_argv_for_command(cmd: str, repo: Path, slice_ref: str) -> List[str]:
    repo_s = str(repo)
    extra_map: Dict[str, List[str]] = {
        "prompt": ["--role", "coder"],
        "add-finding": [
            "--axis", "standards", "--severity", "WARNING",
            "--file", "tools/brigade/slice_store.py", "--rule", "RULE-TEST", "--desc", "desc",
        ],
        "seal-review": ["--verdict", "PASS", "--summary", "all green"],
        "escalate": ["--reason", "need captain decision"],
        "release": ["--decision", "proceed"],
    }
    return [cmd, repo_s, *extra_map.get(cmd, []), "--slice", slice_ref]


# ---------------------------------------------------------------------------
# 1. Shared Stdlib Lockfile & Locked Raw-Dict RMW (tools/common/fs.py + station_store.py)
# ---------------------------------------------------------------------------


def test_common_fs_lockfile_acquire_contention_and_stale_reap(tmp_path: Path) -> None:
    """tools.common.fs exports acquire_lockfile and reap_stale_lock with TTL staleness reaping."""
    lock_path = tmp_path / ".edge" / "locks" / "test.lock"

    assert common_fs.acquire_lockfile(lock_path, stale_ttl=5.0, timeout=0.05) is True
    assert lock_path.is_file()
    assert str(os.getpid()) in lock_path.read_text(encoding="utf-8")

    # Fresh lock blocks concurrent acquisition and resists reaping
    assert common_fs.reap_stale_lock(lock_path, 5.0) is False
    assert common_fs.acquire_lockfile(lock_path, stale_ttl=5.0, timeout=0.03) is False
    assert lock_path.is_file()

    # Backdate mtime past stale_ttl -> reap_stale_lock removes it & acquire succeeds
    old_mtime = time.time() - 30.0
    os.utime(lock_path, (old_mtime, old_mtime))
    assert common_fs.reap_stale_lock(lock_path, 5.0) is True
    assert not lock_path.exists()

    # Missing lock reap is safely idempotent
    assert common_fs.reap_stale_lock(lock_path, 5.0) is True

    # Stale lock is automatically reaped inside acquire_lockfile
    lock_path.write_text("999999", encoding="utf-8")
    os.utime(lock_path, (old_mtime, old_mtime))
    assert common_fs.acquire_lockfile(lock_path, stale_ttl=5.0, timeout=0.05) is True
    assert lock_path.is_file()
    lock_path.unlink()


def test_common_fs_file_lock_context_releases_on_normal_and_error_exit(tmp_path: Path) -> None:
    """file_lock creates lockfile inside context and always cleans up on normal or exception exit."""
    lock_path = tmp_path / ".edge" / "locks" / "ctx.lock"

    with common_fs.file_lock(lock_path, stale_ttl=5.0, timeout=0.5):
        assert lock_path.is_file()
    assert not lock_path.exists()

    with pytest.raises(RuntimeError, match="boom"):
        with common_fs.file_lock(lock_path, stale_ttl=5.0, timeout=0.5):
            assert lock_path.is_file()
            raise RuntimeError("boom")
    assert not lock_path.exists()


def test_common_fs_locked_update_json_preserves_unknown_keys_and_rolls_back_on_error(tmp_path: Path) -> None:
    """locked_update_json performs raw-dict RMW preserving unknown keys and leaves disk intact on error."""
    target = tmp_path / ".edge" / "brigade.json"
    lock_path = tmp_path / ".edge" / "locks" / "brigade.lock"
    initial = {
        "version": "1.0.0",
        "base_branch": "main",
        "stage_branches": {"integration": "main", "staging": "staging", "production": "prod"},
        "custom_extra": {"keep": True},
        "history": [],
    }
    _write_json(target, initial)

    def _append_entry(raw: Dict[str, Any]) -> Dict[str, Any]:
        assert lock_path.is_file(), "brigade.lock must be held during raw-dict RMW"
        raw.setdefault("history", []).append({"msg": "entry-1"})
        return raw

    updated = common_fs.locked_update_json(target, _append_entry, lock_path=lock_path)
    assert not lock_path.exists()
    assert updated["stage_branches"] == initial["stage_branches"]
    assert updated["custom_extra"] == {"keep": True}
    assert len(updated["history"]) == 1

    before_error_bytes = target.read_bytes()

    def _failing_updater(raw: Dict[str, Any]) -> Dict[str, Any]:
        raw["stage_branches"] = {"corrupted": "yes"}
        raise RuntimeError("simulated updater crash")

    with pytest.raises(RuntimeError, match="simulated updater crash"):
        common_fs.locked_update_json(target, _failing_updater, lock_path=lock_path)

    # Failure rollback: original file untouched, lockfile cleaned up, no stray .tmp files
    assert target.read_bytes() == before_error_bytes
    assert not lock_path.exists()
    assert [p.name for p in target.parent.iterdir() if ".tmp" in p.name] == []


def test_common_fs_locked_update_json_concurrent_threads_preserve_stage_branches_under_brigade_lock(
    tmp_path: Path,
) -> None:
    """Concurrent locked_update_json calls under .edge/locks/brigade.lock never lose updates or stage_branches."""
    target = tmp_path / ".edge" / "brigade.json"
    lock_path = tmp_path / ".edge" / "locks" / "brigade.lock"
    stage_branches = {"integration": "main", "staging": "preprod", "production": "release"}
    _write_json(target, {"base_branch": "main", "stage_branches": stage_branches, "history": []})

    def _worker(idx: int) -> None:
        def _upd(raw: Dict[str, Any]) -> Dict[str, Any]:
            raw.setdefault("history", []).append({"worker": idx})
            return raw

        common_fs.locked_update_json(target, _upd, lock_path=lock_path)

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(_worker, i) for i in range(12)]
        for fut in futures:
            fut.result()

    final = json.loads(target.read_text(encoding="utf-8"))
    assert final["stage_branches"] == stage_branches
    seen_workers = sorted(item["worker"] for item in final["history"])
    assert seen_workers == list(range(12))
    assert not lock_path.exists()


def test_station_store_reexports_and_delegates_to_common_fs_lockfile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """station_store keeps _try_acquire_lockfile/_reap_stale_lock/_store_lock re-exports delegating to fs.py."""
    assert callable(station_store._try_acquire_lockfile)
    assert callable(station_store._reap_stale_lock)
    assert callable(station_store._store_lock)

    calls: List[str] = []
    real_reap = common_fs.reap_stale_lock
    real_acquire = common_fs.acquire_lockfile

    def _spy_reap(lock_path: Path, stale_ttl: float) -> bool:
        calls.append("reap")
        return real_reap(lock_path, stale_ttl)

    def _spy_acquire(lock_path: Path, *args: Any, **kwargs: Any) -> bool:
        calls.append("acquire")
        return real_acquire(lock_path, *args, **kwargs)

    monkeypatch.setattr(common_fs, "reap_stale_lock", _spy_reap)
    monkeypatch.setattr(common_fs, "acquire_lockfile", _spy_acquire)

    lock_p = tmp_path / ".active.lock"
    assert station_store._reap_stale_lock(lock_p, 5.0) is True
    assert station_store._try_acquire_lockfile(lock_p) is True
    lock_p.unlink(missing_ok=True)

    assert "reap" in calls, "station_store._reap_stale_lock must delegate to tools.common.fs.reap_stale_lock"
    assert "acquire" in calls, "station_store._try_acquire_lockfile must delegate to tools.common.fs.acquire_lockfile"

    store_file = tmp_path / "edge_active_stations.json"
    with station_store._store_lock(store_file):
        assert store_file.with_name(f".{store_file.name}.lock").is_file()
    assert not store_file.with_name(f".{store_file.name}.lock").exists()


def test_station_store_and_common_fs_stdlib_only_under_50ms_and_lazy_guard_import(tmp_path: Path) -> None:
    """tools.common.fs is stdlib-only, orchestrator_guard stays lazy at import, and _store_lock runs <50ms."""
    probe = (
        "import json, sys; "
        "import tools.common.fs as fs; "
        "assert hasattr(fs, 'acquire_lockfile') and hasattr(fs, 'file_lock') "
        "and hasattr(fs, 'reap_stale_lock') and hasattr(fs, 'locked_update_json'); "
        "third_party = sorted(k for k in sys.modules if k.split('.')[0] in ('yaml', 'tree_sitter', 'pytest', 'requests', 'pydantic')); "
        "print(json.dumps(third_party))"
    )
    res = subprocess.run([sys.executable, "-c", probe], cwd=str(ROOT_DIR), capture_output=True, text=True)
    assert res.returncode == 0, f"common.fs stdlib probe failed: {res.stderr}"
    assert json.loads(res.stdout.strip()) == []

    # Verify orchestrator_guard import still does not eagerly pull tools.common.*
    guard_probe = (
        "import json, sys; "
        "import tools.brigade.orchestrator_guard; "
        "loaded = sorted(k for k in sys.modules if k.startswith('tools.common')); "
        "print(json.dumps(loaded))"
    )
    res_g = subprocess.run([sys.executable, "-c", guard_probe], cwd=str(ROOT_DIR), capture_output=True, text=True)
    assert res_g.returncode == 0, f"orchestrator_guard probe failed: {res_g.stderr}"
    assert json.loads(res_g.stdout.strip()) == []

    store_file = tmp_path / "edge_active_stations.json"
    t0 = time.perf_counter()
    with station_store._store_lock(store_file):
        pass
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 50.0, f"station_store._store_lock took {elapsed_ms:.2f}ms (>= 50ms)"


# ---------------------------------------------------------------------------
# 2. MachineConfig Cap Config (tools/common/env.py)
# ---------------------------------------------------------------------------


def test_machine_config_max_active_slices_default_and_roundtrip(tmp_path: Path) -> None:
    """MachineConfig.max_active_slices defaults to 4 and round-trips via to_dict/from_dict/disk."""
    cfg_default = common_env.MachineConfig()
    assert cfg_default.max_active_slices == 4
    assert cfg_default.to_dict()["max_active_slices"] == 4

    cfg_custom = common_env.MachineConfig(max_active_slices=6)
    as_dict = cfg_custom.to_dict()
    assert as_dict["max_active_slices"] == 6
    assert common_env.MachineConfig.from_dict(as_dict).max_active_slices == 6

    cfg_path = tmp_path / "machine.json"
    common_env.save_machine_config(cfg_custom, path=cfg_path)
    loaded = common_env.load_machine_config(path=cfg_path)
    assert loaded.max_active_slices == 6


@pytest.mark.parametrize("bad_value", [0, -1, -42, "abc", "", None, True, False, 2.7, []])
def test_machine_config_max_active_slices_rejects_invalid_and_non_positive_values(bad_value: Any) -> None:
    """MachineConfig.from_dict safely rejects non-positive or non-int max_active_slices without raising."""
    cfg = common_env.MachineConfig.from_dict({"max_active_slices": bad_value})
    assert cfg.max_active_slices == 4


def test_get_max_active_slices_precedence_env_over_machine_json_over_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """get_max_active_slices() resolves EDGE_MAX_ACTIVE_SLICES > machine.json > 4."""
    monkeypatch.delenv("EDGE_MAX_ACTIVE_SLICES", raising=False)
    # Default when neither env nor machine.json exists (EDGE_HOME isolated by conftest)
    assert common_env.get_max_active_slices() == 4

    # machine.json overrides default
    common_env.save_machine_config(common_env.MachineConfig(max_active_slices=2))
    assert common_env.get_max_active_slices() == 2

    # EDGE_MAX_ACTIVE_SLICES overrides machine.json
    monkeypatch.setenv("EDGE_MAX_ACTIVE_SLICES", "7")
    assert common_env.get_max_active_slices() == 7


@pytest.mark.parametrize("bad_env", ["0", "-3", "not-an-int", "  "])
def test_get_max_active_slices_invalid_env_falls_back_to_machine_json_and_default(
    bad_env: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Invalid EDGE_MAX_ACTIVE_SLICES falls back cleanly to machine.json (or default 4)."""
    common_env.save_machine_config(common_env.MachineConfig(max_active_slices=3))
    monkeypatch.setenv("EDGE_MAX_ACTIVE_SLICES", bad_env)
    assert common_env.get_max_active_slices() == 3

    # Remove machine.json -> falls back to 4
    common_env.get_machine_config_path().unlink(missing_ok=True)
    assert common_env.get_max_active_slices() == 4


# ---------------------------------------------------------------------------
# 3. Per-Slice Storage & Primary Root Anchoring (slice_store.py + FsmCoreMixin)
# ---------------------------------------------------------------------------


def test_unbound_idle_fsm_keeps_legacy_state_and_checkpoint_paths(tmp_path: Path) -> None:
    """Unbound/IDLE BrigadeFSM keeps legacy state_file and checkpoint_file paths (M13)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _seed_brigade_json(repo, current_state="IDLE")

    fsm = BrigadeFSM(repo)
    assert fsm.state_file.resolve() == (repo / ".edge" / "brigade.json").resolve()
    assert fsm.checkpoint_file.resolve() == (repo / ".edge" / "checkpoint.json").resolve()
    assert getattr(fsm, "slice_id", None) is None

    # auto_resolve=False stays unbound even when active slices exist
    _seed_slice_file(repo, "alpha", _make_ticket("alpha"))
    unbound = BrigadeFSM(repo, auto_resolve=False)
    assert unbound.state_file.resolve() == (repo / ".edge" / "brigade.json").resolve()
    assert unbound.checkpoint_file.resolve() == (repo / ".edge" / "checkpoint.json").resolve()
    assert getattr(unbound, "slice_id", None) is None


def test_slice_bound_fsm_rebinds_state_and_checkpoint_paths_and_persists_atomically(tmp_path: Path) -> None:
    """Starting/binding a slice persists atomically to .edge/slices/<id>.json and rebinds state/checkpoint paths."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _seed_brigade_json(repo, current_state="IDLE")

    fsm = BrigadeFSM(repo, auto_resolve=False)
    ok, ticket, _ = fsm.start_slice(
        name="alpha-store",
        track="feature",
        auto_lease_worktree=False,
        offline=True,
    )
    assert ok is True
    assert ticket is not None

    expected_slice = (repo / ".edge" / "slices" / "alpha-store.json").resolve()
    expected_cp = (repo / ".edge" / "slices" / "alpha-store.checkpoint.json").resolve()
    assert fsm.slice_id == "alpha-store"
    assert fsm.state_file.resolve() == expected_slice
    assert fsm.checkpoint_file.resolve() == expected_cp
    assert expected_slice.is_file()
    assert [p.name for p in expected_slice.parent.iterdir() if ".tmp" in p.name] == []

    # Primary brigade.json stays IDLE at top level
    brigade_raw = json.loads((repo / ".edge" / "brigade.json").read_text(encoding="utf-8"))
    assert brigade_raw["current_state"] == "IDLE"
    assert brigade_raw["active_ticket"] is None

    # Re-opening explicitly with slice_id rebinds paths cleanly
    reopened = BrigadeFSM(repo, slice_id="alpha-store")
    assert reopened.state_file.resolve() == expected_slice
    assert reopened.checkpoint_file.resolve() == expected_cp
    assert reopened.state.active_ticket is not None
    assert reopened.state.active_ticket.ticket_id == ticket.ticket_id


def test_fsm_instantiated_from_git_worktree_anchors_slices_at_primary_repo_root(tmp_path: Path) -> None:
    """BrigadeFSM(worktree_path) anchors .edge/slices/ at PRIMARY repo root, never inside worktree (B5)."""
    primary = _init_git_repo(tmp_path / "primary", branch="main")
    worktree = tmp_path / "leased-wt-alpha"
    _git(primary, "worktree", "add", str(worktree), "-b", "feat/wt-anchor")
    _seed_brigade_json(primary, base_branch="main")

    fsm = BrigadeFSM(worktree, auto_resolve=False)
    assert fsm.target_repo.resolve() == primary.resolve()

    ok, ticket, _ = fsm.start_slice(
        name="wt-anchor",
        track="feature",
        auto_lease_worktree=False,
        offline=True,
    )
    assert ok is True and ticket is not None
    assert (primary / ".edge" / "slices" / "wt-anchor.json").is_file()
    assert not (worktree / ".edge" / "slices").exists()

    # Loading slice by passing worktree path still anchors to primary root
    bound_from_wt = BrigadeFSM(worktree, slice_id="wt-anchor")
    assert bound_from_wt.target_repo.resolve() == primary.resolve()
    assert bound_from_wt.state_file.resolve() == (primary / ".edge" / "slices" / "wt-anchor.json").resolve()
    assert not (worktree / ".edge" / "slices").exists()


def test_two_independent_slices_coexist_with_isolated_state_findings_receipts_and_pause_resume(
    tmp_path: Path,
) -> None:
    """Two slices (alpha, beta) coexist with isolated state, findings, receipts, and pause/resume checkpoints."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _seed_brigade_json(repo, base_branch="main")

    fsm_a = BrigadeFSM(repo, auto_resolve=False)
    ok_a, ticket_a, _ = fsm_a.start_slice(name="alpha", track="feature", auto_lease_worktree=False, offline=True)
    assert ok_a and ticket_a is not None

    fsm_b = BrigadeFSM(repo, auto_resolve=False)
    ok_b, ticket_b, _ = fsm_b.start_slice(name="beta", track="feature", auto_lease_worktree=False, offline=True)
    assert ok_b and ticket_b is not None

    assert (repo / ".edge" / "slices" / "alpha.json").is_file()
    assert (repo / ".edge" / "slices" / "beta.json").is_file()

    # Mutate alpha: advance state, add finding, seal receipt, pause -> writes alpha.checkpoint.json
    fsm_a.state.current_state = CycleState.REVIEW
    fsm_a.state.review_findings.append(
        ReviewFinding(
            axis="standards",
            severity="WARNING",
            file_path="tools/a.py",
            rule="R-1",
            description="alpha warning",
            suggested_fix="fix alpha",
        )
    )
    fsm_a.state.examiner_receipt = ExaminerReceipt(
        verdict="PASS",
        summary="alpha clean",
        ticket_id=ticket_a.ticket_id,
    )
    fsm_a.save()
    cp_a = fsm_a.pause(reason="CONTEXT_LIMIT")
    assert cp_a.fsm_state == "REVIEW"
    assert (repo / ".edge" / "slices" / "alpha.checkpoint.json").is_file()
    assert not (repo / ".edge" / "slices" / "beta.checkpoint.json").exists()
    assert not (repo / ".edge" / "checkpoint.json").exists()

    # Verify beta is 100% isolated and untouched
    reloaded_b = BrigadeFSM(repo, slice_id="beta")
    assert reloaded_b.state.current_state == CycleState.RED_TEST
    assert reloaded_b.state.active_ticket is not None
    assert reloaded_b.state.active_ticket.ticket_id == ticket_b.ticket_id
    assert reloaded_b.state.review_findings == []
    assert reloaded_b.state.examiner_receipt is None

    # Resume alpha restores alpha's REVIEW state while leaving beta untouched
    ok_res, restored_cp, _ = BrigadeFSM(repo, slice_id="alpha").resume()
    assert ok_res is True and restored_cp is not None
    reloaded_a = BrigadeFSM(repo, slice_id="alpha")
    assert reloaded_a.state.current_state == CycleState.REVIEW
    assert reloaded_a.state.active_ticket is not None
    assert reloaded_a.state.active_ticket.ticket_id == ticket_a.ticket_id
    assert len(reloaded_a.state.review_findings) == 1
    assert reloaded_a.state.examiner_receipt is not None
    assert reloaded_a.state.examiner_receipt.verdict == "PASS"

    reloaded_b2 = BrigadeFSM(repo, slice_id="beta")
    assert reloaded_b2.state.current_state == CycleState.RED_TEST
    assert reloaded_b2.state.review_findings == []


def test_station_register_and_unregister_preserve_stage_branches_via_brigade_lock_and_share_roster(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Station register/unregister use locked raw-dict RMW preserving stage_branches, and slices see roster."""
    repo = tmp_path / "repo"
    repo.mkdir()
    stage_branches = {"integration": "main", "staging": "staging-next", "production": "prod"}
    _seed_brigade_json(repo, base_branch="main", stage_branches=stage_branches)

    rc, _, _ = _run_cli(
        ["register", str(repo), "--role", "coder", "--conversation-id", "cid-coder-1", "--model", "flash"],
        capsys,
    )
    assert rc == 0

    raw = json.loads((repo / ".edge" / "brigade.json").read_text(encoding="utf-8"))
    assert raw["stage_branches"] == stage_branches
    assert "coder" in raw["stations"]
    assert raw["stations"]["coder"]["conversation_id"] == "cid-coder-1"

    # Active slice sees shared registered stations from brigade.json
    _seed_slice_file(repo, "alpha", _make_ticket("alpha"))
    bound = BrigadeFSM(repo, slice_id="alpha")
    assert "coder" in bound.state.stations
    assert bound.state.stations["coder"].conversation_id == "cid-coder-1"

    rc_un, _, _ = _run_cli(["unregister", str(repo), "--role", "coder"], capsys)
    assert rc_un == 0
    raw_after = json.loads((repo / ".edge" / "brigade.json").read_text(encoding="utf-8"))
    assert raw_after["stage_branches"] == stage_branches
    assert "coder" not in raw_after["stations"]


def test_start_slice_does_not_overwrite_paused_sibling_slice(tmp_path: Path) -> None:
    """Starting a new slice while another slice is PAUSED preserves the PAUSED slice and checkpoint (H7)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _seed_brigade_json(repo, base_branch="main")

    fsm_a = BrigadeFSM(repo, auto_resolve=False)
    ok_a, _, _ = fsm_a.start_slice(name="paused-alpha", track="feature", auto_lease_worktree=False, offline=True)
    assert ok_a
    fsm_a.pause(reason="HUMAN_PAUSE")
    assert (repo / ".edge" / "slices" / "paused-alpha.checkpoint.json").is_file()

    # Starting slice beta must NOT wipe paused-alpha or its checkpoint
    fsm_b = BrigadeFSM(repo, auto_resolve=False)
    ok_b, ticket_b, _ = fsm_b.start_slice(name="active-beta", track="feature", auto_lease_worktree=False, offline=True)
    assert ok_b and ticket_b is not None

    reloaded_a = BrigadeFSM(repo, slice_id="paused-alpha")
    assert reloaded_a.state.current_state == CycleState.PAUSED
    assert reloaded_a.state.active_ticket is not None
    assert (repo / ".edge" / "slices" / "paused-alpha.checkpoint.json").is_file()


# ---------------------------------------------------------------------------
# 4. Legacy Migration (Idempotent, Write-Path Only)
# ---------------------------------------------------------------------------


def test_legacy_active_brigade_json_auto_migrates_preserving_metadata_and_stage_branches(tmp_path: Path) -> None:
    """Legacy non-IDLE .edge/brigade.json auto-migrates into .edge/slices/<id>.json on BrigadeFSM init."""
    repo = tmp_path / "repo"
    repo.mkdir()
    legacy_ticket = _make_ticket("legacy-auth", issue_number=41, parent_issue=40)
    prior_log = TransitionLog(
        from_state="STAGING",
        to_state="IDLE",
        timestamp="2026-12-01T10:00:00+00:00",
        success=True,
        message="Prior completed slice",
        details={"ticket_id": "TICK-PREV"},
    ).to_dict()
    legacy_station = Station(role="coder", conversation_id="cid-legacy-coder", name="Coder Station").to_dict()
    legacy_receipt = ExaminerReceipt(verdict="PASS", summary="legacy pass", ticket_id=legacy_ticket.ticket_id).to_dict()
    legacy_finding = ReviewFinding(
        axis="spec", severity="ADVISORY", file_path="a.py", rule="R1", description="note", suggested_fix="fix"
    ).to_dict()
    stage_branches = {"integration": "main", "staging": "stage-eu", "production": "prod"}

    _seed_brigade_json(
        repo,
        base_branch="main",
        current_state="SURGERY",
        active_ticket=legacy_ticket.to_dict(),
        active_branch=legacy_ticket.branch_name,
        active_worktree="/tmp/fake-wt-legacy",
        stations={"coder": legacy_station},
        review_findings=[legacy_finding],
        examiner_receipt=legacy_receipt,
        history=[prior_log],
        stage_branches=stage_branches,
    )

    fsm = BrigadeFSM(repo)

    # Slice file created with migrated active state
    slice_files = [p for p in (repo / ".edge" / "slices").glob("*.json") if not p.name.endswith(".checkpoint.json")]
    assert len(slice_files) == 1
    migrated_raw = json.loads(slice_files[0].read_text(encoding="utf-8"))
    assert migrated_raw["current_state"] == "SURGERY"
    assert migrated_raw["active_ticket"]["ticket_id"] == legacy_ticket.ticket_id
    assert migrated_raw["examiner_receipt"]["verdict"] == "PASS"
    assert len(migrated_raw["review_findings"]) == 1

    # Bound FSM points at migrated slice
    assert fsm.state.current_state == CycleState.SURGERY
    assert fsm.state.active_ticket is not None
    assert fsm.state.active_ticket.ticket_id == legacy_ticket.ticket_id
    assert fsm.state_file.resolve() == slice_files[0].resolve()

    # Legacy brigade.json reset to IDLE top-level while preserving base_branch, stations, history, stage_branches
    brigade_raw = json.loads((repo / ".edge" / "brigade.json").read_text(encoding="utf-8"))
    assert brigade_raw["current_state"] == "IDLE"
    assert brigade_raw["active_ticket"] is None
    assert brigade_raw["active_branch"] is None
    assert brigade_raw["active_worktree"] is None
    assert brigade_raw["base_branch"] == "main"
    assert "coder" in brigade_raw["stations"]
    assert len(brigade_raw["history"]) >= 1
    assert brigade_raw["history"][0]["message"] == "Prior completed slice"
    assert brigade_raw["stage_branches"] == stage_branches
    assert BrigadeState.from_dict(brigade_raw).current_state == CycleState.IDLE


def test_legacy_paused_brigade_json_and_checkpoint_auto_migrate_together_and_resume(tmp_path: Path) -> None:
    """Legacy PAUSED brigade.json + .edge/checkpoint.json migrate together into .edge/slices/ and resume cleanly."""
    repo = tmp_path / "repo"
    repo.mkdir()
    legacy_ticket = _make_ticket("paused-legacy", branch_name="feat/paused-legacy")
    _seed_brigade_json(
        repo,
        base_branch="main",
        current_state="PAUSED",
        active_ticket=legacy_ticket.to_dict(),
        active_branch=legacy_ticket.branch_name,
        stage_branches={"integration": "main"},
    )
    cp = Checkpoint(
        reason="CONTEXT_LIMIT",
        base_branch="main",
        active_branch=legacy_ticket.branch_name,
        active_ticket=legacy_ticket,
        fsm_state="VERIFY",
        next_action="Run tests",
    )
    _write_json(repo / ".edge" / "checkpoint.json", cp.to_dict())

    fsm = BrigadeFSM(repo)
    assert fsm.slice_id is not None
    migrated_cp = repo / ".edge" / "slices" / f"{fsm.slice_id}.checkpoint.json"
    assert migrated_cp.is_file()
    assert not (repo / ".edge" / "checkpoint.json").exists()
    assert fsm.checkpoint_file.resolve() == migrated_cp.resolve()

    ok_res, restored_cp, _ = fsm.resume()
    assert ok_res is True and restored_cp is not None
    assert fsm.state.current_state == CycleState.VERIFY
    assert fsm.state.active_ticket is not None
    assert fsm.state.active_ticket.ticket_id == legacy_ticket.ticket_id


def test_legacy_migration_is_idempotent_across_repeated_fsm_inits(tmp_path: Path) -> None:
    """Negative test (Idempotency): repeated BrigadeFSM inits never duplicate migrated slices or history."""
    repo = tmp_path / "repo"
    repo.mkdir()
    legacy_ticket = _make_ticket("idem-legacy")
    _seed_brigade_json(
        repo,
        base_branch="main",
        current_state="RED_TEST",
        active_ticket=legacy_ticket.to_dict(),
        active_branch=legacy_ticket.branch_name,
        stage_branches={"integration": "main"},
    )

    fsm1 = BrigadeFSM(repo)
    slices_after_1 = sorted(p.name for p in (repo / ".edge" / "slices").glob("*.json"))
    brigade_after_1 = (repo / ".edge" / "brigade.json").read_text(encoding="utf-8")

    fsm2 = BrigadeFSM(repo)
    _ = BrigadeFSM(repo, auto_resolve=False)
    slices_after_2 = sorted(p.name for p in (repo / ".edge" / "slices").glob("*.json"))
    brigade_after_2 = (repo / ".edge" / "brigade.json").read_text(encoding="utf-8")

    assert len(slices_after_1) == 1
    assert slices_after_2 == slices_after_1
    assert fsm2.slice_id == fsm1.slice_id
    assert brigade_after_2 == brigade_after_1


def test_idle_legacy_brigade_json_creates_no_slice_files_on_init(tmp_path: Path) -> None:
    """Already-IDLE brigade.json with no active ticket triggers no slice file creation on init."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _seed_brigade_json(repo, current_state="IDLE", active_ticket=None)

    fsm = BrigadeFSM(repo)
    assert fsm.state.current_state == CycleState.IDLE
    slices_dir = repo / ".edge" / "slices"
    created = list(slices_dir.glob("*.json")) if slices_dir.exists() else []
    assert created == []
    # Verify slice_store module exists and exposes clean listing
    from tools.brigade import slice_store

    assert slice_store.resolve_slice_ref(repo) is None


# ---------------------------------------------------------------------------
# 5. 3-Tier --slice Resolver & Subcommand-Only CLI (16 Commands, Zero Hooks)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cmd", SLICE_16_COMMANDS)
def test_all_16_slice_subcommands_accept_subcommand_only_slice_flag(cmd: str, tmp_path: Path) -> None:
    """All 16 slice CLI commands accept subcommand-level --slice <ref>."""
    parser = build_parser()
    argv = _build_minimal_argv_for_command(cmd, tmp_path, "alpha-api")
    parsed = parser.parse_args(argv)
    assert parsed.command == cmd
    assert getattr(parsed, "slice", None) == "alpha-api"


def test_top_level_slice_flag_rejected_and_cli_guard_allows_subcommand_slice(tmp_path: Path) -> None:
    """--slice is strictly subcommand-only (preserving cli_guard.py extraction, M12)."""
    parser = build_parser()
    # Must accept subcommand-level --slice first (ensures RED before implementation)
    parsed_ok = parser.parse_args(["advance", str(tmp_path), "--slice", "alpha"])
    assert getattr(parsed_ok, "slice", None) == "alpha"

    # Top-level --slice before subcommand must be rejected by argparse
    with pytest.raises(SystemExit) as exc_info:
        parser.parse_args(["--slice", "alpha", "advance", str(tmp_path)])
    assert exc_info.value.code != 0

    # cli_guard.py must keep permitting worker subcommand with trailing --slice
    guard_res = cli_guard._handle_brigade_cli_guard(
        "run_command",
        {"CommandLine": f"brigade advance {tmp_path} --slice alpha"},
        "CODER",
    )
    assert guard_res is None


@pytest.mark.parametrize(
    "ref_value",
    [
        "alpha-api",
        "TICK-FEAT-ALPHA-API",
        "feat/alpha-api",
        "#53",
        "53",
    ],
)
def test_resolve_slice_ref_matches_slug_ticket_id_branch_and_issue_forms(
    ref_value: str,
    tmp_path: Path,
) -> None:
    """resolve_slice_ref matches active slice by slug, ticket_id, branch_name, #issue, or issue number."""
    from tools.brigade import slice_store

    repo = tmp_path / "repo"
    repo.mkdir()
    _seed_brigade_json(repo)
    _seed_slice_file(
        repo,
        "alpha-api",
        _make_ticket("alpha-api", ticket_id="TICK-FEAT-ALPHA-API", branch_name="feat/alpha-api", issue_number=53),
    )
    _seed_slice_file(
        repo,
        "beta-cli",
        _make_ticket("beta-cli", ticket_id="TICK-FEAT-BETA-CLI", branch_name="feat/beta-cli", issue_number=54),
    )

    resolved = slice_store.resolve_slice_ref(repo, slice_ref=ref_value)
    assert resolved == "alpha-api"


def test_three_tier_resolution_precedence_flag_env_worktree_and_single_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """3-Tier precedence: Tier 1 (--slice) > Tier 2 (EDGE_SLICE_ID / worktree CWD or arg) > Tier 3 (single slice)."""
    from tools.brigade import slice_store

    primary = _init_git_repo(tmp_path / "primary", branch="main")
    wt_alpha = tmp_path / "wt-alpha"
    wt_beta = tmp_path / "wt-beta"
    _git(primary, "worktree", "add", str(wt_alpha), "-b", "feat/alpha")
    _git(primary, "worktree", "add", str(wt_beta), "-b", "feat/beta")
    wt_beta_nested = wt_beta / "pkg" / "sub"
    wt_beta_nested.mkdir(parents=True)

    _seed_brigade_json(primary, base_branch="main")
    _seed_slice_file(primary, "alpha", _make_ticket("alpha", worktree_path=str(wt_alpha), issue_number=101))
    _seed_slice_file(primary, "beta", _make_ticket("beta", worktree_path=str(wt_beta), issue_number=102))

    # Tier 1: explicit --slice wins over BOTH EDGE_SLICE_ID and CWD inside wt_alpha
    monkeypatch.setenv("EDGE_SLICE_ID", "alpha")
    monkeypatch.chdir(wt_alpha)
    assert slice_store.resolve_slice_ref(primary, slice_ref="beta", cwd=wt_alpha, raw_repo_arg=wt_alpha) == "beta"

    # Tier 2a: EDGE_SLICE_ID resolves when --slice is omitted
    monkeypatch.chdir(primary)
    assert slice_store.resolve_slice_ref(primary, slice_ref=None, cwd=primary, raw_repo_arg=primary) == "alpha"

    # Tier 2b (CWD inside leased worktree or nested subdir): resolves when --slice and env unset
    monkeypatch.delenv("EDGE_SLICE_ID", raising=False)
    monkeypatch.chdir(wt_beta_nested)
    assert slice_store.resolve_slice_ref(primary, slice_ref=None, cwd=wt_beta_nested, raw_repo_arg=primary) == "beta"

    # Tier 2b (repo arg pointing inside leased worktree): resolves even when CWD is primary
    monkeypatch.chdir(primary)
    assert slice_store.resolve_slice_ref(primary, slice_ref=None, cwd=primary, raw_repo_arg=wt_beta_nested) == "beta"

    # Tier 3: exact 1 active slice fallback when --slice, env, and worktree CWD are absent
    (primary / ".edge" / "slices" / "beta.json").unlink()
    assert slice_store.resolve_slice_ref(primary, slice_ref=None, cwd=primary, raw_repo_arg=primary) == "alpha"


@pytest.mark.parametrize(
    "argv_factory",
    [
        lambda r: ["ticket", str(r)],
        lambda r: ["pause", str(r)],
        lambda r: ["abort", str(r), "--reason", "test"],
        lambda r: ["advance", str(r)],
        lambda r: ["clear-findings", str(r)],
        lambda r: ["seal-review", str(r), "--verdict", "PASS", "--summary", "ok"],
        lambda r: ["finish-slice", str(r)],
        lambda r: ["graph", str(r)],
    ],
)
def test_fail_closed_exit_1_when_multiple_slices_ambiguous_across_cli_commands(
    argv_factory: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Negative test (ABAC / Fail-Closed): >=2 unresolved slices exit 1 listing active slices without mutating."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _seed_brigade_json(repo, base_branch="main")
    alpha_file = _seed_slice_file(repo, "alpha-one", _make_ticket("alpha-one", issue_number=61))
    beta_file = _seed_slice_file(repo, "beta-two", _make_ticket("beta-two", issue_number=62))
    alpha_before = alpha_file.read_bytes()
    beta_before = beta_file.read_bytes()

    monkeypatch.delenv("EDGE_SLICE_ID", raising=False)
    monkeypatch.chdir(repo)

    rc, out, err = _run_cli(argv_factory(repo), capsys)
    combined = f"{out}\n{err}"
    assert rc == 1
    assert "alpha-one" in combined
    assert "beta-two" in combined
    assert alpha_file.read_bytes() == alpha_before
    assert beta_file.read_bytes() == beta_before


def test_fail_closed_exit_1_on_unknown_explicit_slice_ref_without_mutating_state(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Negative test (Validation Fail-Fast): explicit unknown --slice exits 1 without mutating existing slices."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _seed_brigade_json(repo)
    alpha_file = _seed_slice_file(repo, "alpha-only", _make_ticket("alpha-only"))
    alpha_before = alpha_file.read_bytes()

    rc, out, err = _run_cli(["pause", str(repo), "--slice", "nonexistent-slice"], capsys)
    assert rc == 1
    assert "nonexistent-slice" in f"{out}\n{err}"
    assert alpha_file.read_bytes() == alpha_before
    assert not (repo / ".edge" / "slices" / "alpha-only.checkpoint.json").exists()


def test_start_slice_and_ticket_prompt_emit_slice_flag_directives(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """start-slice output and ticket --prompt directives emit --slice <slug> across lifecycle states."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _seed_brigade_json(repo, base_branch="main")

    rc_start, start_out, _ = _run_cli(
        ["start-slice", str(repo), "--name", "alpha-cli", "--track", "feature", "--offline"],
        capsys,
    )
    assert rc_start == 0
    assert "--slice alpha-cli" in start_out

    for state in (CycleState.RED_TEST, CycleState.SURGERY, CycleState.GATE, CycleState.REVIEW, CycleState.STAGING):
        fsm = BrigadeFSM(repo, slice_id="alpha-cli")
        fsm.state.current_state = state
        fsm.save()
        rc_t, t_out, _ = _run_cli(["ticket", str(repo), "--slice", "alpha-cli", "--prompt"], capsys)
        assert rc_t == 0
        assert "--slice alpha-cli" in t_out, f"ticket --prompt in {state.value} missing '--slice alpha-cli'"


def test_swarm_relay_handoff_banner_includes_slice_flag(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """FsmHandoffMixin and SWARM_RELAY banner include --slice <slug> in relay directives."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _seed_brigade_json(repo, base_branch="main")
    _seed_slice_file(repo, "relay-slice", _make_ticket("relay-slice"), current_state=CycleState.SURGERY)

    fsm = BrigadeFSM(repo, slice_id="relay-slice")
    handoff = fsm.get_next_station_handoff(CycleState.REVIEW)
    assert "--slice relay-slice" in handoff["instruction"] or "--slice relay-slice" in handoff["swarm_action"]

    _print_handoff_banner(handoff)
    banner_out = capsys.readouterr().out
    assert "SWARM_RELAY" in banner_out
    assert "--slice relay-slice" in banner_out


def test_all_station_prompt_builders_emit_slice_flag_in_cli_directives(tmp_path: Path) -> None:
    """All station_prompts_*.py builders emit --slice <slug> in brigade CLI directives."""
    ticket_feat = _make_ticket("prompt-slug", track="feature", branch_name="feat/prompt-slug")
    ticket_core = _make_ticket("prompt-slug", track="core", branch_name="refactor/prompt-slug")
    ticket_ui = _make_ticket("prompt-slug", track="ui", branch_name="refactor/prompt-slug")
    finding = ReviewFinding(
        axis="standards", severity="CRITICAL", file_path="a.py", rule="R1", description="fix", suggested_fix="fix it"
    )

    prompts = {
        "seam_architect": station_prompts_plan.build_seam_architect_prompt(ticket_feat, "spec", repo_path=tmp_path),
        "coder": station_prompts_coder.build_coder_prompt(ticket_feat, "pytest -q", repo_path=tmp_path),
        "coder_polish": station_prompts_coder.build_coder_polish_prompt(ticket_feat, [finding], repo_path=tmp_path),
        "surgeon_core": station_prompts_surgeon.build_surgeon_prompt(ticket_core, "main", repo_path=tmp_path),
        "surgeon_ui": station_prompts_surgeon.build_surgeon_prompt(ticket_ui, "main", repo_path=tmp_path),
        "examiner": station_prompts_review.build_examiner_prompt(ticket_feat, "main", repo_path=tmp_path),
        "surgeon_polish": station_prompts_review.build_polish_prompt(ticket_core, [finding], repo_path=tmp_path),
        "qa": station_prompts_qa.build_qa_prompt(ticket=ticket_feat, repo_path=tmp_path),
    }

    for name, body in prompts.items():
        assert "--slice prompt-slug" in body, f"station prompt '{name}' missing '--slice prompt-slug' directive"


# ---------------------------------------------------------------------------
# 6. Unified Terminal Cleanup (finalize_slice_record) & Zero-Bloat History
# ---------------------------------------------------------------------------


def _assert_brigade_finalized_cleanly(
    repo: Path,
    slice_id: str,
    ticket: Ticket,
    *,
    expected_stage_branches: Dict[str, str],
    expected_station_role: str = "coder",
    expect_gate: bool = True,
    expect_receipt: bool = True,
) -> BrigadeState:
    """Shared contract assertion for all terminal cleanup paths (B1 + H6)."""
    assert not (repo / ".edge" / "slices" / f"{slice_id}.json").exists()
    assert not (repo / ".edge" / "slices" / f"{slice_id}.checkpoint.json").exists()

    raw = json.loads((repo / ".edge" / "brigade.json").read_text(encoding="utf-8"))
    assert raw["stage_branches"] == expected_stage_branches
    assert expected_station_role in raw["stations"]

    # Must deserialize cleanly via BrigadeState.from_dict without crashing
    loaded = BrigadeState.from_dict(raw)
    assert loaded.current_state == CycleState.IDLE
    assert loaded.active_ticket is None
    assert len(loaded.history) >= 1

    # Every history entry must be valid TransitionLog-deserializable
    for raw_entry in raw["history"]:
        parsed_log = TransitionLog.from_dict(raw_entry)
        assert isinstance(parsed_log.details, dict)

    if expect_gate:
        assert any(
            h.from_state == "GATE" or h.to_state == "GATE" for h in loaded.history
        ), "Expected preserved GATE TransitionLog in brigade.json history"

    # Terminal entry carries slice_id, ticket_id, issue_number, parent_issue, examiner_receipt in details
    matching = [h for h in loaded.history if h.details.get("slice_id") == slice_id]
    assert matching, f"No terminal TransitionLog with details.slice_id == {slice_id!r} in history"
    term = matching[-1]
    assert term.details.get("ticket_id") == ticket.ticket_id
    if ticket.issue_number is not None:
        assert term.details.get("issue_number") == ticket.issue_number
    if ticket.parent_issue is not None:
        assert term.details.get("parent_issue") == ticket.parent_issue
    if expect_receipt:
        assert isinstance(term.details.get("examiner_receipt"), dict)
        assert term.details["examiner_receipt"].get("verdict") == "PASS"

    return loaded


def test_finalize_slice_record_unlinks_slice_and_checkpoint_appends_valid_history_and_is_idempotent(
    tmp_path: Path,
) -> None:
    """slice_store.finalize_slice_record unlinks slice+checkpoint, appends valid TransitionLogs, and is idempotent."""
    from tools.brigade import slice_store

    repo = tmp_path / "repo"
    repo.mkdir()
    stage_branches = {"integration": "main", "staging": "staging"}
    station = Station(role="coder", conversation_id="cid-c1").to_dict()
    _seed_brigade_json(repo, base_branch="main", stations={"coder": station}, stage_branches=stage_branches)

    ticket = _make_ticket("alpha-fin", issue_number=53, parent_issue=52)
    receipt = ExaminerReceipt(verdict="PASS", summary="3-axis pass", ticket_id=ticket.ticket_id)
    gate_log = TransitionLog(
        from_state="GATE",
        to_state="REVIEW",
        timestamp=datetime.now(timezone.utc).isoformat(),
        success=True,
        message="Gate passed; no QA required -> advancing to REVIEW.",
        details={},
    )
    _seed_slice_file(
        repo,
        "alpha-fin",
        ticket,
        current_state=CycleState.STAGING,
        examiner_receipt=receipt,
        history=[gate_log],
    )
    _write_json(repo / ".edge" / "slices" / "alpha-fin.checkpoint.json", Checkpoint(fsm_state="STAGING").to_dict())

    fsm = BrigadeFSM(repo, slice_id="alpha-fin")
    slice_store.finalize_slice_record(
        repo,
        "alpha-fin",
        fsm.state,
        f"Slice {ticket.ticket_id} finished and merged cleanly.",
    )
    _assert_brigade_finalized_cleanly(repo, "alpha-fin", ticket, expected_stage_branches=stage_branches)

    # Calling unlink-safe finalize a second time does not crash on missing files
    slice_store.finalize_slice_record(
        repo,
        "alpha-fin",
        fsm.state,
        "Idempotent repeat call",
    )
    assert not (repo / ".edge" / "slices" / "alpha-fin.json").exists()


def test_local_finish_slice_finalizes_record_unlinks_slice_and_preserves_sibling_and_stage_branches(
    tmp_path: Path,
) -> None:
    """Local finish_slice unlinks slice+checkpoint, appends valid history, and preserves sibling slice & stage_branches."""
    repo = tmp_path / "repo"
    repo.mkdir()
    stage_branches = {"integration": "main", "staging": "stage"}
    _seed_brigade_json(
        repo,
        base_branch="main",
        stations={"coder": Station(role="coder", conversation_id="cid-c").to_dict()},
        stage_branches=stage_branches,
    )
    ticket_a = _make_ticket("alpha-local", issue_number=53, parent_issue=52)
    ticket_b = _make_ticket("beta-keep", issue_number=54, parent_issue=52)
    receipt = ExaminerReceipt(verdict="PASS", summary="clean pass", ticket_id=ticket_a.ticket_id)
    gate_log = TransitionLog(
        from_state="GATE",
        to_state="REVIEW",
        timestamp=datetime.now(timezone.utc).isoformat(),
        success=True,
        message="Gate passed",
        details={},
    )
    _seed_slice_file(
        repo, "alpha-local", ticket_a, current_state=CycleState.STAGING, examiner_receipt=receipt, history=[gate_log]
    )
    _write_json(repo / ".edge" / "slices" / "alpha-local.checkpoint.json", Checkpoint(fsm_state="STAGING").to_dict())
    beta_file = _seed_slice_file(repo, "beta-keep", ticket_b, current_state=CycleState.SURGERY)
    beta_before = beta_file.read_bytes()

    fsm = BrigadeFSM(repo, slice_id="alpha-local")
    ok, _ = fsm.finish_slice(open_pr=False, offline=True)
    assert ok is True

    _assert_brigade_finalized_cleanly(repo, "alpha-local", ticket_a, expected_stage_branches=stage_branches)
    assert beta_file.read_bytes() == beta_before


def test_abort_finalizes_paused_slice_unlinks_checkpoint_and_preserves_sibling_and_stage_branches(
    tmp_path: Path,
) -> None:
    """abort() unlinks slice + checkpoint, writes valid TransitionLog history, and leaves sibling slice intact."""
    repo = tmp_path / "repo"
    repo.mkdir()
    stage_branches = {"integration": "main", "production": "prod"}
    _seed_brigade_json(
        repo,
        base_branch="main",
        stations={"coder": Station(role="coder", conversation_id="cid-c").to_dict()},
        stage_branches=stage_branches,
    )
    ticket_a = _make_ticket("alpha-abort", issue_number=55, parent_issue=52)
    ticket_b = _make_ticket("beta-keep", issue_number=56, parent_issue=52)
    _seed_slice_file(repo, "alpha-abort", ticket_a, current_state=CycleState.PAUSED)
    _write_json(repo / ".edge" / "slices" / "alpha-abort.checkpoint.json", Checkpoint(fsm_state="SURGERY").to_dict())
    beta_file = _seed_slice_file(repo, "beta-keep", ticket_b, current_state=CycleState.RED_TEST)
    beta_before = beta_file.read_bytes()

    fsm = BrigadeFSM(repo, slice_id="alpha-abort")
    fsm.abort(reason="design pivoted")

    _assert_brigade_finalized_cleanly(
        repo,
        "alpha-abort",
        ticket_a,
        expected_stage_branches=stage_branches,
        expect_gate=False,
        expect_receipt=False,
    )
    assert beta_file.read_bytes() == beta_before


def test_rollback_stagnated_finalizes_slice_unlinks_files_and_preserves_sibling_and_stage_branches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """rollback_stagnated() unlinks slice+checkpoint, appends valid history, and preserves sibling & stage_branches."""
    repo = tmp_path / "repo"
    repo.mkdir()
    stage_branches = {"integration": "main", "staging": "staging"}
    _seed_brigade_json(
        repo,
        base_branch="main",
        stations={"coder": Station(role="coder", conversation_id="cid-c").to_dict()},
        stage_branches=stage_branches,
    )
    ticket_a = _make_ticket("alpha-stag", issue_number=57, parent_issue=52)
    ticket_b = _make_ticket("beta-keep", issue_number=58, parent_issue=52)
    _seed_slice_file(repo, "alpha-stag", ticket_a, current_state=CycleState.SURGERY)
    _write_json(repo / ".edge" / "slices" / "alpha-stag.checkpoint.json", Checkpoint(fsm_state="SURGERY").to_dict())
    beta_file = _seed_slice_file(repo, "beta-keep", ticket_b, current_state=CycleState.VERIFY)
    beta_before = beta_file.read_bytes()

    monkeypatch.setattr(brigade_fsm_mod, "run_command", lambda cmd, cwd=None, timeout=None: (0, "", ""))

    fsm = BrigadeFSM(repo, slice_id="alpha-stag")
    fsm.rollback_stagnated(reason="no health gain after max retries")

    _assert_brigade_finalized_cleanly(
        repo,
        "alpha-stag",
        ticket_a,
        expected_stage_branches=stage_branches,
        expect_gate=False,
        expect_receipt=False,
    )
    assert beta_file.read_bytes() == beta_before


def test_confirm_merge_finalizes_awaiting_merge_slice_and_preserves_history_and_stage_branches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """confirm_merge() finalizes AWAITING_MERGE slice, unlinks files, and appends GATE + terminal history."""
    repo = tmp_path / "repo"
    repo.mkdir()
    stage_branches = {"integration": "main", "staging": "qa"}
    _seed_brigade_json(
        repo,
        base_branch="main",
        stations={"coder": Station(role="coder", conversation_id="cid-c").to_dict()},
        stage_branches=stage_branches,
    )
    ticket_a = _make_ticket("alpha-pr", issue_number=59, parent_issue=52)
    ticket_a.pr_url = "https://github.com/org/repo/pull/99"
    receipt = ExaminerReceipt(verdict="PASS", summary="pr pass", ticket_id=ticket_a.ticket_id)
    gate_log = TransitionLog(
        from_state="GATE",
        to_state="REVIEW",
        timestamp=datetime.now(timezone.utc).isoformat(),
        success=True,
        message="Gate passed",
        details={},
    )
    _seed_slice_file(
        repo,
        "alpha-pr",
        ticket_a,
        current_state=CycleState.AWAITING_MERGE,
        examiner_receipt=receipt,
        history=[gate_log],
    )
    _write_json(repo / ".edge" / "slices" / "alpha-pr.checkpoint.json", Checkpoint(fsm_state="AWAITING_MERGE").to_dict())

    monkeypatch.setattr(
        brigade_fsm_mod,
        "run_command",
        lambda cmd, cwd=None, timeout=None: (
            0,
            json.dumps({"state": "MERGED", "url": "https://github.com/org/repo/pull/99"}),
            "",
        ),
    )

    fsm = BrigadeFSM(repo, slice_id="alpha-pr")
    ok, msg = fsm.confirm_merge(offline=True)
    assert ok is True, f"confirm_merge failed: {msg}"

    _assert_brigade_finalized_cleanly(repo, "alpha-pr", ticket_a, expected_stage_branches=stage_branches)


def test_reset_after_slice_finish_finalizes_slice_and_preserves_gate_and_examiner_receipt(tmp_path: Path) -> None:
    """_reset_after_slice_finish() (PR auto/direct-merge path) routes through finalize_slice_record cleanly."""
    repo = tmp_path / "repo"
    repo.mkdir()
    stage_branches = {"integration": "main", "staging": "staging"}
    _seed_brigade_json(
        repo,
        base_branch="main",
        stations={"coder": Station(role="coder", conversation_id="cid-c").to_dict()},
        stage_branches=stage_branches,
    )
    ticket_a = _make_ticket("alpha-reset", issue_number=60, parent_issue=52)
    receipt = ExaminerReceipt(verdict="PASS", summary="reset pass", ticket_id=ticket_a.ticket_id)
    gate_log = TransitionLog(
        from_state="GATE",
        to_state="REVIEW",
        timestamp=datetime.now(timezone.utc).isoformat(),
        success=True,
        message="Gate passed",
        details={},
    )
    _seed_slice_file(
        repo, "alpha-reset", ticket_a, current_state=CycleState.STAGING, examiner_receipt=receipt, history=[gate_log]
    )
    _write_json(repo / ".edge" / "slices" / "alpha-reset.checkpoint.json", Checkpoint(fsm_state="STAGING").to_dict())

    fsm = BrigadeFSM(repo, slice_id="alpha-reset")
    fsm._reset_after_slice_finish(ticket_a)

    _assert_brigade_finalized_cleanly(repo, "alpha-reset", ticket_a, expected_stage_branches=stage_branches)


def test_failed_finish_slice_and_unmerged_confirm_merge_do_not_unlink_slice_rollback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Negative test (Failure Rollback): failed finish_slice or OPEN PR confirm_merge must NOT unlink slice."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _seed_brigade_json(repo, base_branch="main")
    ticket_a = _make_ticket("alpha-fail", issue_number=63, parent_issue=52)
    ticket_a.pr_url = "https://github.com/org/repo/pull/100"
    slice_path = _seed_slice_file(repo, "alpha-fail", ticket_a, current_state=CycleState.STAGING)

    fsm = BrigadeFSM(repo, slice_id="alpha-fail")
    monkeypatch.setattr(fsm, "guard_staging_to_completed", lambda: (False, "simulated merge failure", {}))
    ok_fin, _ = fsm.finish_slice(open_pr=False, offline=True)
    assert ok_fin is False
    assert slice_path.is_file(), "Failed finish_slice must preserve .edge/slices/<id>.json"

    # Unmerged PR confirm_merge stays AWAITING_MERGE and keeps slice file
    fsm.state.current_state = CycleState.AWAITING_MERGE
    fsm.save()
    monkeypatch.setattr(
        brigade_fsm_mod,
        "run_command",
        lambda cmd, cwd=None, timeout=None: (0, json.dumps({"state": "OPEN", "url": ticket_a.pr_url}), ""),
    )
    ok_cm, _ = fsm.confirm_merge(offline=True)
    assert ok_cm is False
    assert slice_path.is_file()
    assert BrigadeFSM(repo, slice_id="alpha-fail").state.current_state == CycleState.AWAITING_MERGE


# ---------------------------------------------------------------------------
# 7. Multi-Slice status Dashboard & >24h [STALE] Flag
# ---------------------------------------------------------------------------


def test_status_multi_slice_dashboard_human_json_and_toon_outputs(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """brigade status <repo> with >=2 slices renders all active slices in human, JSON, and TOON formats."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _seed_brigade_json(repo, base_branch="main")
    _seed_slice_file(repo, "alpha-ui", _make_ticket("alpha-ui"), current_state=CycleState.SURGERY)
    _seed_slice_file(repo, "beta-api", _make_ticket("beta-api"), current_state=CycleState.REVIEW)

    rc_h, out_h, _ = _run_cli(["status", str(repo)], capsys)
    assert rc_h == 0
    assert "alpha-ui" in out_h
    assert "beta-api" in out_h
    assert "SURGERY" in out_h
    assert "REVIEW" in out_h

    rc_j, out_j, _ = _run_cli(["status", str(repo), "--format", "json"], capsys)
    assert rc_j == 0
    payload = json.loads(out_j)
    slices_map = _extract_active_slices_map(payload)
    assert set(slices_map.keys()) == {"alpha-ui", "beta-api"}

    rc_t, out_t, _ = _run_cli(["status", str(repo), "--format", "toon"], capsys)
    assert rc_t == 0
    assert "active_slices" in out_t
    assert "alpha-ui" in out_t
    assert "beta-api" in out_t


def test_status_flags_slices_idle_over_24h_as_stale_with_abort_hint_without_deleting(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Boundary test (>24h staleness): status flags >24h slices [STALE] with abort hint and NEVER deletes them."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _seed_brigade_json(repo, base_branch="main")

    now = datetime.now(timezone.utc)
    stale_ts = (now - timedelta(hours=26)).isoformat()
    fresh_ts = (now - timedelta(hours=2)).isoformat()

    stale_file = _seed_slice_file(
        repo, "stale-old", _make_ticket("stale-old"), current_state=CycleState.SURGERY, updated_at=stale_ts
    )
    fresh_file = _seed_slice_file(
        repo, "fresh-new", _make_ticket("fresh-new"), current_state=CycleState.VERIFY, updated_at=fresh_ts
    )

    rc_h, out_h, _ = _run_cli(["status", str(repo)], capsys)
    assert rc_h == 0
    assert "[STALE]" in out_h
    assert "brigade abort" in out_h
    assert "--slice stale-old" in out_h

    # Fresh slice must NOT be tagged stale
    for line in out_h.splitlines():
        if "fresh-new" in line:
            assert "[STALE]" not in line

    # JSON output exposes machine-readable stale boolean
    rc_j, out_j, _ = _run_cli(["status", str(repo), "--format", "json"], capsys)
    assert rc_j == 0
    slices_map = _extract_active_slices_map(json.loads(out_j))
    assert bool(slices_map["stale-old"].get("stale") or slices_map["stale-old"].get("is_stale")) is True
    assert bool(slices_map["fresh-new"].get("stale") or slices_map["fresh-new"].get("is_stale")) is False

    # Stale slice file MUST NOT be auto-deleted
    assert stale_file.is_file()
    assert fresh_file.is_file()


def test_status_with_explicit_slice_flag_renders_single_slice_detail_card(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """brigade status <repo> --slice <id> renders single-slice detail card for that slice only."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _seed_brigade_json(repo, base_branch="main")
    ticket_a = _make_ticket("alpha-card", ticket_id="TICK-FEAT-ALPHA-CARD")
    ticket_b = _make_ticket("beta-other", ticket_id="TICK-FEAT-BETA-OTHER")
    _seed_slice_file(repo, "alpha-card", ticket_a, current_state=CycleState.REVIEW)
    _seed_slice_file(repo, "beta-other", ticket_b, current_state=CycleState.SURGERY)

    rc_h, out_h, _ = _run_cli(["status", str(repo), "--slice", "alpha-card"], capsys)
    assert rc_h == 0
    assert "TICK-FEAT-ALPHA-CARD" in out_h
    assert "TICK-FEAT-BETA-OTHER" not in out_h

    rc_j, out_j, _ = _run_cli(["status", str(repo), "--slice", "alpha-card", "--format", "json"], capsys)
    assert rc_j == 0
    data = json.loads(out_j)
    assert data["brigade_status"]["active_ticket"]["ticket_id"] == "TICK-FEAT-ALPHA-CARD"


def test_status_with_zero_slices_remains_backward_compatible_idle(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """status with 0 active slices reports IDLE cleanly and exposes empty active_slices in JSON."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _seed_brigade_json(repo, base_branch="main", current_state="IDLE")

    rc, out, _ = _run_cli(["status", str(repo), "--format", "json"], capsys)
    assert rc == 0
    data = json.loads(out)
    assert data["brigade_status"]["current_state"] == "IDLE"
    assert "active_slices" in data
    assert len(data["active_slices"]) == 0


# ---------------------------------------------------------------------------
# 8. Downstream Read-Only Readers & AFK Guard
# ---------------------------------------------------------------------------


def test_brigade_snapshot_reads_active_slices_and_history_without_mutating(tmp_path: Path) -> None:
    """ship/brigade_snapshot.py reads active .edge/slices/*.json + brigade.json history strictly read-only."""
    repo = tmp_path / "repo"
    repo.mkdir()
    gamma_receipt = ExaminerReceipt(verdict="PASS", summary="gamma sealed", ticket_id="TICK-FEAT-GAMMA").to_dict()
    gamma_log = TransitionLog(
        from_state="STAGING",
        to_state="IDLE",
        timestamp=datetime.now(timezone.utc).isoformat(),
        success=True,
        message="Slice TICK-FEAT-GAMMA finished",
        details={"slice_id": "gamma", "ticket_id": "TICK-FEAT-GAMMA", "examiner_receipt": gamma_receipt},
    ).to_dict()
    brigade_file = _seed_brigade_json(repo, current_state="IDLE", history=[gamma_log])

    alpha_ticket = _make_ticket("alpha-snap", ticket_id="TICK-FEAT-ALPHA-SNAP")
    alpha_receipt = ExaminerReceipt(verdict="PASS", summary="alpha sealed", ticket_id=alpha_ticket.ticket_id)
    alpha_gate = TransitionLog(
        from_state="GATE",
        to_state="REVIEW",
        timestamp=datetime.now(timezone.utc).isoformat(),
        success=True,
        message="Gate passed for alpha-snap",
        details={},
    )
    slice_file = _seed_slice_file(
        repo,
        "alpha-snap",
        alpha_ticket,
        current_state=CycleState.STAGING,
        examiner_receipt=alpha_receipt,
        history=[alpha_gate],
    )
    brigade_before = brigade_file.read_bytes()
    slice_before = slice_file.read_bytes()

    ticket, receipt_dict, gate_status, receipts_by_ticket = brigade_snapshot._load_brigade_history_snapshot(repo)
    assert ticket is not None
    assert ticket.ticket_id == "TICK-FEAT-ALPHA-SNAP"
    assert "TICK-FEAT-ALPHA-SNAP" in receipts_by_ticket
    assert "TICK-FEAT-GAMMA" in receipts_by_ticket
    assert receipt_dict is not None and receipt_dict.get("verdict") == "PASS"
    assert gate_status.startswith("PASSED")

    # Strictly read-only
    assert brigade_file.read_bytes() == brigade_before
    assert slice_file.read_bytes() == slice_before


def test_brigade_snapshot_preserves_legacy_active_ticket_fallback_without_triggering_migration(
    tmp_path: Path,
) -> None:
    """brigade_snapshot preserves legacy active_ticket fallback and NEVER triggers slice migration (H9)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    legacy_ticket = _make_ticket("legacy-snap", ticket_id="TICK-FEAT-LEGACY-SNAP")
    legacy_receipt = ExaminerReceipt(verdict="PASS", summary="legacy pass", ticket_id=legacy_ticket.ticket_id).to_dict()
    gate_log = TransitionLog(
        from_state="GATE",
        to_state="REVIEW",
        timestamp=datetime.now(timezone.utc).isoformat(),
        success=True,
        message="Legacy gate passed",
        details={},
    ).to_dict()
    brigade_file = _seed_brigade_json(
        repo,
        current_state="STAGING",
        active_ticket=legacy_ticket.to_dict(),
        active_branch=legacy_ticket.branch_name,
        examiner_receipt=legacy_receipt,
        history=[gate_log],
    )
    before_bytes = brigade_file.read_bytes()

    ticket, receipt_dict, gate_status, receipts_by_ticket = brigade_snapshot._load_brigade_history_snapshot(repo)
    assert ticket is not None and ticket.ticket_id == "TICK-FEAT-LEGACY-SNAP"
    assert receipt_dict is not None and receipt_dict["verdict"] == "PASS"
    assert "TICK-FEAT-LEGACY-SNAP" in receipts_by_ticket
    assert gate_status.startswith("PASSED")

    # Zero migration side effects
    assert not (repo / ".edge" / "slices").exists()
    assert brigade_file.read_bytes() == before_bytes
    # Ensure Slice 1 slice_store module exists so this suite stays anchored on Slice 1
    from tools.brigade import slice_store

    assert callable(slice_store.resolve_slice_ref)


def test_tracker_refs_reads_active_slices_and_history_deduped_excluding_parent(tmp_path: Path) -> None:
    """ship/tracker_refs.py collects issue refs from .edge/slices/*.json + brigade.json history read-only."""
    repo = tmp_path / "repo"
    repo.mkdir()
    hist_entry = TransitionLog(
        from_state="STAGING",
        to_state="IDLE",
        timestamp=datetime.now(timezone.utc).isoformat(),
        success=True,
        message="Finished gamma",
        details={"slice_id": "gamma", "ticket_id": "TICK-GAMMA", "issue_number": 51, "parent_issue": 52},
    ).to_dict()
    brigade_file = _seed_brigade_json(repo, current_state="IDLE", history=[hist_entry])
    s1 = _seed_slice_file(repo, "alpha", _make_ticket("alpha", issue_number=53, parent_issue=52, tracker_offline=False))
    s2 = _seed_slice_file(repo, "beta", _make_ticket("beta", issue_number=54, parent_issue=52, tracker_offline=False))

    b_before, s1_before, s2_before = brigade_file.read_bytes(), s1.read_bytes(), s2.read_bytes()

    issues, parent, offline = tracker_refs.read_brigade_issue_refs(repo)
    assert set(issues) == {51, 53, 54}
    assert 52 not in issues
    assert parent == 52
    assert offline is False

    # Strictly read-only
    assert brigade_file.read_bytes() == b_before
    assert s1.read_bytes() == s1_before
    assert s2.read_bytes() == s2_before


def test_tracker_refs_preserves_legacy_fallback_without_triggering_migration(tmp_path: Path) -> None:
    """tracker_refs preserves legacy brigade.json active_ticket fallback without triggering migration."""
    repo = tmp_path / "repo"
    repo.mkdir()
    legacy_ticket = _make_ticket("legacy-ref", issue_number=77, parent_issue=70, tracker_offline=True)
    brigade_file = _seed_brigade_json(
        repo,
        current_state="SURGERY",
        active_ticket=legacy_ticket.to_dict(),
        active_branch=legacy_ticket.branch_name,
    )
    before_bytes = brigade_file.read_bytes()

    issues, parent, offline = tracker_refs.read_brigade_issue_refs(repo)
    assert issues == [77]
    assert parent == 70
    assert offline is True
    assert not (repo / ".edge" / "slices").exists()
    assert brigade_file.read_bytes() == before_bytes

    from tools.brigade import slice_store

    assert callable(slice_store.finalize_slice_record)


def test_harvester_matching_collects_worktree_aliases_from_slices_and_slice_checkpoints_readonly(
    tmp_path: Path,
) -> None:
    """distill/harvester_matching.py collects worktree aliases from .edge/slices/*.json & *.checkpoint.json."""
    repo = tmp_path / "repo"
    repo.mkdir()
    legacy_wt = "/home/oguz/.treehouse/edge/1/edge"
    slice_wt_a = "/home/oguz/.treehouse/edge/2/edge"
    slice_wt_b = "/home/oguz/.treehouse/edge/3/edge"
    cp_wt_c = "/home/oguz/.treehouse/edge/4/edge"

    brigade_file = _seed_brigade_json(repo, active_worktree=legacy_wt)
    _seed_slice_file(repo, "alpha", _make_ticket("alpha", worktree_path=slice_wt_a))
    _seed_slice_file(repo, "beta", _make_ticket("beta", worktree_path=slice_wt_b))
    _write_json(
        repo / ".edge" / "slices" / "gamma.checkpoint.json",
        Checkpoint(worktree_path=cp_wt_c, active_worktree=cp_wt_c, fsm_state="SURGERY").to_dict(),
    )
    before_bytes = brigade_file.read_bytes()

    aliases = harvester_matching._collect_worktree_aliases(repo)
    assert legacy_wt in aliases
    assert slice_wt_a in aliases
    assert slice_wt_b in aliases
    assert cp_wt_c in aliases
    assert len(aliases) == len(set(aliases))
    assert brigade_file.read_bytes() == before_bytes


@pytest.mark.parametrize("afk_mode", ["strict", "yolo"])
@pytest.mark.parametrize("tool_name", ["write_file", "edit_file", "write_to_file", "replace_file_content"])
@pytest.mark.parametrize(
    "target_path",
    [
        "/repo/.edge/slices/alpha.json",
        "/repo/.edge/slices/alpha.checkpoint.json",
        "/repo/.edge/locks/brigade.lock",
        "/repo/.edge/locks/merge.lock",
        "/repo/.edge/locks/qa.lock",
        r"C:\work\repo\.edge\slices\beta.json",
        r"C:\work\repo\.edge\locks\admission.lock",
    ],
)
def test_afk_guard_denies_mutations_to_edge_slices_and_locks_in_strict_and_yolo_modes(
    afk_mode: str,
    tool_name: str,
    target_path: str,
) -> None:
    """Negative test (ABAC / AFK State Guard): denies AFK mutations to .edge/slices/ and .edge/locks/."""
    payload = {
        "toolCall": {
            "name": tool_name,
            "args": {"Path": target_path},
        }
    }
    res = afk_guard.apply_afk_guard(payload, afk_mode=afk_mode)
    assert res is not None, f"Expected deny for {tool_name} on {target_path} in AFK mode={afk_mode}"
    assert res["decision"] == "deny"

    # Read-only tool calls on .edge/slices/ remain permitted
    read_payload = {"toolCall": {"name": "read_file", "args": {"Path": target_path}}}
    assert afk_guard.apply_afk_guard(read_payload, afk_mode=afk_mode) is None
