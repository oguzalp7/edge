"""Shared pytest fixtures for hermetic edge test isolation."""

import hashlib
from pathlib import Path
from typing import Iterator, Optional, Tuple

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
REPO_BRIGADE_JSON = REPO_ROOT / ".edge" / "brigade.json"


def _snapshot_repo_file(path: Path) -> Tuple[bool, Optional[str]]:
    """Capture existence and SHA-256 digest of a tracked/runtime repo state file."""
    if not path.exists():
        return (False, None)
    if path.is_file():
        return (True, hashlib.sha256(path.read_bytes()).hexdigest())
    return (True, "<non-file>")


@pytest.fixture(autouse=True)
def _isolate_edge_worktree_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """Isolate EDGE_HOME to a temp directory and disable live worktree leasing by default."""
    edge_home = tmp_path_factory.mktemp("edge_home")
    monkeypatch.setenv("EDGE_HOME", str(edge_home))
    monkeypatch.setenv("EDGE_WORKTREE_BACKEND", "none")


@pytest.fixture(autouse=True)
def _guard_repo_brigade_json_immutability() -> Iterator[None]:
    """Fail loudly if any test creates, deletes, or mutates <REPO_ROOT>/.edge/brigade.json (§6.3)."""
    before = _snapshot_repo_file(REPO_BRIGADE_JSON)
    yield
    after = _snapshot_repo_file(REPO_BRIGADE_JSON)
    if after != before:
        pytest.fail(
            "Repository state immutability violation (coding_standards.md §6.3): "
            f"{REPO_BRIGADE_JSON} changed during test (before={before}, after={after}). "
            "Pass an isolated temp 'cwd' in test payloads instead of falling back to os.getcwd()."
        )
