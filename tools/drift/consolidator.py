"""
Domain deed consolidation and spec synthesis for edge-drift.
"""

import json
import os
import re
from pathlib import Path
from typing import Callable, List, Optional, Tuple, Union

from tools.common.paths import normalize_target_path
from tools.common.runner import run_command
from tools.drift.diff_checks import DRIFT_MODEL, get_head_sha
from tools.drift.models import DriftStateStore
from tools.drift.spec_discovery import archive_ephemeral_spec


def _read_source_specs(norm_repo: Path, source_specs: Optional[List[Path]]) -> Tuple[str, List[Path]]:
    sources_text = ""
    valid_paths: List[Path] = []
    for s in source_specs or []:
        s_path = Path(s) if Path(s).is_absolute() else (norm_repo / s)
        if not (s_path.exists() and s_path.is_file()):
            continue
        valid_paths.append(s_path)
        try:
            with open(s_path, "r", encoding="utf-8") as f:
                sources_text += f"\n--- SOURCE SPEC: {s_path.name} ---\n" + f.read() + "\n"
        except Exception:
            pass
    return sources_text, valid_paths


_LEADING_FRONTMATTER_RE = re.compile(
    r"\A---[ \t]*\r?\n(?:.*?\r?\n)?(?:---|\.\.\.)[ \t]*(?:\r?\n|\Z)",
    re.DOTALL,
)


def _unwrap_markdown_fence(content: str) -> str:
    if not (content.startswith("```") and content.endswith("```")):
        return content
    newline_idx = content.find("\n")
    if newline_idx == -1:
        return content
    return content[newline_idx + 1: -3].strip()


def _strip_leading_yaml_frontmatter(content: str) -> str:
    cleaned = content.lstrip()
    match = _LEADING_FRONTMATTER_RE.match(cleaned)
    if not match:
        return content
    return cleaned[match.end():].lstrip("\r\n")


def _build_consolidation_prompt(domain: str, tracked_paths: List[str], sources_text: str) -> str:
    return f"""You are the Edge Domain Architect. Consolidate and distill the domain specification for '{domain}'.
Synthesize the provided source specifications and live code under the reference paths into a canonical, pure-abstract Domain Deed ('Tapu') at `docs/{domain}/DOMAIN.md`.

Reference Code Globs for '{domain}' (inspect for synthesis only; path ownership is owned exclusively by `CONTEXT.md`):
{json.dumps(tracked_paths, indent=2)}

Source Specifications Content:
{sources_text if sources_text else "No prior source specs provided. Synthesize from live domain code."}

STRICT FORMAT RULES:
- Output pure Markdown starting directly with `# Domain: {domain}`.
- Omit all YAML frontmatter blocks and omit any file or directory path listings; all path ownership is deferred to root `CONTEXT.md`.

Required Markdown Structure:
# Domain: {domain}

- **Owner / DRI:** @<owner-or-team>
- **Concepts:** `<concept-1>`, `<concept-2>`

## Living Invariants
- **[INV-<TAG>]** State absolute rules, immutable business constraints, and non-negotiables.

## Adopted Patterns
- **[PAT-<TAG>]** State durable architectural patterns, domain boundaries, and intentional seams.
"""


def consolidate_domain(
    repo_path: Union[Path, str],
    domain: str,
    tracked_paths: List[str],
    source_specs: Optional[List[Path]] = None,
    archive_sources: bool = False,
    model: str = DRIFT_MODEL,
    timeout: int = 180,
    runner: Callable = run_command,
) -> Tuple[bool, Path, str]:
    """Distills source specifications and live code into a canonical Domain Deed."""
    norm_repo = normalize_target_path(repo_path)
    domain_dir = norm_repo / "docs" / domain
    target_path = domain_dir / "DOMAIN.md"

    head_sha = get_head_sha(norm_repo, runner=runner).strip()
    if not head_sha:
        return (
            False,
            target_path,
            "ERROR: Unable to resolve git HEAD SHA; refusing to update drift state (INV-DRIFT-NO-FAKE-CLEAN).",
        )

    sources_text, valid_source_paths = _read_source_specs(norm_repo, source_specs)
    prompt = _build_consolidation_prompt(domain, tracked_paths, sources_text)
    code, stdout, stderr = runner(
        ["agy", "--mode", "plan", "--model", model, "-p", prompt],
        cwd=norm_repo,
        timeout=timeout,
    )
    if code != 0:
        return False, target_path, f"Failed to run agy: {stderr or stdout}"

    content = _strip_leading_yaml_frontmatter(_unwrap_markdown_fence(stdout.strip()))
    domain_dir.mkdir(parents=True, exist_ok=True)
    tmp_target = target_path.with_name(f"{target_path.name}.tmp.{os.getpid()}")
    with open(tmp_target, "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(tmp_target, target_path)

    rel_doc_path = target_path.relative_to(norm_repo).as_posix()
    DriftStateStore.load_from_repo(norm_repo).update_record(
        domain=domain, sha=head_sha, doc_path=rel_doc_path, tracked_paths=tracked_paths
    )
    for s_path in (valid_source_paths if archive_sources else []):
        archive_ephemeral_spec(norm_repo, s_path)

    return True, target_path, f"Successfully consolidated domain '{domain}' into {rel_doc_path}"
