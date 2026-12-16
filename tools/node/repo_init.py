"""
Private GitHub repository bootstrapper, guarded CODEOWNERS writer, and bus project registry aggregator.
@intent Create or adopt private Org/personal repos with fail-fast auth (exit 2) and canonical URL deduplication
@concepts federated-bus, repo-init, abac, atomic-state-store
@invariants [INV-BRIGADE-CROSS-OS-ENV], [INV-BRIGADE-ATOMIC-STATE]
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Union

from .bus import LocalBusTransport
from .config import NodeConfig

EXIT_AUTH_REQUIRED: int = 2
PROJECTS_FILENAME: str = "projects.json"


@dataclass
class RepoInitResult:
    """Structured outcome of `edge node repo-init`."""

    canonical_repo_url: str
    repo_full_name: str
    created: bool
    codeowners_written: bool
    projects_registry_path: str = ""
    collaborator_invited: bool = False

    def to_dict(self) -> Dict[str, Any]:
        """Serialize RepoInitResult into a JSON-compatible dictionary."""
        raise NotImplementedError("RepoInitResult.to_dict is not implemented yet")


def normalize_repo_url(raw_url: str) -> str:
    """Normalize git/SSH/HTTPS GitHub repository URLs into canonical lowercase `github.com/<owner>/<repo>`."""
    raise NotImplementedError("normalize_repo_url is not implemented yet")


def ensure_codeowners(repo_path: Path, owners: Sequence[str], *, force: bool = False) -> bool:
    """Atomically write `.github/CODEOWNERS` if absent or `force=True`; preserve existing otherwise."""
    raise NotImplementedError("ensure_codeowners is not implemented yet")


def init_repo(
    config: NodeConfig,
    repo_path: Union[str, Path],
    repo_name: str,
    *,
    transport: Optional[LocalBusTransport] = None,
    github_org: Optional[str] = None,
    force_codeowners: bool = False,
) -> RepoInitResult:
    """Verify remote auth (exit 2 on failure), create/adopt private repo, guard CODEOWNERS, and register in `projects.json`."""
    raise NotImplementedError("init_repo is not implemented yet")


def aggregate_shared_projects(transport: LocalBusTransport) -> Dict[str, Dict[str, Any]]:
    """Aggregate per-node `nodes/<id>/projects.json` registries into canonical URL -> `active_nodes` map."""
    raise NotImplementedError("aggregate_shared_projects is not implemented yet")
