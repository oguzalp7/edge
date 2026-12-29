"""Diff-scoped TypeScript shape and micro-helper clone hard gate."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from tools.audit.shape_clones import ShapeCloneFinding, ShapeCloneScanner
from tools.common import run_command
from tools.gate_static import GateResult, get_added_line_numbers, is_eligible_prod_path

_STAGE_NAME = "Shape Clone Gate"
_TS_SUFFIXES: Tuple[str, ...] = (".ts", ".tsx")


def _norm_rel(path_str: str) -> str:
    norm = path_str.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _filter_ts_prod_files(repo: Path, changed_files: List[str]) -> List[str]:
    results: List[str] = []
    seen: Set[str] = set()
    for raw in changed_files:
        norm = _norm_rel(raw)
        if not norm or norm in seen or norm.endswith(".d.ts"):
            continue
        if not is_eligible_prod_path(norm, _TS_SUFFIXES, require_src_prefix=False):
            continue
        if (repo / norm).is_file():
            seen.add(norm)
            results.append(norm)
    return results


def _collect_added_lines(repo: Path, base_branch: str, ts_files: List[str]) -> Dict[str, Set[int]]:
    def _run_git(cmd: List[str]) -> Tuple[int, str, str]:
        return run_command(cmd, cwd=repo, timeout=30)

    added: Dict[str, Set[int]] = {}
    for rel in ts_files:
        content = (repo / rel).read_text(encoding="utf-8", errors="replace")
        added[rel] = get_added_line_numbers(_run_git, base_branch, rel, len(content.splitlines()))
    return added


def _format_finding_detail(finding: ShapeCloneFinding, scoped_set: Set[str]) -> str:
    if finding.left_file not in scoped_set and finding.right_file in scoped_set:
        p_file, p_line, p_sym = finding.right_file, finding.right_line, finding.right_symbol
        o_file, o_line, o_sym = finding.left_file, finding.left_line, finding.left_symbol
    else:
        p_file, p_line, p_sym = finding.left_file, finding.left_line, finding.left_symbol
        o_file, o_line, o_sym = finding.right_file, finding.right_line, finding.right_symbol
    return (
        f"[{finding.rule_id}] {finding.score * 100:.1f}% "
        f"{p_file}:{p_line} ({p_sym}) <-> {o_sym} ({o_file}:{o_line}) | "
        f"fix: {finding.suggested_fix} | "
        "escape: // edge-allow: sibling-shape <reason>"
    )


def check_shape_clones(
    repo_path: Path,
    base_branch: str,
    changed_files: List[str],
    added_lines_by_file: Optional[Dict[str, Set[int]]] = None,
) -> GateResult:
    """Fail closed on diff-introduced TS shape, Zod, UI-props, or micro-helper clones."""
    repo = Path(repo_path).resolve()
    ts_changed = _filter_ts_prod_files(repo, changed_files)
    if not ts_changed:
        return GateResult(
            1,
            _STAGE_NAME,
            True,
            "No TypeScript production files changed; shape clone gate bypassed.",
        )

    effective_added = (
        {_norm_rel(k): set(v) for k, v in added_lines_by_file.items()}
        if added_lines_by_file is not None
        else _collect_added_lines(repo, base_branch, ts_changed)
    )
    report = ShapeCloneScanner().scan(
        repo,
        scoped_files=ts_changed,
        added_lines_by_file=effective_added,
    )
    if report.findings:
        scoped_set = set(ts_changed)
        details = [_format_finding_detail(f, scoped_set) for f in report.findings[:10]]
        msg = (
            f"Found {len(report.findings)} diff-introduced TypeScript "
            f"shape/micro-helper clone(s) ({report.extractor_mode})."
        )
        return GateResult(1, _STAGE_NAME, False, msg, details)

    if report.advisory_findings:
        msg = (
            "No blocking shape clones detected "
            f"({len(report.advisory_findings)} advisory parent-child UI props overlap(s))."
        )
        return GateResult(1, _STAGE_NAME, True, msg)

    return GateResult(
        1,
        _STAGE_NAME,
        True,
        "No diff-introduced TypeScript shape or micro-helper clones detected.",
    )
