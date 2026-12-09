"""Ship-prep submodule: git diff --numstat classification using gate_static helpers."""

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

from tools.brigade.ship.models import call_run_command
from tools.gate_static import PRODUCTION_CODE_SUFFIXES, is_excluded_non_prod_path

_TEST_MARKERS: Tuple[str, ...] = (".test.", ".spec.", "/tests/", "/__tests__/")
_TEST_PREFIXES: Tuple[str, ...] = ("tests/", "__tests__/")


@dataclass
class NumstatEntry:
    path: str
    added: int
    deleted: int
    is_binary: bool


@dataclass
class NumstatSummary:
    prod_added: int = 0
    prod_deleted: int = 0
    tests_added: int = 0
    tests_deleted: int = 0
    docs_added: int = 0
    docs_deleted: int = 0
    binary_count: int = 0

    def format_split_line(self) -> str:
        split = (
            f"Prod: +{self.prod_added}/-{self.prod_deleted} | "
            f"Tests: +{self.tests_added}/-{self.tests_deleted} | "
            f"Docs/Other: +{self.docs_added}/-{self.docs_deleted}"
        )
        if self.binary_count > 0:
            return f"{split} · {self.binary_count} binary"
        return split


def _is_test_path(norm: str) -> bool:
    name = Path(norm).name.lower()
    return (
        any(m in norm for m in _TEST_MARKERS)
        or norm.startswith(_TEST_PREFIXES)
        or name.startswith("test_")
        or name.endswith("_test.py")
    )


def classify_numstat_path(rel_path: str) -> str:
    """Classify a repo-relative path into 'prod', 'tests', or 'docs'."""
    norm = rel_path.strip().replace("\\", "/").lstrip("./")
    if not is_excluded_non_prod_path(norm) and Path(norm).suffix.lower() in PRODUCTION_CODE_SUFFIXES:
        return "prod"
    if _is_test_path(norm):
        return "tests"
    return "docs"


def parse_git_numstat(raw_numstat: str) -> List[NumstatEntry]:
    """Parse `git diff --numstat` output, safely handling binary (`- -`) rows."""
    entries: List[NumstatEntry] = []
    for line in raw_numstat.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        added_s, deleted_s, path_s = parts[0].strip(), parts[1].strip(), parts[2].strip().replace("\\", "/")
        if added_s == "-" or deleted_s == "-":
            entries.append(NumstatEntry(path=path_s, added=0, deleted=0, is_binary=True))
        else:
            entries.append(NumstatEntry(path=path_s, added=int(added_s), deleted=int(deleted_s), is_binary=False))
    return entries


def collect_git_numstat(repo: Path, eff_base: str) -> List[NumstatEntry]:
    """Collect parsed `git diff --numstat` entries between eff_base and HEAD."""
    code, out, _ = call_run_command(["git", "diff", "--numstat", f"{eff_base}..HEAD"], cwd=repo)
    if code != 0 or not out:
        return []
    return parse_git_numstat(out)


def summarize_numstat(
    entries: List[NumstatEntry],
    allowed_paths: Optional[Iterable[str]] = None,
) -> NumstatSummary:
    """Aggregate numstat entries into Prod, Tests, Docs/Other, and binary counts."""
    allowed = {p.strip().replace("\\", "/").lstrip("./") for p in allowed_paths} if allowed_paths is not None else None
    summary = NumstatSummary()
    for entry in entries:
        norm = entry.path.strip().replace("\\", "/").lstrip("./")
        if allowed is not None and norm not in allowed:
            continue
        if entry.is_binary:
            summary.binary_count += 1
            continue
        bucket = classify_numstat_path(norm)
        if bucket == "prod":
            summary.prod_added += entry.added
            summary.prod_deleted += entry.deleted
        elif bucket == "tests":
            summary.tests_added += entry.added
            summary.tests_deleted += entry.deleted
        else:
            summary.docs_added += entry.added
            summary.docs_deleted += entry.deleted
    return summary
