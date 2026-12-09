"""RED contract and integration tests for Slice D1:
- [INV-BRIGADE-ATOMIC-STATE]: Zero target unlink() before replacement; atomic os.replace() across
  FsmCoreMixin.save, FsmPauseResumeMixin._write_checkpoint_atomic/_archive_checkpoint_file, and
  flight_io.atomic_write_text_file.
- [INV-BRIGADE-FAIL-FAST-AUTH]: Live remote auth verification (verify_auth) on TrackerBackend
  implementations and preflight_ticket_tracker before finish_slice executes any git merge.
"""

import ast
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools.brigade import flight_io, tracker_hooks
from tools.brigade.fsm import BrigadeFSM
from tools.brigade.models import Checkpoint, CycleState, Ticket
from tools.tracker import backends, gh_axi_backend, gh_cli_backend
from tools.tracker.gh_axi_backend import GhAxiBackend
from tools.tracker.gh_cli_backend import GhCliBackend
from tools.tracker.local_backend import LocalTrackerBackend
from tools.tracker.models import TrackerAuthError


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr}"
    return proc.stdout.strip()


def _init_git_repo(
    repo: Path,
    branch: str = "main",
    remote_url: Optional[str] = None,
) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "checkout", "-B", branch)
    _git(repo, "config", "user.email", "d1-test@example.com")
    _git(repo, "config", "user.name", "D1 Test")
    (repo / "README.md").write_text("# D1 Repo\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "--no-gpg-sign", "-m", "chore: initial commit")
    if remote_url:
        _git(repo, "remote", "add", "origin", remote_url)
    return repo


def _make_ticket(
    branch_name: str = "feat/d1-slice",
    issue_number: Optional[int] = 42,
    tracker_offline: bool = False,
) -> Ticket:
    return Ticket(
        ticket_id="TICK-FEAT-D1",
        track="feature",
        domain="brigade",
        rule_id="SLICE-D1",
        severity="NORMAL",
        target_file="tools/brigade/tracker_hooks.py",
        line_number=1,
        fingerprint="fp-d1-test",
        description="D1 atomic state and fail-fast auth preflight",
        suggested_fix="Enforce atomic replace and live verify_auth",
        branch_name=branch_name,
        test_seam_command="pytest -q tests/test_d1_brigade_atomic_auth.py",
        issue_number=issue_number,
        tracker_offline=tracker_offline,
    )


def _make_checkpoint(reason: str) -> Checkpoint:
    return Checkpoint(
        paused_at="2026-12-09T10:00:00+00:00",
        reason=reason,
        base_branch="main",
        active_branch="feat/d1-slice",
        worktree_path=None,
        active_worktree=None,
        active_ticket=None,
        stashed_ticket=None,
        fsm_state=CycleState.STAGING.value,
        completed_substeps=["step-1"],
        pending_substeps=["step-2"],
        wip_commit_sha="abc1234",
        has_uncommitted_work=False,
        next_action="resume",
    )


def _patch_tracker_cmd(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[Sequence[str], Any, Dict[str, Any]], Tuple[int, str, str]],
) -> List[Tuple[List[str], Any, Dict[str, Any]]]:
    """Intercept run_tracker_cmd across backends & backend modules while blocking stray gh/gh-axi subprocesses."""
    recorded: List[Tuple[List[str], Any, Dict[str, Any]]] = []
    real_subprocess_run = subprocess.run

    def _fake_run_tracker_cmd(
        cmd: Sequence[str],
        cwd: Any,
        *,
        strip: bool = False,
        timeout: int = 120,
    ) -> Tuple[int, str, str]:
        kwargs: Dict[str, Any] = {"strip": strip, "timeout": timeout}
        recorded.append((list(cmd), cwd, kwargs))
        return handler(cmd, cwd, kwargs)

    def _guarded_subprocess_run(cmd: Any, *args: Any, **kwargs: Any) -> Any:
        exe = str(cmd[0]) if isinstance(cmd, (list, tuple)) and cmd else str(cmd)
        exe_name = Path(exe).name.lower()
        if exe_name in ("gh", "gh.exe", "gh-axi", "gh-axi.exe"):
            raise AssertionError(f"Unexpected unmocked tracker subprocess: {cmd!r}")
        return real_subprocess_run(cmd, *args, **kwargs)

    monkeypatch.setattr(backends, "run_tracker_cmd", _fake_run_tracker_cmd)
    monkeypatch.setattr(gh_cli_backend, "run_tracker_cmd", _fake_run_tracker_cmd, raising=False)
    monkeypatch.setattr(gh_axi_backend, "run_tracker_cmd", _fake_run_tracker_cmd, raising=False)
    monkeypatch.setattr(subprocess, "run", _guarded_subprocess_run)
    return recorded


def _install_atomic_spies(
    monkeypatch: pytest.MonkeyPatch,
    forbidden_targets: Sequence[Path],
) -> Tuple[List[Path], List[Tuple[Path, Path]]]:
    """Guard forbidden target paths from Path.unlink() and record all os.replace() calls."""
    forbidden_resolved = {p.resolve() for p in forbidden_targets}
    unlinked: List[Path] = []
    replaced: List[Tuple[Path, Path]] = []
    real_unlink = Path.unlink
    real_replace = os.replace

    def _guarded_unlink(self: Path, *args: Any, **kwargs: Any) -> None:
        resolved = self.resolve()
        unlinked.append(resolved)
        if resolved in forbidden_resolved:
            raise AssertionError(f"target must not be unlinked before replace: {resolved}")
        return real_unlink(self, *args, **kwargs)

    def _spy_replace(src: Any, dst: Any) -> None:
        replaced.append((Path(src).resolve(), Path(dst).resolve()))
        return real_replace(src, dst)

    monkeypatch.setattr(Path, "unlink", _guarded_unlink)
    monkeypatch.setattr(os, "replace", _spy_replace)
    return unlinked, replaced


# =============================================================================
# 1. [INV-BRIGADE-ATOMIC-STATE] — Zero unlink()-before-replace & os.replace()
# =============================================================================


def test_d1_fsm_save_overwrites_existing_brigade_json_atomically_without_unlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "fsm-atomic-repo"
    repo.mkdir(parents=True)
    fsm = BrigadeFSM(repo)
    fsm.state.base_branch = "initial-branch"
    fsm.save()
    assert fsm.state_file.is_file()

    unlinked, replaced = _install_atomic_spies(monkeypatch, [fsm.state_file])

    fsm.state.base_branch = "updated-branch"
    fsm.save()

    assert fsm.state_file.resolve() not in unlinked
    assert any(dst == fsm.state_file.resolve() for _, dst in replaced), (
        "FsmCoreMixin.save must replace brigade.json via os.replace()"
    )
    persisted = json.loads(fsm.state_file.read_text(encoding="utf-8"))
    assert persisted["base_branch"] == "updated-branch"


def test_d1_pause_resume_checkpoint_write_and_archive_use_os_replace_without_unlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "checkpoint-atomic-repo"
    repo.mkdir(parents=True)
    fsm = BrigadeFSM(repo)
    bak_file = fsm.checkpoint_file.with_suffix(".json.bak")

    # Seed existing checkpoint.json and checkpoint.json.bak
    fsm.checkpoint_file.parent.mkdir(parents=True, exist_ok=True)
    fsm.checkpoint_file.write_text(json.dumps(_make_checkpoint("OLD_CHECKPOINT").to_dict()), encoding="utf-8")
    bak_file.write_text(json.dumps(_make_checkpoint("OLD_BACKUP").to_dict()), encoding="utf-8")

    unlinked, replaced = _install_atomic_spies(monkeypatch, [fsm.checkpoint_file, bak_file])

    # 1. Overwrite existing checkpoint.json atomically
    fsm._write_checkpoint_atomic(_make_checkpoint("FRESH_CHECKPOINT"))

    assert fsm.checkpoint_file.resolve() not in unlinked
    assert any(dst == fsm.checkpoint_file.resolve() for _, dst in replaced), (
        "_write_checkpoint_atomic must replace checkpoint.json via os.replace()"
    )
    loaded_cp = json.loads(fsm.checkpoint_file.read_text(encoding="utf-8"))
    assert loaded_cp["reason"] == "FRESH_CHECKPOINT"

    # 2. Archive checkpoint.json -> existing checkpoint.json.bak atomically
    replaced.clear()
    fsm._archive_checkpoint_file()

    assert bak_file.resolve() not in unlinked, (
        "_archive_checkpoint_file must not unlink existing checkpoint.json.bak before replacement"
    )
    assert fsm.checkpoint_file.resolve() not in unlinked, (
        "_archive_checkpoint_file must replace checkpoint.json -> checkpoint.json.bak via os.replace()"
    )
    assert any(dst == bak_file.resolve() for _, dst in replaced), (
        "_archive_checkpoint_file must use os.replace(checkpoint_file, bak_file)"
    )
    assert bak_file.is_file()
    assert not fsm.checkpoint_file.exists()
    archived_cp = json.loads(bak_file.read_text(encoding="utf-8"))
    assert archived_cp["reason"] == "FRESH_CHECKPOINT"


def test_d1_flight_io_atomic_write_text_file_overwrites_without_unlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "flights" / "TICK-D1.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("old-flight-log\n", encoding="utf-8")

    unlinked, replaced = _install_atomic_spies(monkeypatch, [target])

    updated_content = "updated-flight-log — UTF-8 ✓\n"
    flight_io.atomic_write_text_file(target, updated_content)

    assert target.resolve() not in unlinked
    assert any(dst == target.resolve() for _, dst in replaced), (
        "flight_io.atomic_write_text_file must replace target via os.replace()"
    )
    assert target.read_text(encoding="utf-8") == updated_content

    # Preserves parent directory auto-creation for brand-new nested paths
    nested_new = tmp_path / "deep" / "nested" / "flight.json"
    flight_io.atomic_write_text_file(nested_new, '{"ok": true}\n')
    assert nested_new.read_text(encoding="utf-8") == '{"ok": true}\n'


def test_d1_static_ast_guard_no_unlink_before_rename_in_tools_brigade() -> None:
    brigade_dir = ROOT_DIR / "tools" / "brigade"
    key_files = {
        brigade_dir / "fsm_ops" / "core_mixin.py",
        brigade_dir / "fsm_ops" / "pause_resume.py",
        brigade_dir / "flight_io.py",
    }
    for kf in key_files:
        assert kf.is_file(), f"Expected brigade module to exist: {kf}"

    unlink_and_rename_violations: List[str] = []
    key_file_rename_violations: List[str] = []

    for py_file in sorted(brigade_dir.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        rel = py_file.relative_to(ROOT_DIR).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                attrs = {
                    call.func.attr
                    for call in ast.walk(node)
                    if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                }
                if "unlink" in attrs and "rename" in attrs:
                    unlink_and_rename_violations.append(f"{rel}:{node.lineno} ({node.name})")
                if py_file in key_files and "rename" in attrs:
                    key_file_rename_violations.append(f"{rel}:{node.lineno} ({node.name})")

    assert unlink_and_rename_violations == [], (
        f"Non-atomic unlink()+rename() pattern detected in tools/brigade: {unlink_and_rename_violations}"
    )
    assert key_file_rename_violations == [], (
        f"Expected os.replace() instead of Path.rename() in atomic persistence modules: {key_file_rename_violations}"
    )


# =============================================================================
# 2. [INV-BRIGADE-FAIL-FAST-AUTH] — Live verify_auth() & finish_slice preflight
# =============================================================================


def test_d1_tracker_protocol_and_local_backend_verify_auth_zero_subprocess(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert hasattr(backends.TrackerBackend, "verify_auth"), (
        "TrackerBackend Protocol must declare verify_auth(self) -> None"
    )
    local_backend = LocalTrackerBackend(tmp_path)
    assert hasattr(local_backend, "verify_auth"), (
        "LocalTrackerBackend must implement verify_auth(self) -> None"
    )

    calls = _patch_tracker_cmd(
        monkeypatch,
        lambda _cmd, _cwd, _kw: (0, "", ""),
    )

    def _forbid_subprocess(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"LocalTrackerBackend.verify_auth must not spawn subprocesses: {args!r}")

    monkeypatch.setattr(subprocess, "run", _forbid_subprocess)

    result = local_backend.verify_auth()
    assert result is None
    assert calls == []


def test_d1_gh_cli_backend_verify_auth_passes_on_rc_zero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = GhCliBackend(tmp_path)
    assert hasattr(backend, "verify_auth"), "GhCliBackend must implement verify_auth(self) -> None"

    calls = _patch_tracker_cmd(
        monkeypatch,
        lambda _cmd, _cwd, _kw: (0, "Logged in to github.com as octocat\n", ""),
    )

    backend.verify_auth()
    assert len(calls) == 1
    cmd, _cwd, kw = calls[0]
    assert cmd == ["gh", "auth", "status"]
    assert kw.get("timeout") == 15


@pytest.mark.parametrize(
    ("returncode", "stderr_text"),
    [
        (1, "You are not logged into any GitHub hosts. Run gh auth login."),
        (1, "Token expired"),
    ],
    ids=["gh-cli-not-logged-in", "gh-cli-token-expired-generic"],
)
def test_d1_gh_cli_backend_verify_auth_raises_auth_error_on_nonzero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    returncode: int,
    stderr_text: str,
) -> None:
    backend = GhCliBackend(tmp_path)
    assert hasattr(backend, "verify_auth"), "GhCliBackend must implement verify_auth(self) -> None"

    calls = _patch_tracker_cmd(
        monkeypatch,
        lambda _cmd, _cwd, _kw: (returncode, "", stderr_text),
    )

    with pytest.raises(TrackerAuthError) as exc_info:
        backend.verify_auth()

    assert exc_info.value.exit_code == 2
    msg = str(exc_info.value)
    assert "gh auth login" in msg or "--offline" in msg or "EDGE_TRACKER=local" in msg
    assert len(calls) == 1
    assert calls[0][0] == ["gh", "auth", "status"]


def test_d1_gh_axi_backend_verify_auth_passes_on_rc_zero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = GhAxiBackend(tmp_path)
    assert hasattr(backend, "verify_auth"), "GhAxiBackend must implement verify_auth(self) -> None"

    calls = _patch_tracker_cmd(
        monkeypatch,
        lambda _cmd, _cwd, _kw: (0, '{"login": "octocat"}\n', ""),
    )

    backend.verify_auth()
    assert len(calls) == 1
    cmd, _cwd, kw = calls[0]
    assert cmd == ["gh-axi", "api", "/user"]
    assert kw.get("timeout") == 15


@pytest.mark.parametrize(
    ("returncode", "stderr_text"),
    [
        (1, "HTTP 401: Bad credentials"),
        (1, "Token expired"),
    ],
    ids=["gh-axi-unauthorized", "gh-axi-token-expired-generic"],
)
def test_d1_gh_axi_backend_verify_auth_raises_auth_error_on_nonzero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    returncode: int,
    stderr_text: str,
) -> None:
    backend = GhAxiBackend(tmp_path)
    assert hasattr(backend, "verify_auth"), "GhAxiBackend must implement verify_auth(self) -> None"

    calls = _patch_tracker_cmd(
        monkeypatch,
        lambda _cmd, _cwd, _kw: (returncode, "", stderr_text),
    )

    with pytest.raises(TrackerAuthError) as exc_info:
        backend.verify_auth()

    assert exc_info.value.exit_code == 2
    msg = str(exc_info.value)
    assert "gh-axi" in msg or "--offline" in msg or "EDGE_TRACKER=local" in msg
    assert len(calls) == 1
    assert calls[0][0] == ["gh-axi", "api", "/user"]


def test_d1_resolve_backend_remains_pure_without_auth_subprocesses(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_git_repo(tmp_path / "pure-resolve-repo", remote_url="https://github.com/acme/demo.git")
    monkeypatch.delenv("EDGE_TRACKER", raising=False)

    calls = _patch_tracker_cmd(
        monkeypatch,
        lambda _cmd, _cwd, _kw: (0, "", ""),
    )
    verify_calls: List[str] = []
    monkeypatch.setattr(GhAxiBackend, "verify_auth", lambda self: verify_calls.append("gh-axi"), raising=False)
    monkeypatch.setattr(GhCliBackend, "verify_auth", lambda self: verify_calls.append("gh"), raising=False)

    monkeypatch.setattr(shutil, "which", lambda name, *_a, **_kw: "/usr/bin/gh-axi" if name == "gh-axi" else None)
    b_axi = backends.resolve_backend(repo)
    assert isinstance(b_axi, GhAxiBackend)

    monkeypatch.setattr(shutil, "which", lambda name, *_a, **_kw: "/usr/bin/gh" if name == "gh" else None)
    b_cli = backends.resolve_backend(repo)
    assert isinstance(b_cli, GhCliBackend)

    assert calls == [], f"resolve_backend must not invoke run_tracker_cmd: {calls}"
    assert verify_calls == [], f"resolve_backend must not invoke verify_auth: {verify_calls}"


@pytest.mark.parametrize(
    ("binary_name", "expected_cmd"),
    [
        ("gh-axi", ["gh-axi", "api", "/user"]),
        ("gh", ["gh", "auth", "status"]),
    ],
    ids=["preflight-gh-axi-remote", "preflight-gh-cli-remote"],
)
def test_d1_preflight_ticket_tracker_verifies_live_remote_auth(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    binary_name: str,
    expected_cmd: List[str],
) -> None:
    repo = _init_git_repo(tmp_path / f"preflight-{binary_name}", remote_url="https://github.com/acme/demo.git")
    monkeypatch.delenv("EDGE_TRACKER", raising=False)
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name, *_a, **_kw: f"/usr/bin/{binary_name}" if name == binary_name else None,
    )

    ticket = _make_ticket(issue_number=42, tracker_offline=False)

    # Unauthenticated remote backend fails fast with TrackerAuthError(exit_code=2)
    fail_calls = _patch_tracker_cmd(
        monkeypatch,
        lambda _cmd, _cwd, _kw: (1, "", "Token expired"),
    )
    with pytest.raises(TrackerAuthError) as exc_info:
        tracker_hooks.preflight_ticket_tracker(repo, ticket, offline=False)

    assert exc_info.value.exit_code == 2
    assert len(fail_calls) == 1
    assert fail_calls[0][0] == expected_cmd

    # Authenticated remote backend succeeds cleanly
    ok_calls = _patch_tracker_cmd(
        monkeypatch,
        lambda _cmd, _cwd, _kw: (0, "ok\n", ""),
    )
    tracker_hooks.preflight_ticket_tracker(repo, ticket, offline=False)
    assert len(ok_calls) == 1
    assert ok_calls[0][0] == expected_cmd


def test_d1_preflight_ticket_tracker_skips_auth_for_offline_local_or_no_remote(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gh_repo = _init_git_repo(tmp_path / "preflight-gh", remote_url="https://github.com/acme/demo.git")
    no_remote_repo = _init_git_repo(tmp_path / "preflight-no-remote", remote_url=None)
    monkeypatch.setattr(shutil, "which", lambda name, *_a, **_kw: f"/usr/bin/{name}")

    calls = _patch_tracker_cmd(
        monkeypatch,
        lambda _cmd, _cwd, _kw: (1, "", "must not be called"),
    )
    ticket = _make_ticket(issue_number=42, tracker_offline=False)

    # 1. Explicit offline=True
    monkeypatch.delenv("EDGE_TRACKER", raising=False)
    tracker_hooks.preflight_ticket_tracker(gh_repo, ticket, offline=True)

    # 2. EDGE_TRACKER=local
    monkeypatch.setenv("EDGE_TRACKER", "local")
    tracker_hooks.preflight_ticket_tracker(gh_repo, ticket, offline=False)

    # 3. Repo without a GitHub remote
    monkeypatch.delenv("EDGE_TRACKER", raising=False)
    tracker_hooks.preflight_ticket_tracker(no_remote_repo, ticket, offline=False)

    # 4. Ticket with issue_number=None on GitHub remote repo
    tracker_hooks.preflight_ticket_tracker(gh_repo, _make_ticket(issue_number=None), offline=False)

    assert calls == [], f"Offline/local/no-remote preflight must run zero auth subprocesses: {calls}"


@pytest.mark.parametrize(
    ("binary_name", "expected_cmd"),
    [
        ("gh-axi", ["gh-axi", "api", "/user"]),
        ("gh", ["gh", "auth", "status"]),
    ],
    ids=["finish-slice-gh-axi-unauth", "finish-slice-gh-cli-unauth"],
)
def test_d1_finish_slice_blocks_before_git_merge_when_remote_auth_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    binary_name: str,
    expected_cmd: List[str],
) -> None:
    repo = _init_git_repo(
        tmp_path / f"finish-guard-{binary_name}",
        branch="main",
        remote_url="https://github.com/acme/demo.git",
    )
    feature_branch = "feat/d1-preflight-guard"
    _git(repo, "checkout", "-b", feature_branch)
    (repo / "feature.txt").write_text("unmerged feature work\n", encoding="utf-8")
    _git(repo, "add", "feature.txt")
    _git(repo, "commit", "--no-gpg-sign", "-m", "feat: ahead of main")
    _git(repo, "checkout", "main")
    main_head_before = _git(repo, "rev-parse", "main")

    fsm = BrigadeFSM(repo)
    fsm.state.base_branch = "main"
    fsm.state.current_state = CycleState.STAGING
    fsm.state.active_branch = feature_branch
    fsm.state.active_ticket = _make_ticket(
        branch_name=feature_branch,
        issue_number=42,
        tracker_offline=False,
    )
    fsm.save()

    monkeypatch.delenv("EDGE_TRACKER", raising=False)
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name, *_a, **_kw: f"/usr/bin/{binary_name}" if name == binary_name else None,
    )
    auth_calls = _patch_tracker_cmd(
        monkeypatch,
        lambda _cmd, _cwd, _kw: (1, "", "not logged into github.com"),
    )

    with pytest.raises(TrackerAuthError) as exc_info:
        fsm.finish_slice(offline=False)

    assert exc_info.value.exit_code == 2
    assert len(auth_calls) == 1
    assert auth_calls[0][0] == expected_cmd
    assert _git(repo, "rev-parse", "main") == main_head_before, (
        "main HEAD SHA must remain unchanged when finish_slice preflight auth fails"
    )
    assert fsm.state.current_state == CycleState.STAGING
    assert BrigadeFSM(repo).state.current_state == CycleState.STAGING
