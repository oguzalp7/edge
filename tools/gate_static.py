"""Static regex/path helpers and GateResult model for Edge Verification Gate."""

import ast
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from tools.gate_cc import strip_js_comments_and_strings
from tools.rules import (
    BG_WHITE_NO_DARK_PATTERN,
    EMPTY_CATCH_PATTERN,
    ICON_X_BUTTON_NO_ARIA_PATTERN,
    LEGACY_PUPPETEER_PATTERN,
    MOCK_FALLBACK_PATTERN,
    NEXT_FORCE_DYNAMIC_EXPORT_PATTERN,
    NEXT_SERVER_DB_IMPORT_PATTERN,
    SQL_LEAK_PATTERN,
    TYPE_ESCAPE_PATTERN,
)

PRODUCTION_CODE_SUFFIXES: Tuple[str, ...] = (".ts", ".tsx", ".js", ".jsx", ".py")
OBSERVABILITY_JS_SUFFIXES: Tuple[str, ...] = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
ACTION_CODE_SUFFIXES: Tuple[str, ...] = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
_NON_DIRECTIVE_COMMENT_RE = re.compile(r"//(?!\s*@ts-(?:ignore|expect-error|nocheck)\b)[^\n]*")
_BG_WHITE_TOKEN_RE = re.compile(r"(?<![-\w])bg-white\b")
_DIFF_HUNK_HEADER_RE = re.compile(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
_APP_ROUTER_PAGE_LAYOUT_RE = re.compile(r"^(?:src/)?app/(?:.+/)?(?:page|layout)\.tsx$")
_USE_CLIENT_DIRECTIVE_RE = re.compile(r"""^(?:\s|//[^\n]*\n|/\*[\s\S]*?\*/)*["']use client["']""")
_GATE_TS_RULES: Tuple[str, ...] = (
    "RULE-TS-EXPLICIT-ANY", "RULE-TS-SUPPRESSION", "RULE-TS-DOUBLE-CAST",
    "RULE-TS-NON-NULL", "RULE-TS-CONSOLE-LOG",
)


class GateResult:
    """Outcome record for a single verification gate stage."""

    def __init__(
        self, stage_num: int, name: str, passed: bool, message: str,
        details: Optional[List[str]] = None, metrics: Optional[Dict[str, Any]] = None,
    ):
        self.stage_num = stage_num
        self.name = name
        self.passed = passed
        self.message = message
        self.details = details or []
        self.metrics: Dict[str, Any] = dict(metrics) if metrics is not None else {}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "stage_num": self.stage_num, "name": self.name, "passed": self.passed,
            "message": self.message, "details": list(self.details), "metrics": dict(self.metrics),
        }

    def __str__(self) -> str:
        icon = "✅ PASS" if self.passed else "❌ FAIL"
        lines = [f"[{icon}] Stage {self.stage_num}: {self.name}", f"  {self.message}"]
        lines.extend(f"    - {d}" for d in self.details)
        return "\n".join(lines)


def is_excluded_non_prod_path(rel_path: str) -> bool:
    """Return True if path is a test, doc, config, or .edge artifact."""
    norm = rel_path.strip().replace("\\", "/").lstrip("./")
    if not norm:
        return True
    name = Path(norm).name.lower()
    markers = (".test.", ".spec.", "/tests/", "/__tests__/", "/.edge/")
    prefixes = ("tests/", "__tests__/", ".edge/")
    return (
        any(m in norm for m in markers) or norm.startswith(prefixes)
        or name.startswith("test_") or name.endswith(("_test.py", ".md", ".json"))
    )


def is_action_controller_path(rel_path: str) -> bool:
    """Return True when rel_path points to a JS/TS action controller file."""
    norm = rel_path.strip().replace("\\", "/").lstrip("./")
    if is_excluded_non_prod_path(norm) or Path(norm).suffix.lower() not in ACTION_CODE_SUFFIXES:
        return False
    return "actions" in norm.split("/")[:-1]


def count_sql_leaks(source_text: str) -> int:
    """Count direct DB operations in sanitized JS/TS source."""
    return len(SQL_LEAK_PATTERN.findall(strip_js_comments_and_strings(source_text)))


def is_eligible_prod_path(rel_path: str, suffixes: Tuple[str, ...], require_src_prefix: bool) -> bool:
    """Return True when rel_path is a non-excluded production source file."""
    if is_excluded_non_prod_path(rel_path):
        return False
    if require_src_prefix and not rel_path.startswith("src/"):
        return False
    return Path(rel_path).suffix.lower() in suffixes


def find_mock_fallback_violations(rel_path: str, content: str) -> List[str]:
    """Detect DEFAULT_* and MOCK_* synthetic fallbacks in production source."""
    hits: List[str] = []
    for idx, line in enumerate(strip_js_comments_and_strings(content).splitlines(), start=1):
        m = MOCK_FALLBACK_PATTERN.search(line)
        if m:
            hits.append(f"{rel_path}:{idx} - Production mock/default fallback '{m.group(0)}' detected.")
    return hits


def find_type_escape_violations(rel_path: str, content: str) -> List[str]:
    """Detect explicit TS type escapes outside directive comments."""
    hits: List[str] = []
    for idx, line in enumerate(_NON_DIRECTIVE_COMMENT_RE.sub("", content).splitlines(), start=1):
        m = TYPE_ESCAPE_PATTERN.search(line)
        if m:
            hits.append(f"{rel_path}:{idx} - Type escape '{m.group(0)}' detected.")
    return hits


def find_dual_theme_and_a11y_violations(rel_path: str, content: str) -> List[str]:
    """Detect unpaired bg-white and icon-only <X> buttons missing aria-label."""
    hits: List[str] = []
    for m in BG_WHITE_NO_DARK_PATTERN.finditer(content):
        raw_cls = m.group(0)
        if _BG_WHITE_TOKEN_RE.search(raw_cls) and "dark:bg-" not in raw_cls:
            hits.append(f"{rel_path}: className contains 'bg-white' without paired 'dark:bg-*' token.")
    for m in ICON_X_BUTTON_NO_ARIA_PATTERN.finditer(content):
        if "aria-label" not in m.group("attrs"):
            hits.append(f"{rel_path}: icon-only <X> <button> missing 'aria-label'.")
    return hits


def find_missing_force_dynamic_violations(file_path: str, content: str) -> List[str]:
    """Flag Next.js App Router server page/layout files reading DB without force-dynamic."""
    norm = file_path.strip().replace("\\", "/").lstrip("./")
    if not _APP_ROUTER_PAGE_LAYOUT_RE.match(norm):
        return []
    if _USE_CLIENT_DIRECTIVE_RE.match(content):
        return []
    if NEXT_FORCE_DYNAMIC_EXPORT_PATTERN.search(content):
        return []
    if NEXT_SERVER_DB_IMPORT_PATTERN.search(content):
        return [
            f"{norm}: Next.js App Router server component accesses DB/repository without "
            '`export const dynamic = "force-dynamic";` (prevents static prerender crashes).'
        ]
    return []


def get_added_line_numbers(run_cmd: Any, eff_base: str, rel_path: str, total_lines: int) -> Set[int]:
    """Return 1-based line numbers added or modified relative to eff_base."""
    show_code, _, _ = run_cmd(["git", "show", f"{eff_base}:{rel_path}"])
    if show_code != 0:
        return set(range(1, total_lines + 1))
    diff_code, diff_out, _ = run_cmd(["git", "diff", "-U0", eff_base, "--", rel_path])
    if diff_code != 0:
        return set()
    added: Set[int] = set()
    for match in _DIFF_HUNK_HEADER_RE.finditer(diff_out):
        start = int(match.group(1))
        count = int(match.group(2)) if match.group(2) is not None else 1
        if count > 0:
            added.update(range(start, start + count))
    return added


def collect_ts_diff_violations(
    ts_auditor: Any, rel_path: str, content: str, added_lines: Set[int], seen_keys: Set[Tuple[str, int]]
) -> List[str]:
    """Collect newly added RULE-TS-* violations from TsDisciplineAuditor."""
    if not added_lines:
        return []
    hits: List[str] = []
    ts_report = ts_auditor.analyze_source(content, rel_path=rel_path)
    for finding in ts_report.findings:
        if finding.rule_id not in _GATE_TS_RULES:
            continue
        if finding.rule_id == "RULE-TS-CONSOLE-LOG" and not rel_path.startswith("src/"):
            continue
        key = (rel_path, finding.line_number)
        if finding.line_number not in added_lines or key in seen_keys:
            continue
        seen_keys.add(key)
        hits.append(f"{rel_path}:{finding.line_number} - {finding.rule_id}: {finding.message}")
    return hits


def _span_intersects_changed(start_line: int, end_line: int, changed_lines: Optional[Set[int]]) -> bool:
    if changed_lines is None:
        return True
    return any(ln in changed_lines for ln in range(start_line, end_line + 1))


def _find_ts_empty_catch_violations(
    rel_path: str, content: str, changed_lines: Optional[Set[int]]
) -> List[str]:
    hits: List[str] = []
    source_lines = content.splitlines()
    for match in EMPTY_CATCH_PATTERN.finditer(content):
        start_line = content.count("\n", 0, match.start()) + 1
        end_line = content.count("\n", 0, match.end()) + 1
        if not _span_intersects_changed(start_line, end_line, changed_lines):
            continue
        header_line = source_lines[start_line - 1] if 0 < start_line <= len(source_lines) else ""
        if "edge-ignore-empty-catch:" in match.group("body") or "edge-ignore-empty-catch:" in header_line:
            continue
        hits.append(
            f"{rel_path}:{start_line} - Empty or comment-only catch block detected "
            "(log, rethrow, or add // edge-ignore-empty-catch: <reason>)."
        )
    return hits


def _is_broad_exception_expr(exc_node: Optional[ast.expr]) -> bool:
    if exc_node is None:
        return True
    if isinstance(exc_node, ast.Name):
        return exc_node.id in ("Exception", "BaseException")
    if isinstance(exc_node, ast.Tuple):
        return any(_is_broad_exception_expr(elt) for elt in exc_node.elts)
    return False


def _is_silent_except_body(body: List[ast.stmt]) -> bool:
    if not body:
        return True
    for stmt in body:
        if isinstance(stmt, ast.Pass):
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and stmt.value.value is Ellipsis:
            continue
        return False
    return True


def _has_silent_except_ignore(source_lines: List[str], start_line: int, end_line: int) -> bool:
    for ln in range(start_line, min(end_line, len(source_lines)) + 1):
        if "edge-ignore-silent-except:" in source_lines[ln - 1]:
            return True
    return False


def _find_py_silent_except_violations(
    rel_path: str, content: str, changed_lines: Optional[Set[int]]
) -> List[str]:
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return []
    source_lines = content.splitlines()
    hits: List[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler):
            continue
        if not _is_broad_exception_expr(node.type) or not _is_silent_except_body(node.body):
            continue
        end_line = max((getattr(s, "end_lineno", s.lineno) for s in node.body), default=node.lineno)
        if not _span_intersects_changed(node.lineno, end_line, changed_lines):
            continue
        if _has_silent_except_ignore(source_lines, node.lineno, end_line):
            continue
        hits.append(
            f"{rel_path}:{node.lineno} - Silent broad except handler detected "
            "(log, re-raise, return sentinel, or add # edge-ignore-silent-except: <reason>)."
        )
    return hits


def _find_legacy_puppeteer_violations(
    rel_path: str, content: str, changed_lines: Optional[Set[int]]
) -> List[str]:
    hits: List[str] = []
    for idx, line in enumerate(content.splitlines(), start=1):
        if changed_lines is not None and idx not in changed_lines:
            continue
        if LEGACY_PUPPETEER_PATTERN.search(line):
            hits.append(
                f"{rel_path}:{idx} - Legacy puppeteer import detected; migrate to `@playwright/test` with `CHROME_BIN`."
            )
    return hits


def find_observability_hygiene_violations(
    rel_path: str, content: str, changed_lines: Optional[Set[int]] = None
) -> List[str]:
    """Flag empty TS/JS catch blocks, silent Python broad except handlers, and legacy puppeteer imports on changed lines."""
    norm = rel_path.strip().replace("\\", "/").lstrip("./")
    if is_excluded_non_prod_path(norm):
        return []
    suffix = Path(norm).suffix.lower()
    if suffix in OBSERVABILITY_JS_SUFFIXES:
        hits = _find_legacy_puppeteer_violations(norm, content, changed_lines)
        if suffix in (".ts", ".tsx", ".js", ".jsx"):
            hits.extend(_find_ts_empty_catch_violations(norm, content, changed_lines))
        return hits
    if suffix == ".py":
        return _find_py_silent_except_violations(norm, content, changed_lines)
    return []


def _collect_missing_param_annotations(args_node: ast.arguments) -> List[str]:
    all_args: List[ast.arg] = list(args_node.posonlyargs) + list(args_node.args) + list(args_node.kwonlyargs)
    if args_node.vararg is not None:
        all_args.append(args_node.vararg)
    if args_node.kwarg is not None:
        all_args.append(args_node.kwarg)
    return [arg.arg for arg in all_args if arg.arg not in ("self", "cls") and arg.annotation is None]


def _check_func_annotations(
    norm: str, node: Any, changed_lines: Optional[Set[int]]
) -> Optional[str]:
    if node.name.startswith("_"):
        return None
    sig_end = max(node.lineno, (node.body[0].lineno - 1) if node.body else getattr(node, "end_lineno", node.lineno))
    if not _span_intersects_changed(node.lineno, sig_end, changed_lines):
        return None
    missing_params = _collect_missing_param_annotations(node.args)
    parts = ([f"params: {', '.join(missing_params)}"] if missing_params else []) + (["return type"] if node.returns is None else [])
    if not parts:
        return None
    return f"{norm}:{node.lineno} - Public function '{node.name}' missing annotations ({'; '.join(parts)})."


def find_python_annotation_violations(
    rel_path: str, content: str, changed_lines: Optional[Set[int]] = None
) -> List[str]:
    """Flag public Python functions/methods in tools/ or src/ missing param or return annotations."""
    norm = rel_path.strip().replace("\\", "/").lstrip("./")
    if is_excluded_non_prod_path(norm) or Path(norm).suffix.lower() != ".py" or not norm.startswith(("tools/", "src/")):
        return []
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return []
    hits: List[str] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            msg = _check_func_annotations(norm, node, changed_lines)
            if msg:
                hits.append(msg)
    return hits
