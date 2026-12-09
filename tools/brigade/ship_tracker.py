"""
Tracker-backed spec discovery and PR issue link formatting for Edge Ship Prep.

Keeps `tools/brigade/ship_prep.py` non-regressive on `Stage 2: Max CC` and
preserves `INV-ORCH-HOOK-LATENCY` via lazy `tools.tracker` imports.
"""

import logging
import re
from pathlib import Path
from typing import List, Optional, Tuple

from tools.brigade.ship.tracker_refs import read_brigade_issue_refs, read_git_log_issue_refs

_CACHE_ISSUE_RE = re.compile(r"(?:^|/)\.edge/cache/issues/(\d+)\.md$")
_LOGGER = logging.getLogger(__name__)


def _resolve_tracker_targets(
    repo_path: Path,
    issue_numbers: Optional[List[int]],
    parent_issue: Optional[int],
    offline: bool,
    base_ref: Optional[str],
) -> Tuple[List[int], Optional[int], bool, bool]:
    """Returns (issues, parent, offline, is_explicit)."""
    if (issue_numbers is not None and len(issue_numbers) > 0) or parent_issue is not None:
        eff_issues = [int(n) for n in (issue_numbers or [])]
        eff_parent = int(parent_issue) if parent_issue is not None else None
        return list(dict.fromkeys(eff_issues)), eff_parent, offline, True
    git_issues, git_parent = read_git_log_issue_refs(repo_path, base_ref)
    if git_issues or git_parent is not None:
        return git_issues, git_parent, offline, False
    eff_issues, eff_parent, b_offline = read_brigade_issue_refs(repo_path, base_ref=base_ref)
    return eff_issues, eff_parent, offline or b_offline, False


def discover_tracker_spec_candidates(
    repo_path: Path,
    issue_numbers: Optional[List[int]] = None,
    parent_issue: Optional[int] = None,
    offline: bool = False,
    base_ref: Optional[str] = None,
) -> List[str]:
    """Fetch and cache tracker issues as `.edge/cache/issues/<N>.md` candidates.

    Precedence:
    1. Explicit `issue_numbers` / `parent_issue` (fail-fast on auth/offline errors)
    2. `git log base_ref..HEAD` trailers (`Closes #N`, `Parent Spec: #P`)
    3. `.edge/brigade.json` (`active_ticket` + in-range `history`)
    """
    from tools.tracker.backends import resolve_backend
    from tools.tracker.cache import cache_issue_spec

    eff_issues, eff_parent, eff_offline, is_explicit = _resolve_tracker_targets(
        repo_path, issue_numbers, parent_issue, offline, base_ref
    )
    targets = eff_issues if eff_issues else ([eff_parent] if eff_parent is not None else [])
    if not targets:
        return []

    candidates: List[str] = []
    try:
        backend = resolve_backend(repo_path, offline=eff_offline)
        for num in dict.fromkeys(targets):
            issue = backend.get_issue(int(num), include_comments=False)
            cache_issue_spec(repo_path, issue)
            candidates.append(f".edge/cache/issues/{issue.number}.md")
    except Exception as exc:
        if is_explicit:
            raise
        _LOGGER.warning("Tracker spec discovery skipped (offline/auth): %s", exc)
    return candidates


def resolve_pr_issue_refs(
    repo_path: Path,
    issue_numbers: Optional[List[int]] = None,
    parent_issue: Optional[int] = None,
    spec_rel: Optional[str] = None,
    base_ref: Optional[str] = None,
) -> Tuple[List[int], Optional[int]]:
    """Resolve child issue numbers and optional parent issue for PR linking.

    When `spec_rel` is scoped (`--split-branches`) and points to a cached issue
    `.edge/cache/issues/<N>.md`, returns only `[N]` alongside `parent_issue`.
    """
    eff_issues, eff_parent, _, _ = _resolve_tracker_targets(
        repo_path, issue_numbers, parent_issue, False, base_ref
    )

    if spec_rel is not None:
        match = _CACHE_ISSUE_RE.search(spec_rel.replace("\\", "/"))
        if not match:
            return [], eff_parent
        scoped_num = int(match.group(1))
        if eff_issues and scoped_num not in eff_issues:
            return [], eff_parent
        return [scoped_num], eff_parent
    return list(dict.fromkeys(eff_issues)), eff_parent


def format_pr_issue_links(
    issue_numbers: List[int],
    parent_issue: Optional[int] = None,
) -> str:
    """Render `Closes #<N>` for child tickets and `Parent Spec: #<P>` without closing parent."""
    eff_parent = int(parent_issue) if parent_issue is not None else None
    lines = [
        f"Closes #{num}"
        for num in dict.fromkeys(int(x) for x in issue_numbers)
        if num != eff_parent
    ]
    if eff_parent is not None:
        lines.append(f"Parent Spec: #{eff_parent}")
    return "\n".join(lines)
