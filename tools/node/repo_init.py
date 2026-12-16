"""
Private GitHub repository bootstrapper, guarded CODEOWNERS writer, and bus project registry aggregator.
@intent Create or adopt private Org/personal repos with fail-fast auth (exit 2) and canonical URL deduplication
@concepts federated-bus, repo-init, abac, atomic-state-store
@invariants [INV-BRIGADE-CROSS-OS-ENV], [INV-BRIGADE-ATOMIC-STATE]
"""

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from tools.common.fs import atomic_write_text
from tools.tracker.backends import binary_exists, run_tracker_checked, verify_remote_auth_cmd
from tools.tracker.models import TrackerError

from .bus import LocalBusTransport
from .config import NodeConfig

EXIT_AUTH_REQUIRED: int = 2
PROJECTS_FILENAME: str = "projects.json"
_GITHUB_URL_RE = re.compile(r"^github\.com/([^/\s]+)/([^/\s]+)$")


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
        return {
            "canonical_repo_url": self.canonical_repo_url,
            "repo_full_name": self.repo_full_name,
            "created": self.created,
            "codeowners_written": self.codeowners_written,
            "projects_registry_path": self.projects_registry_path,
            "collaborator_invited": self.collaborator_invited,
        }


def normalize_repo_url(raw_url: str) -> str:
    """Normalize git/SSH/HTTPS GitHub repository URLs into canonical lowercase `github.com/<owner>/<repo>`."""
    cleaned = raw_url.strip()
    if not cleaned:
        raise ValueError("Repository URL must be non-empty")

    for prefix in ("ssh://git@", "https://", "http://", "git@"):
        if cleaned.lower().startswith(prefix):
            cleaned = cleaned[len(prefix) :]
            break

    if cleaned.lower().startswith("github.com:"):
        cleaned = "github.com/" + cleaned[len("github.com:") :]

    cleaned = cleaned.rstrip("/").lower()
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]

    match = _GITHUB_URL_RE.match(cleaned)
    if not match:
        raise ValueError(f"Unsupported GitHub repository URL: {raw_url!r}")
    return f"github.com/{match.group(1)}/{match.group(2)}"


def ensure_codeowners(repo_path: Path, owners: Sequence[str], *, force: bool = False) -> bool:
    """Atomically write `.github/CODEOWNERS` if absent or `force=True`; preserve existing otherwise."""
    co_path = Path(repo_path) / ".github" / "CODEOWNERS"
    if co_path.exists() and not force:
        return False

    handles = [f"@{o.strip().lstrip('@')}" for o in owners if o and o.strip()]
    content = ("* " + " ".join(handles) + "\n") if handles else "# CODEOWNERS\n"
    atomic_write_text(co_path, content)
    return True


def _create_or_adopt_repo(cli_bin: str, target_spec: str, repo_dir: Path) -> Tuple[bool, str]:
    """Create a private GitHub repo or adopt an existing one idempotently."""
    try:
        out = run_tracker_checked([cli_bin, "repo", "create", target_spec, "--private"], cwd=repo_dir)
        lines = [line.strip() for line in out.splitlines() if line.strip()]
        return True, (lines[-1] if lines else f"https://github.com/{target_spec}")
    except TrackerError as exc:
        if "already exists" not in str(exc).lower():
            raise
        out = run_tracker_checked(
            [cli_bin, "repo", "view", target_spec, "--json", "url", "-q", ".url"],
            cwd=repo_dir,
        )
        lines = [line.strip() for line in out.splitlines() if line.strip()]
        return False, (lines[-1] if lines else f"https://github.com/{target_spec}")


def _register_node_project(
    bus: LocalBusTransport,
    node_id: str,
    canonical_url: str,
    repo_name: str,
) -> Path:
    """Upsert `canonical_repo_url` into `nodes/<node_id>/projects.json`."""
    rel_path = Path("nodes") / node_id / PROJECTS_FILENAME
    full_path = bus.bus_root / rel_path
    projects: List[Dict[str, Any]] = []
    if full_path.is_file():
        existing = bus.read_json(rel_path)
        projects = list(existing.get("projects", [])) if isinstance(existing, dict) else []

    by_url = {normalize_repo_url(p["canonical_repo_url"]): p for p in projects if p.get("canonical_repo_url")}
    by_url[canonical_url] = {"canonical_repo_url": canonical_url, "name": repo_name}
    payload = {"node_id": node_id, "projects": sorted(by_url.values(), key=lambda x: x["canonical_repo_url"])}
    return bus.write_json_atomic(rel_path, payload)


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
    repo_dir = Path(repo_path)
    cli_bin = "gh-axi" if binary_exists("gh-axi", cwd=repo_dir) else "gh"
    verify_remote_auth_cmd(cli_bin, cwd=repo_dir)

    org = (github_org if github_org is not None else config.github_org).strip()
    target_spec = f"{org}/{repo_name}" if org else repo_name
    created, raw_url = _create_or_adopt_repo(cli_bin, target_spec, repo_dir)
    canonical_url = normalize_repo_url(raw_url)
    repo_full_name = canonical_url.removeprefix("github.com/")

    collaborator_invited = False
    if not org and config.maintainer_github.strip():
        run_tracker_checked(
            [cli_bin, "api", "-X", "PUT", f"repos/{repo_full_name}/collaborators/{config.maintainer_github.strip()}"],
            cwd=repo_dir,
        )
        collaborator_invited = True

    owners = [config.maintainer_github] if config.maintainer_github.strip() else []
    co_written = ensure_codeowners(repo_dir, owners, force=force_codeowners)

    bus = transport if transport is not None else LocalBusTransport(config.bus_root)
    bus.ensure_online()
    reg_path = _register_node_project(bus, config.node_id, canonical_url, repo_name)

    return RepoInitResult(
        canonical_repo_url=canonical_url,
        repo_full_name=repo_full_name,
        created=created,
        codeowners_written=co_written,
        projects_registry_path=str(reg_path),
        collaborator_invited=collaborator_invited,
    )


def aggregate_shared_projects(transport: LocalBusTransport) -> Dict[str, Dict[str, Any]]:
    """Aggregate per-node `nodes/<id>/projects.json` registries into canonical URL -> `active_nodes` map."""
    transport.ensure_online()
    nodes_root = transport.bus_root / "nodes"
    if not nodes_root.is_dir():
        return {}

    aggregated: Dict[str, Dict[str, Any]] = {}
    for node_dir in sorted(nodes_root.iterdir()):
        proj_file = node_dir / PROJECTS_FILENAME
        if not node_dir.is_dir() or not proj_file.is_file():
            continue
        data = transport.read_json(Path("nodes") / node_dir.name / PROJECTS_FILENAME)
        for entry in data.get("projects", []):
            raw_url = str(entry.get("canonical_repo_url", "")).strip()
            if not raw_url:
                continue
            canon = normalize_repo_url(raw_url)
            bucket = aggregated.setdefault(canon, {"canonical_repo_url": canon, "active_nodes": []})
            if node_dir.name not in bucket["active_nodes"]:
                bucket["active_nodes"].append(node_dir.name)
                bucket["active_nodes"].sort()
    return aggregated
