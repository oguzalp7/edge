#!/usr/bin/env python3
"""
RED Unit & Contract Tests for Epic #20 Slice 3 — `edge node repo-init` & Shared-Repo Branch Guard (`#45`):
- `verify_remote_auth_cmd` fail-fast exit `2` before any local/remote mutations
- Private GitHub Org default (`github_org`) vs personal `--private` + collaborator invite fallback
- Org `403` permission error vs existing-repo idempotent adopt
- Guarded `.github/CODEOWNERS` (preserves existing unless `--force`)
- `normalize_repo_url` (`git@github.com:O/R.git`, `ssh://`, `https://github.com/O/R/` -> `github.com/o/r`)
- `projects.json` write + `aggregate_shared_projects` producing `active_nodes`
- Shared-repo branch-prefix guard (`feat/i<num>-` / `feat/<node_id>-` + `status:in-progress`/assignee)
  rejecting colliding branch names on shared repos while leaving single-node repos 100% unaffected
"""

import ast
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Sequence

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import tools.brigade.worktree as brigade_worktree
import tools.gate_cc as gate_cc
import tools.node.bus as node_bus
import tools.node.cli as node_cli
import tools.node.config as node_config
import tools.node.repo_init as node_repo_init
import tools.tracker.backends as tracker_backends
from tools.tracker.models import TrackerAuthError, TrackerError


# ---------------------------------------------------------------------------
# Hermetic Helpers
# ---------------------------------------------------------------------------


def _isolate_repo_init_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Dict[str, Path]:
    for key in (
        "EDGE_HOME",
        "PLUGIN_DATA",
        "PLUGIN_ROOT",
        "EDGE_PLUGIN_ROOT",
        "EDGE_ANTIGRAVITY_DIR",
        "GEMINI_BRAIN_ROOT",
        "GITHUB_TOKEN",
        "GH_TOKEN",
    ):
        monkeypatch.delenv(key, raising=False)

    edge_home = tmp_path / "edge_home"
    ag_dir = tmp_path / "antigravity"
    brain_dir = ag_dir / "brain"
    bus_root = tmp_path / "Edge-Holding-Bus"
    repo_dir = tmp_path / "target_repo"

    for d in (edge_home, brain_dir, bus_root / "nodes", repo_dir):
        d.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("EDGE_HOME", str(edge_home))
    monkeypatch.setenv("PLUGIN_ROOT", str(REPO_ROOT))
    monkeypatch.setenv("EDGE_ANTIGRAVITY_DIR", str(ag_dir))
    monkeypatch.setenv("GEMINI_BRAIN_ROOT", str(brain_dir))
    return {
        "edge_home": edge_home,
        "brain_dir": brain_dir,
        "bus_root": bus_root,
        "repo_dir": repo_dir,
    }


def _patch_tracker_helpers(
    monkeypatch: pytest.MonkeyPatch,
    *,
    verify_fn: Any = None,
    run_checked_fn: Any = None,
    binary_fn: Any = None,
) -> None:
    """Patch tracker backend functions on both tools.tracker.backends and tools.node.repo_init."""
    for mod in (tracker_backends, node_repo_init):
        if verify_fn is not None and hasattr(mod, "verify_remote_auth_cmd"):
            monkeypatch.setattr(mod, "verify_remote_auth_cmd", verify_fn)
        if run_checked_fn is not None and hasattr(mod, "run_tracker_checked"):
            monkeypatch.setattr(mod, "run_tracker_checked", run_checked_fn)
        if binary_fn is not None and hasattr(mod, "binary_exists"):
            monkeypatch.setattr(mod, "binary_exists", binary_fn)


# ---------------------------------------------------------------------------
# 1. Canonical URL Normalization (`github.com/o/r`)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_url", "expected"),
    [
        ("git@github.com:AcmeOrg/Payments-API.git", "github.com/acmeorg/payments-api"),
        ("ssh://git@github.com/AcmeOrg/Payments-API.git", "github.com/acmeorg/payments-api"),
        ("https://github.com/AcmeOrg/Payments-API/", "github.com/acmeorg/payments-api"),
        ("https://github.com/AcmeOrg/Payments-API.git", "github.com/acmeorg/payments-api"),
        ("http://github.com/AcmeOrg/Payments-API", "github.com/acmeorg/payments-api"),
        ("github.com/AcmeOrg/Payments-API", "github.com/acmeorg/payments-api"),
    ],
)
def test_normalize_repo_url_variants(raw_url: str, expected: str) -> None:
    assert node_repo_init.normalize_repo_url(raw_url) == expected


@pytest.mark.parametrize("bad_url", ["", "   ", "not-a-url", "https://github.com/only-owner"])
def test_normalize_repo_url_rejects_invalid(bad_url: str) -> None:
    with pytest.raises(ValueError):
        node_repo_init.normalize_repo_url(bad_url)


# ---------------------------------------------------------------------------
# 2. Fail-Fast Auth Exit 2 Before Any Mutations
# ---------------------------------------------------------------------------


def test_repo_init_auth_failure_exits_2_without_local_or_bus_mutations(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env = _isolate_repo_init_env(monkeypatch, tmp_path)
    cfg = node_config.init_node_config(
        hostname="devbox",
        email_local="alice",
        bus_root=env["bus_root"],
        os_mode="linux",
        maintainer_github="captain-gh",
        github_org="acme-org",
        brain_dir=env["brain_dir"],
    )

    def _fail_auth(*args: Any, **kwargs: Any) -> None:
        raise TrackerAuthError("gh auth check failed: not logged in")

    commands_executed: List[List[str]] = []

    def _unexpected_run(cmd: Sequence[str], cwd: Any, **kw: Any) -> str:
        commands_executed.append(list(cmd))
        return ""

    _patch_tracker_helpers(
        monkeypatch,
        verify_fn=_fail_auth,
        run_checked_fn=_unexpected_run,
        binary_fn=lambda name, cwd=None: name == "gh",
    )

    with pytest.raises(TrackerAuthError):
        node_repo_init.init_repo(cfg, env["repo_dir"], "billing-app")

    rc = node_cli.main(["repo-init", "billing-app", "--repo-path", str(env["repo_dir"])])
    capsys.readouterr()
    assert rc == node_repo_init.EXIT_AUTH_REQUIRED == 2
    assert commands_executed == []
    assert not (env["repo_dir"] / ".github" / "CODEOWNERS").exists()
    assert not (env["bus_root"] / "nodes" / cfg.node_id / "projects.json").exists()


# ---------------------------------------------------------------------------
# 3. Private Org Default vs Personal `--private` + Collaborator Invite
# ---------------------------------------------------------------------------


def test_repo_init_org_private_default_and_personal_collaborator_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _isolate_repo_init_env(monkeypatch, tmp_path)

    # Case A: Org configured (`github_org="acme-org"`) -> private org repo + CODEOWNERS + projects.json
    cfg_org = node_config.init_node_config(
        hostname="devbox",
        email_local="alice",
        bus_root=env["bus_root"],
        os_mode="linux",
        maintainer_github="captain-gh",
        github_org="acme-org",
        brain_dir=env["brain_dir"],
    )
    org_cmds: List[List[str]] = []

    def _run_org(cmd: Sequence[str], cwd: Any, **kw: Any) -> str:
        org_cmds.append(list(cmd))
        return "https://github.com/acme-org/payments-svc\n"

    _patch_tracker_helpers(
        monkeypatch,
        verify_fn=lambda *a, **kw: None,
        run_checked_fn=_run_org,
        binary_fn=lambda name, cwd=None: name == "gh",
    )

    res_org = node_repo_init.init_repo(cfg_org, env["repo_dir"], "payments-svc")
    assert res_org.created is True
    assert res_org.canonical_repo_url == "github.com/acme-org/payments-svc"
    assert res_org.codeowners_written is True
    assert any("--private" in cmd and any("acme-org/payments-svc" in tok for tok in cmd) for cmd in org_cmds)

    co_path = env["repo_dir"] / ".github" / "CODEOWNERS"
    assert co_path.is_file()
    assert "@captain-gh" in co_path.read_text(encoding="utf-8")

    # Case B: No org configured -> personal `--private` repo + collaborator invite for `maintainer_github`
    repo_personal = tmp_path / "personal_repo"
    repo_personal.mkdir(parents=True)
    cfg_personal = node_config.NodeConfig(
        node_id=cfg_org.node_id,
        hostname=cfg_org.hostname,
        email_local=cfg_org.email_local,
        os=cfg_org.os,
        bus_root=str(env["bus_root"]),
        maintainer_github="captain-gh",
        github_org="",
    )
    personal_cmds: List[List[str]] = []

    def _run_personal(cmd: Sequence[str], cwd: Any, **kw: Any) -> str:
        personal_cmds.append(list(cmd))
        joined = " ".join(cmd)
        if "repo create" in joined:
            return "https://github.com/alice-gh/solo-app\n"
        return "{}\n"

    _patch_tracker_helpers(
        monkeypatch,
        verify_fn=lambda *a, **kw: None,
        run_checked_fn=_run_personal,
        binary_fn=lambda name, cwd=None: name == "gh",
    )

    res_personal = node_repo_init.init_repo(cfg_personal, repo_personal, "solo-app")
    assert res_personal.created is True
    assert res_personal.canonical_repo_url == "github.com/alice-gh/solo-app"
    assert res_personal.collaborator_invited is True
    assert any("--private" in cmd for cmd in personal_cmds)
    assert any("collaborators/captain-gh" in " ".join(cmd) for cmd in personal_cmds)


# ---------------------------------------------------------------------------
# 4. Org 403 Permission Failure vs Existing-Repo Idempotent Adopt & CODEOWNERS Guard
# ---------------------------------------------------------------------------


def test_repo_init_org_403_errors_while_existing_repo_adopts_idempotently(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _isolate_repo_init_env(monkeypatch, tmp_path)
    cfg = node_config.init_node_config(
        hostname="devbox",
        email_local="alice",
        bus_root=env["bus_root"],
        os_mode="linux",
        maintainer_github="captain-gh",
        github_org="locked-org",
        brain_dir=env["brain_dir"],
    )

    # Case A: Org HTTP 403 -> raises TrackerError, does not write projects.json
    def _run_403(cmd: Sequence[str], cwd: Any, **kw: Any) -> str:
        raise TrackerError("gh rate-limited or forbidden (rc=1): HTTP 403 Resource not accessible by integration")

    _patch_tracker_helpers(
        monkeypatch,
        verify_fn=lambda *a, **kw: None,
        run_checked_fn=_run_403,
        binary_fn=lambda name, cwd=None: name == "gh",
    )
    with pytest.raises(TrackerError):
        node_repo_init.init_repo(cfg, env["repo_dir"], "forbidden-app")
    assert not (env["bus_root"] / "nodes" / cfg.node_id / "projects.json").exists()

    # Case B: Existing repo ("Name already exists") -> idempotent adopt + preserves existing CODEOWNERS
    existing_co = env["repo_dir"] / ".github" / "CODEOWNERS"
    existing_co.parent.mkdir(parents=True, exist_ok=True)
    existing_co.write_text("* @existing-team\n", encoding="utf-8")

    def _run_exists(cmd: Sequence[str], cwd: Any, **kw: Any) -> str:
        joined = " ".join(cmd)
        if "repo create" in joined:
            raise TrackerError("gh failed (rc=1): GraphQL: Name already exists on this account")
        if "repo view" in joined:
            return "https://github.com/locked-org/existing-app\n"
        return ""

    _patch_tracker_helpers(
        monkeypatch,
        verify_fn=lambda *a, **kw: None,
        run_checked_fn=_run_exists,
        binary_fn=lambda name, cwd=None: name == "gh",
    )
    res_adopt = node_repo_init.init_repo(cfg, env["repo_dir"], "existing-app")
    assert res_adopt.created is False
    assert res_adopt.canonical_repo_url == "github.com/locked-org/existing-app"
    assert res_adopt.codeowners_written is False
    assert existing_co.read_text(encoding="utf-8") == "* @existing-team\n"


def test_ensure_codeowners_preserves_existing_unless_force(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    assert node_repo_init.ensure_codeowners(repo, ["captain-gh"]) is True
    co_file = repo / ".github" / "CODEOWNERS"
    assert "@captain-gh" in co_file.read_text(encoding="utf-8")

    co_file.write_text("* @custom-owner\n", encoding="utf-8")
    assert node_repo_init.ensure_codeowners(repo, ["captain-gh"], force=False) is False
    assert co_file.read_text(encoding="utf-8") == "* @custom-owner\n"

    assert node_repo_init.ensure_codeowners(repo, ["captain-gh"], force=True) is True
    assert "@captain-gh" in co_file.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 5. Bus `projects.json` Aggregation (`active_nodes` Deduplication)
# ---------------------------------------------------------------------------


def test_aggregate_shared_projects_normalizes_urls_and_computes_active_nodes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _isolate_repo_init_env(monkeypatch, tmp_path)
    bus_root = env["bus_root"]
    transport = node_bus.LocalBusTransport(bus_root)

    transport.write_json_atomic(
        Path("nodes") / "laptop__alice__win" / "projects.json",
        {
            "node_id": "laptop__alice__win",
            "projects": [
                {"canonical_repo_url": "git@github.com:Acme/Payments.git", "name": "payments"},
                {"canonical_repo_url": "https://github.com/acme/solo-tool/", "name": "solo-tool"},
            ],
        },
    )
    transport.write_json_atomic(
        Path("nodes") / "desktop__bob__mac" / "projects.json",
        {
            "node_id": "desktop__bob__mac",
            "projects": [
                {"canonical_repo_url": "https://github.com/acme/payments/", "name": "payments"},
            ],
        },
    )

    aggregated = node_repo_init.aggregate_shared_projects(transport)
    assert "github.com/acme/payments" in aggregated
    assert aggregated["github.com/acme/payments"]["active_nodes"] == [
        "desktop__bob__mac",
        "laptop__alice__win",
    ]
    assert aggregated["github.com/acme/solo-tool"]["active_nodes"] == ["laptop__alice__win"]


# ---------------------------------------------------------------------------
# 6. Shared-Repo Branch-Prefix Guard vs Single-Node Backward Compatibility
# ---------------------------------------------------------------------------


def test_shared_repo_branch_guard_enforces_prefix_and_leaves_single_node_unaffected(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Single-node repo: legacy branch names pass unconditionally
    ok_single, msg_single = brigade_worktree.validate_shared_repo_branch_guard(
        "brigade/TICK-101", is_shared_repo=False
    )
    assert ok_single is True
    assert msg_single == ""

    # Shared repo: rejects colliding / unscoped branch names
    for bad_branch in ("feat/my-branch", "brigade/TICK-101", "main", "fix/unscoped"):
        ok_bad, reason_bad = brigade_worktree.validate_shared_repo_branch_guard(
            bad_branch,
            is_shared_repo=True,
            node_id="laptop__alice__win",
        )
        assert ok_bad is False
        assert reason_bad

    # Shared repo: `feat/i<num>-...` requires `status:in-progress` label OR non-empty assignee
    ok_unclaimed, reason_unclaimed = brigade_worktree.validate_shared_repo_branch_guard(
        "feat/i45-updater",
        is_shared_repo=True,
        node_id="laptop__alice__win",
        issue_number=45,
        issue_labels=[],
        issue_assignee="",
    )
    assert ok_unclaimed is False
    assert "in-progress" in reason_unclaimed.lower() or "assignee" in reason_unclaimed.lower()

    ok_claimed_label, _ = brigade_worktree.validate_shared_repo_branch_guard(
        "feat/i45-updater",
        is_shared_repo=True,
        node_id="laptop__alice__win",
        issue_number=45,
        issue_labels=["status:in-progress"],
    )
    assert ok_claimed_label is True

    ok_claimed_assignee, _ = brigade_worktree.validate_shared_repo_branch_guard(
        "feat/i45-updater",
        is_shared_repo=True,
        node_id="laptop__alice__win",
        issue_number=45,
        issue_assignee="alice",
    )
    assert ok_claimed_assignee is True

    # Shared repo: `feat/<node_id>-...` allowed only for matching node_id
    ok_node_branch, _ = brigade_worktree.validate_shared_repo_branch_guard(
        "feat/laptop__alice__win-sync-fix",
        is_shared_repo=True,
        node_id="laptop__alice__win",
    )
    assert ok_node_branch is True

    ok_other_node, _ = brigade_worktree.validate_shared_repo_branch_guard(
        "feat/desktop__bob__mac-sync-fix",
        is_shared_repo=True,
        node_id="laptop__alice__win",
    )
    assert ok_other_node is False

    # Wired into `acquire_worktree`: rejects colliding branch on shared repo BEFORE invoking backend
    backend_called = False

    def _spy_run(*args: Any, **kwargs: Any) -> Any:
        nonlocal backend_called
        backend_called = True
        return 0, "", ""

    monkeypatch.setattr(brigade_worktree, "run_command", _spy_run)
    ok_acq, wt_path, err_acq = brigade_worktree.acquire_worktree(
        tmp_path,
        branch_name="feat/colliding-branch",
        is_shared_repo=True,
        node_id="laptop__alice__win",
    )
    assert ok_acq is False
    assert wt_path == ""
    assert err_acq
    assert backend_called is False


# ---------------------------------------------------------------------------
# 7. Standards Gate: CC <= 10 & Stdlib-Only
# ---------------------------------------------------------------------------


def test_slice3_repo_init_and_worktree_cc_budget_and_stdlib_only() -> None:
    files = [
        REPO_ROOT / "tools" / "node" / "repo_init.py",
        REPO_ROOT / "tools" / "brigade" / "worktree.py",
    ]
    stdlib_names = sys.stdlib_module_names
    for path in files:
        src = path.read_text(encoding="utf-8")
        cc_res = gate_cc.compute_py_fallback_max_cc(src)
        assert cc_res is not None
        max_cc, fn_name = cc_res
        assert max_cc <= 10, f"{path.name}:{fn_name} has CC={max_cc} > 10"

        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top in stdlib_names or top == "tools"
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".")[0]
                assert top in stdlib_names or top == "tools"
