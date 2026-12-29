#!/usr/bin/env python3
"""
Deterministic TypeScript AST Shape, Zod-vs-Interface, UI Props, and Micro-Helper
Clone Engine (`tools/audit/shape_clones.py`).

Uses `tools/audit/ts_shape_extractor.mjs` via `node` when available and the
target repository provides `node_modules/typescript`; falls back cleanly to a
deterministic pure-Python extractor otherwise.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple, Union

from tools.audit.dryer_units import jaccard_similarity
from tools.audit.ts_discipline import DEFAULT_EXCLUDE_DIRS, _is_test_path, _resolve_project_root
from tools.common.toon import encode

RULE_ZOD_INTERFACE_DUP = "RULE-TS-ZOD-INTERFACE-DUP"
RULE_ZOD_CLONE = "RULE-TS-ZOD-CLONE"
RULE_SIBLING_TYPE = "RULE-TS-SIBLING-TYPE"
RULE_UI_PROPS_CLONE = "RULE-TS-UI-PROPS-CLONE"
RULE_MICRO_CLONE = "RULE-TS-MICRO-CLONE"

_GENERIC_KEYS: Set[str] = {
    "id", "name", "code", "title", "label", "value", "status", "type",
    "description", "isActive", "createdAt", "updatedAt", "className",
    "children", "open", "isOpen", "onClose", "onSuccess", "onChange",
    "disabled", "loading", "isLoading", "error", "data", "message", "success",
}

_BUILTIN_GLOBALS: Set[str] = {
    "Object", "Array", "Math", "Number", "String", "Boolean", "Date",
    "Set", "Map", "JSON", "Promise", "RegExp", "Error", "parseInt", "parseFloat",
}

_TS_KEYWORDS: Set[str] = {
    "const", "let", "var", "function", "async", "await", "return", "if", "else",
    "for", "while", "switch", "case", "break", "continue", "try", "catch",
    "finally", "throw", "new", "typeof", "instanceof", "in", "of", "true",
    "false", "null", "undefined", "export", "import", "from", "default",
}

_ALLOW_RE = re.compile(r"//\s*edge-allow:\s*sibling-shape\b(.*)$")
_INTERFACE_RE = re.compile(
    r"(?:^|\n)[ \t]*(?:export\s+)?interface\s+([A-Za-z_$][\w$]*)(?:\s*<[^>]*>)?(?:\s+extends\s+[^{]+)?\s*\{",
)
_TYPE_ALIAS_RE = re.compile(
    r"(?:^|\n)[ \t]*(?:export\s+)?type\s+([A-Za-z_$][\w$]*)(?:\s*<[^>]*>)?\s*=\s*\{",
)
_ZOD_OBJECT_RE = re.compile(
    r"(?:^|\n)[ \t]*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(?:[\w$.]+\.)?z\.object\s*\(\s*\{",
)
_FUNC_DECL_RE = re.compile(
    r"(?:^|\n)[ \t]*(export\s+)?(async\s+)?function\s+([A-Za-z_$][\w$]*)\s*(?:<[^>]*>)?\s*\(([^)]*)\)(?:\s*:\s*[^{]+)?\s*\{",
)
_ARROW_DECL_RE = re.compile(
    r"(?:^|\n)[ \t]*(export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(async\s+)?\(([^)]*)\)(?:\s*:\s*[^=]+)?=>\s*\{",
)
_IMPORT_RE = re.compile(r"""(?:import|export)\s+(?:type\s+)?(?:[\s\S]*?\s+from\s+)?["'](\.[^"']+)["']""")
_PROP_LINE_RE = re.compile(r"""^\s*(?:readonly\s+)?["']?([A-Za-z_$][\w$]*)["']?\s*\??\s*:\s*(.+?)\s*[,;]?\s*$""")
_ZOD_PROP_RE = re.compile(r"""^\s*["']?([A-Za-z_$][\w$]*)["']?\s*:\s*(.+?)\s*,?\s*$""")
_TOKEN_RE = re.compile(r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|\b\d+(?:\.\d+)?\b|\.[A-Za-z_$][\w$]*|[A-Za-z_$][\w$]*|===|!==|==|!=|<=|>=|=>|&&|\|\||[{}()\[\].,;:?!+\-*/=<>])""")
_EXTRACTOR_SCRIPT = Path(__file__).resolve().parent / "ts_shape_extractor.mjs"


@dataclass(frozen=True)
class ShapeItem:
    """Extracted type, UI props, Zod schema, or micro-helper unit."""

    kind: str
    name: str
    file: str
    line: int
    end_line: int
    fields: Dict[str, str] = field(default_factory=dict)
    shingles: frozenset[str] = field(default_factory=frozenset)
    token_count: int = 0
    allow_reason: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "name": self.name,
            "file": self.file,
            "line": self.line,
            "end_line": self.end_line,
            "field_count": len(self.fields),
            "token_count": self.token_count,
        }


@dataclass(frozen=True)
class ShapeCloneFinding:
    """Detected duplicate or near-duplicate shape/helper pair."""

    rule_id: str
    score: float
    left_symbol: str
    left_file: str
    left_line: int
    left_end_line: int
    right_symbol: str
    right_file: str
    right_line: int
    right_end_line: int
    shared_keys: Tuple[str, ...] = ()
    suggested_fix: str = ""
    advisory: bool = False
    same_file: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "score": round(self.score, 4),
            "left_symbol": self.left_symbol,
            "left_file": self.left_file,
            "left_line": self.left_line,
            "left_end_line": self.left_end_line,
            "right_symbol": self.right_symbol,
            "right_file": self.right_file,
            "right_line": self.right_line,
            "right_end_line": self.right_end_line,
            "shared_keys": list(self.shared_keys),
            "suggested_fix": self.suggested_fix,
            "advisory": self.advisory,
            "same_file": self.same_file,
        }


@dataclass
class ShapeCloneReport:
    """Structured report produced by `ShapeCloneScanner.scan()`."""

    target_path: str
    extractor_mode: str
    files_scanned: int
    inventory_counts: Dict[str, int]
    findings: List[ShapeCloneFinding] = field(default_factory=list)
    advisory_findings: List[ShapeCloneFinding] = field(default_factory=list)
    clusters: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "target_path": self.target_path,
            "extractor_mode": self.extractor_mode,
            "files_scanned": self.files_scanned,
            "inventory_counts": dict(self.inventory_counts),
            "findings": [f.to_dict() for f in self.findings],
            "advisory_findings": [f.to_dict() for f in self.advisory_findings],
            "clusters": list(self.clusters),
        }


def extract_allow_reason(line: str) -> Optional[str]:
    """Return non-empty reason for `// edge-allow: sibling-shape <reason>`, else None."""
    match = _ALLOW_RE.search(line)
    if not match:
        return None
    reason = match.group(1).strip()
    return reason if reason else None


def _norm_rel(path_str: str) -> str:
    norm = path_str.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _safe_rel(root_dir: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root_dir.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _skip_string_literal(source: str, idx: int, quote: str) -> int:
    idx += 1
    length = len(source)
    while idx < length:
        if source[idx] == "\\":
            idx += 2
            continue
        if source[idx] == quote:
            return idx + 1
        idx += 1
    return length


def _skip_comment(source: str, idx: int) -> Optional[int]:
    if source.startswith("//", idx):
        nl = source.find("\n", idx + 2)
        return len(source) if nl == -1 else nl + 1
    if source.startswith("/*", idx):
        end = source.find("*/", idx + 2)
        return len(source) if end == -1 else end + 2
    return None


def _find_matching_brace(source: str, open_idx: int) -> int:
    depth = 0
    idx = open_idx
    length = len(source)
    while idx < length:
        comment_end = _skip_comment(source, idx)
        if comment_end is not None:
            idx = comment_end
            continue
        ch = source[idx]
        if ch in ("'", '"', "`"):
            idx = _skip_string_literal(source, idx, ch)
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return idx
        idx += 1
    return -1


def _offset_to_line(source: str, offset: int) -> int:
    return source.count("\n", 0, offset) + 1


def _parse_fields(body: str, pattern: re.Pattern[str]) -> Dict[str, str]:
    fields: Dict[str, str] = {}
    for raw_line in body.splitlines():
        cleaned = raw_line.split("//", 1)[0].strip()
        if not cleaned or cleaned.startswith("/*") or cleaned.startswith("*"):
            continue
        match = pattern.match(cleaned)
        if match:
            fields[match.group(1)] = match.group(2).strip()[:60]
    return fields


def _extract_param_names(params_raw: str) -> Set[str]:
    names: Set[str] = set()
    for part in params_raw.split(","):
        head = part.split(":", 1)[0].strip()
        for ident in re.findall(r"[A-Za-z_$][\w$]*", head):
            if ident not in _TS_KEYWORDS:
                names.add(ident)
    return names


def _is_thin_action_shell(rel_path: str, fn_name: str, is_export: bool, is_async: bool) -> bool:
    norm = _norm_rel(rel_path)
    return (
        is_export
        and is_async
        and fn_name.endswith("Action")
        and (norm.startswith("src/actions/") or "/src/actions/" in norm)
    )


def _strip_comments(source: str) -> str:
    without_block = re.sub(r"/\*[\s\S]*?\*/", " ", source)
    return re.sub(r"//[^\n]*", "", without_block)


def _normalize_ident_token(tok: str, nxt: str, param_names: Set[str]) -> str:
    if tok in _BUILTIN_GLOBALS or tok in _TS_KEYWORDS:
        return tok
    return f"call:{tok}" if (nxt == "(" and tok not in param_names) else "$ID"


def _normalize_fallback_token(tok: str, nxt: str, param_names: Set[str]) -> str:
    head = tok[0]
    if head in ("'", '"', "`"):
        return "$STR"
    if head.isdigit():
        return "$NUM"
    if head == "." and len(tok) > 1:
        return tok
    if head.isalpha() or head in ("_", "$"):
        return _normalize_ident_token(tok, nxt, param_names)
    return tok


def _extract_fallback_shingles(body: str, param_names: Set[str]) -> Tuple[int, frozenset[str]]:
    raw_tokens = _TOKEN_RE.findall(_strip_comments(body))
    norm_tokens = [
        _normalize_fallback_token(tok, raw_tokens[idx + 1] if idx + 1 < len(raw_tokens) else "", param_names)
        for idx, tok in enumerate(raw_tokens)
    ]
    shingles = frozenset(
        f"{norm_tokens[i]}|{norm_tokens[i + 1]}|{norm_tokens[i + 2]}"
        for i in range(max(0, len(norm_tokens) - 2))
    )
    return len(norm_tokens), shingles


def _resolve_import_path(specifier: str, file_path: Path, root_dir: Path) -> str:
    base = (file_path.parent / specifier).resolve()
    candidates = [base, *(Path(f"{base}{ext}") for ext in (".ts", ".tsx", ".mts", ".cts"))]
    candidates.extend([base / "index.ts", base / "index.tsx"])
    for cand in candidates:
        if cand.is_file():
            return _safe_rel(root_dir, cand)
    return _safe_rel(root_dir, base)


def _find_allow_reason_for_line(lines: Sequence[str], start_line: int) -> Optional[str]:
    if 1 <= start_line <= len(lines):
        inline = extract_allow_reason(lines[start_line - 1])
        if inline:
            return inline
    idx = start_line - 2
    checked = 0
    while idx >= 0 and checked < 2:
        raw = lines[idx].strip()
        if not raw:
            idx -= 1
            continue
        reason = extract_allow_reason(raw)
        if reason:
            return reason
        if raw.startswith("//"):
            idx -= 1
            checked += 1
            continue
        break
    return None


def _extract_shapes_from_source_fallback(
    source: str,
    rel_path: str,
    file_path: Path,
    root_dir: Path,
) -> Tuple[List[str], List[ShapeItem]]:
    items: List[ShapeItem] = []
    imports = sorted(
        {_resolve_import_path(spec, file_path, root_dir) for spec in _IMPORT_RE.findall(source)}
    )
    _collect_type_items_fallback(source, rel_path, _INTERFACE_RE, _PROP_LINE_RE, items)
    _collect_type_items_fallback(source, rel_path, _TYPE_ALIAS_RE, _PROP_LINE_RE, items)
    _collect_zod_items_fallback(source, rel_path, items)
    _collect_micro_helpers_fallback(source, rel_path, items)
    return imports, items


def _collect_type_items_fallback(
    source: str,
    rel_path: str,
    header_re: re.Pattern[str],
    prop_re: re.Pattern[str],
    items: List[ShapeItem],
) -> None:
    for match in header_re.finditer(source):
        name = match.group(1)
        open_idx = match.end() - 1
        close_idx = _find_matching_brace(source, open_idx)
        if close_idx == -1:
            continue
        fields = _parse_fields(source[open_idx + 1:close_idx], prop_re)
        if len(fields) < 3:
            continue
        start_line = _offset_to_line(source, match.start(1))
        end_line = _offset_to_line(source, close_idx)
        kind = "UI_PROPS" if name.endswith("Props") else "DOMAIN_TYPE"
        items.append(ShapeItem(kind=kind, name=name, file=rel_path, line=start_line, end_line=end_line, fields=fields))


def _collect_zod_items_fallback(source: str, rel_path: str, items: List[ShapeItem]) -> None:
    for match in _ZOD_OBJECT_RE.finditer(source):
        name = match.group(1)
        open_idx = match.end() - 1
        close_idx = _find_matching_brace(source, open_idx)
        if close_idx == -1:
            continue
        fields = _parse_fields(source[open_idx + 1:close_idx], _ZOD_PROP_RE)
        if len(fields) < 3:
            continue
        start_line = _offset_to_line(source, match.start(1))
        end_line = _offset_to_line(source, close_idx)
        items.append(ShapeItem(kind="ZOD_SCHEMA", name=name, file=rel_path, line=start_line, end_line=end_line, fields=fields))


def _build_micro_helper_item(
    source: str,
    rel_path: str,
    fn_name: str,
    name_pos: int,
    open_idx: int,
    params_raw: str,
    is_export: bool,
    is_async: bool,
) -> Optional[ShapeItem]:
    if (rel_path.endswith(".tsx") and fn_name[:1].isupper()) or _is_thin_action_shell(rel_path, fn_name, is_export, is_async):
        return None
    close_idx = _find_matching_brace(source, open_idx)
    if close_idx == -1:
        return None
    start_line = _offset_to_line(source, name_pos)
    end_line = _offset_to_line(source, close_idx)
    if not (3 <= end_line - start_line + 1 <= 28):
        return None
    token_count, shingles = _extract_fallback_shingles(
        source[open_idx + 1:close_idx],
        _extract_param_names(params_raw),
    )
    if len(shingles) < 6 or token_count < 12:
        return None
    return ShapeItem(
        kind="MICRO_HELPER", name=fn_name, file=rel_path,
        line=start_line, end_line=end_line, shingles=shingles, token_count=token_count,
    )


def _collect_micro_helpers_fallback(source: str, rel_path: str, items: List[ShapeItem]) -> None:
    candidates: List[Tuple[str, int, int, str, bool, bool]] = [
        (m.group(3), m.start(3), m.end() - 1, m.group(4), bool(m.group(1)), bool(m.group(2)))
        for m in _FUNC_DECL_RE.finditer(source)
    ]
    candidates.extend(
        (m.group(2), m.start(2), m.end() - 1, m.group(4), bool(m.group(1)), bool(m.group(3)))
        for m in _ARROW_DECL_RE.finditer(source)
    )
    for spec in candidates:
        item = _build_micro_helper_item(source, rel_path, *spec)
        if item is not None:
            items.append(item)


def _attach_allow_reasons(items: List[ShapeItem], lines_by_file: Dict[str, List[str]]) -> List[ShapeItem]:
    enriched: List[ShapeItem] = []
    for item in items:
        lines = lines_by_file.get(item.file, [])
        reason = _find_allow_reason_for_line(lines, item.line)
        enriched.append(
            ShapeItem(
                kind=item.kind,
                name=item.name,
                file=item.file,
                line=item.line,
                end_line=item.end_line,
                fields=item.fields,
                shingles=item.shingles,
                token_count=item.token_count,
                allow_reason=reason,
            )
        )
    return enriched


def _shape_overlap(left: ShapeItem, right: ShapeItem, min_jaccard: float) -> Optional[Tuple[float, Tuple[str, ...]]]:
    min_sz = min(len(left.fields), len(right.fields))
    max_sz = max(len(left.fields), len(right.fields))
    if max_sz == 0 or (min_sz / max_sz) < min_jaccard:
        return None
    left_keys = set(left.fields.keys())
    right_keys = set(right.fields.keys())
    shared = sorted(left_keys & right_keys)
    if len(shared) < 3:
        return None
    non_generic = sum(1 for k in shared if k not in _GENERIC_KEYS)
    if non_generic < 2:
        return None
    union_sz = len(left_keys | right_keys)
    score = len(shared) / union_sz if union_sz else 0.0
    if score < min_jaccard:
        return None
    return round(score, 4), tuple(shared)


def _suggested_fix_for_rule(rule_id: str, left: ShapeItem, right: ShapeItem) -> str:
    if rule_id == RULE_ZOD_INTERFACE_DUP:
        return f"Derive type via `z.infer<typeof {left.name if left.kind == 'ZOD_SCHEMA' else right.name}>` instead of duplicating the interface."
    if rule_id == RULE_ZOD_CLONE:
        return f"Compose `{left.name}` and `{right.name}` via `.extend()`, `.partial()`, or `.omit()`."
    if rule_id == RULE_SIBLING_TYPE:
        return f"Extract a shared Base & Delta type using `Pick`/`Omit` between `{left.name}` and `{right.name}`."
    if rule_id == RULE_UI_PROPS_CLONE:
        return f"Share a common Props base type or compose `{left.name}` and `{right.name}`."
    return f"Extract shared helper logic from `{left.name}` and `{right.name}` into one reusable utility."


def _is_direct_import_edge(file_a: str, file_b: str, imports_by_file: Dict[str, Set[str]]) -> bool:
    return file_b in imports_by_file.get(file_a, set()) or file_a in imports_by_file.get(file_b, set())


def _item_touched(item: ShapeItem, added_lines_by_file: Dict[str, Set[int]]) -> bool:
    added = added_lines_by_file.get(item.file)
    if not added:
        return False
    return any(item.line <= ln <= item.end_line for ln in added)


def _passes_diff_scope(
    left: ShapeItem,
    right: ShapeItem,
    scoped_set: Optional[Set[str]],
    added_lines_by_file: Optional[Dict[str, Set[int]]],
) -> bool:
    if scoped_set is None and added_lines_by_file is None:
        return True
    left_ok = scoped_set is None or left.file in scoped_set
    right_ok = scoped_set is None or right.file in scoped_set
    if added_lines_by_file is not None:
        left_ok = left_ok and _item_touched(left, added_lines_by_file)
        right_ok = right_ok and _item_touched(right, added_lines_by_file)
    return left_ok or right_ok


def _bfs_shape_component(start: str, adj: Dict[str, Set[str]], visited: Set[str]) -> List[str]:
    comp: List[str] = []
    queue = [start]
    visited.add(start)
    while queue:
        curr = queue.pop(0)
        comp.append(curr)
        for nb in adj.get(curr, set()):
            if nb not in visited:
                visited.add(nb)
                queue.append(nb)
    return sorted(comp)


def _build_clusters(findings: Sequence[ShapeCloneFinding]) -> List[Dict[str, Any]]:
    if not findings:
        return []
    adj: Dict[str, Set[str]] = {}
    scores: Dict[Tuple[str, str], float] = {}
    for f in findings:
        l_id = f"{f.left_file}::{f.left_symbol}:{f.left_line}"
        r_id = f"{f.right_file}::{f.right_symbol}:{f.right_line}"
        adj.setdefault(l_id, set()).add(r_id)
        adj.setdefault(r_id, set()).add(l_id)
        pair_key = (min(l_id, r_id), max(l_id, r_id))
        scores[pair_key] = max(scores.get(pair_key, 0.0), f.score)

    visited: Set[str] = set()
    clusters: List[Dict[str, Any]] = []
    for start in sorted(adj.keys()):
        if start in visited:
            continue
        comp = _bfs_shape_component(start, adj, visited)
        pair_keys = ((min(a, b), max(a, b)) for a, b in itertools.combinations(comp, 2))
        max_score = max((scores[k] for k in pair_keys if k in scores), default=0.0)
        cid = f"SHAPE-{hashlib.sha256('|'.join(comp).encode('utf-8')).hexdigest()[:8]}"
        clusters.append({"cluster_id": cid, "size": len(comp), "max_score": round(max_score, 4), "members": comp})
    clusters.sort(key=lambda c: (-c["size"], -c["max_score"], c["cluster_id"]))
    return clusters


class ShapeCloneScanner:
    """Deterministic scanner for TS shape, Zod-vs-interface, UI props, and micro-helper clones."""

    def __init__(
        self,
        prefer_ts_ast: bool = True,
        exclude_dirs: Optional[Set[str]] = None,
        include_tests: bool = False,
    ) -> None:
        self.prefer_ts_ast = prefer_ts_ast
        self.exclude_dirs = set(exclude_dirs) if exclude_dirs is not None else set(DEFAULT_EXCLUDE_DIRS)
        self.include_tests = include_tests

    def _can_use_ts_ast(self, root_dir: Path, target_path: Path) -> bool:
        if not self.prefer_ts_ast or not _EXTRACTOR_SCRIPT.is_file():
            return False
        if shutil.which("node") is None:
            return False
        return (root_dir / "node_modules" / "typescript").is_dir() or (
            target_path / "node_modules" / "typescript"
        ).is_dir()

    def _parse_ts_ast_payload(self, stdout: str) -> Optional[Tuple[int, Dict[str, Set[str]], List[ShapeItem]]]:
        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError:
            return None
        imports_by_file: Dict[str, Set[str]] = {
            _norm_rel(rec["path"]): {_norm_rel(imp) for imp in rec.get("imports", [])}
            for rec in payload.get("files", [])
        }
        items = [
            ShapeItem(
                kind=raw["kind"], name=raw["name"], file=_norm_rel(raw["file"]),
                line=int(raw["line"]), end_line=int(raw.get("endLine", raw["line"])),
                fields=dict(raw.get("fields") or {}), shingles=frozenset(raw.get("shingles") or []),
                token_count=int(raw.get("tokenCount") or 0),
            )
            for raw in payload.get("items", [])
        ]
        return len(imports_by_file), imports_by_file, items

    def _extract_with_ts_ast(self, root_dir: Path, target_path: Path) -> Optional[Tuple[int, Dict[str, Set[str]], List[ShapeItem]]]:
        env = os.environ.copy()
        if self.include_tests:
            env["EDGE_SHAPE_INCLUDE_TESTS"] = "1"
        proc = subprocess.run(
            ["node", str(_EXTRACTOR_SCRIPT), str(root_dir), str(target_path)],
            capture_output=True, text=True, check=False, env=env,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        return self._parse_ts_ast_payload(proc.stdout)

    def _is_ts_source_file(self, filename: str) -> bool:
        return filename.endswith((".ts", ".tsx")) and not filename.endswith(".d.ts")

    def _eligible_fallback_file(self, root_dir: Path, path: Path) -> bool:
        if not self._is_ts_source_file(path.name):
            return False
        return self.include_tests or not _is_test_path(_safe_rel(root_dir, path))

    def _collect_fallback_files(self, root_dir: Path, target_path: Path) -> List[Path]:
        if target_path.is_file():
            return [target_path] if self._is_ts_source_file(target_path.name) else []
        if not target_path.exists():
            return []
        files: List[Path] = []
        for dirpath, dirnames, filenames in os.walk(target_path):
            dirnames[:] = sorted(d for d in dirnames if d not in self.exclude_dirs and not d.startswith("."))
            for fn in sorted(filenames):
                fp = Path(dirpath) / fn
                if self._eligible_fallback_file(root_dir, fp):
                    files.append(fp)
        return sorted(files)

    def _extract_with_fallback(self, root_dir: Path, target_path: Path) -> Tuple[int, Dict[str, Set[str]], List[ShapeItem]]:
        files = self._collect_fallback_files(root_dir, target_path)
        imports_by_file: Dict[str, Set[str]] = {}
        items: List[ShapeItem] = []
        for fp in files:
            rel = _safe_rel(root_dir, fp)
            source = fp.read_text(encoding="utf-8", errors="replace")
            imports, file_items = _extract_shapes_from_source_fallback(source, rel, fp, root_dir)
            imports_by_file[rel] = set(imports)
            items.extend(file_items)
        return len(files), imports_by_file, items

    def _load_lines(self, root_dir: Path, files: Iterable[str]) -> Dict[str, List[str]]:
        out: Dict[str, List[str]] = {}
        for rel in set(files):
            fp = root_dir / rel
            if fp.is_file():
                out[rel] = fp.read_text(encoding="utf-8", errors="replace").splitlines()
        return out

    def _record_shape_pair(
        self,
        left: ShapeItem,
        right: ShapeItem,
        rule_id: str,
        imports_by_file: Dict[str, Set[str]],
        blocking: List[ShapeCloneFinding],
        advisory: List[ShapeCloneFinding],
    ) -> None:
        overlap = _shape_overlap(left, right, min_jaccard=0.70)
        if overlap is None:
            return
        score, shared_keys = overlap
        is_advisory = (
            rule_id == RULE_UI_PROPS_CLONE
            and left.file != right.file
            and _is_direct_import_edge(left.file, right.file, imports_by_file)
        )
        finding = ShapeCloneFinding(
            rule_id=rule_id, score=score,
            left_symbol=left.name, left_file=left.file, left_line=left.line, left_end_line=left.end_line,
            right_symbol=right.name, right_file=right.file, right_line=right.line, right_end_line=right.end_line,
            shared_keys=shared_keys, suggested_fix=_suggested_fix_for_rule(rule_id, left, right),
            advisory=is_advisory, same_file=(left.file == right.file),
        )
        (advisory if is_advisory else blocking).append(finding)

    def _compare_shape_lists(
        self,
        list_a: Sequence[ShapeItem],
        list_b: Sequence[ShapeItem],
        same_list: bool,
        rule_id: str,
        imports_by_file: Dict[str, Set[str]],
        scoped_set: Optional[Set[str]],
        added_lines_by_file: Optional[Dict[str, Set[int]]],
        blocking: List[ShapeCloneFinding],
        advisory: List[ShapeCloneFinding],
    ) -> None:
        for i, left in enumerate(list_a):
            start_j = i + 1 if same_list else 0
            for right in list_b[start_j:]:
                if left.allow_reason or right.allow_reason:
                    continue
                if _passes_diff_scope(left, right, scoped_set, added_lines_by_file):
                    self._record_shape_pair(left, right, rule_id, imports_by_file, blocking, advisory)

    def _micro_pair_score(self, left: ShapeItem, right: ShapeItem) -> Optional[float]:
        same_file = left.file == right.file
        min_score = 0.75 if same_file else 0.80
        min_inter = 6 if same_file else 10
        if not same_file and min(len(left.shingles), len(right.shingles)) < 10:
            return None
        score = jaccard_similarity(left.shingles, right.shingles)
        return score if (score >= min_score and len(left.shingles & right.shingles) >= min_inter) else None

    def _compare_micro_helpers(
        self,
        helpers: Sequence[ShapeItem],
        scoped_set: Optional[Set[str]],
        added_lines_by_file: Optional[Dict[str, Set[int]]],
        blocking: List[ShapeCloneFinding],
    ) -> None:
        for left, right in itertools.combinations(helpers, 2):
            if left.allow_reason or right.allow_reason or not _passes_diff_scope(left, right, scoped_set, added_lines_by_file):
                continue
            score = self._micro_pair_score(left, right)
            if score is None:
                continue
            blocking.append(ShapeCloneFinding(
                rule_id=RULE_MICRO_CLONE, score=score,
                left_symbol=left.name, left_file=left.file, left_line=left.line, left_end_line=left.end_line,
                right_symbol=right.name, right_file=right.file, right_line=right.line, right_end_line=right.end_line,
                shared_keys=(), suggested_fix=_suggested_fix_for_rule(RULE_MICRO_CLONE, left, right),
                advisory=False, same_file=(left.file == right.file),
            ))

    def _extract_items(self, root_dir: Path, resolved_target: Path) -> Tuple[str, int, Dict[str, Set[str]], List[ShapeItem]]:
        if self._can_use_ts_ast(root_dir, resolved_target):
            extracted = self._extract_with_ts_ast(root_dir, resolved_target)
            if extracted is not None:
                return "ts-ast", *extracted
        return "python-fallback", *self._extract_with_fallback(root_dir, resolved_target)

    def _partition_items(self, items: Sequence[ShapeItem]) -> Dict[str, List[ShapeItem]]:
        buckets: Dict[str, List[ShapeItem]] = {"DOMAIN_TYPE": [], "UI_PROPS": [], "ZOD_SCHEMA": [], "MICRO_HELPER": []}
        for item in items:
            if item.kind in buckets:
                buckets[item.kind].append(item)
        return buckets

    def scan(
        self,
        target_path: Union[Path, str],
        scoped_files: Optional[List[str]] = None,
        added_lines_by_file: Optional[Dict[str, Set[int]]] = None,
    ) -> ShapeCloneReport:
        """Scan `target_path` for TS shape, Zod, UI props, and micro-helper clones."""
        resolved_target = Path(target_path).resolve()
        root_dir = _resolve_project_root(resolved_target)
        extractor_mode, files_scanned, imports_by_file, raw_items = self._extract_items(root_dir, resolved_target)
        lines_by_file = self._load_lines(root_dir, (item.file for item in raw_items))
        buckets = self._partition_items(_attach_allow_reasons(raw_items, lines_by_file))

        scoped_set = {_norm_rel(p) for p in scoped_files} if scoped_files is not None else None
        norm_added = {_norm_rel(k): set(v) for k, v in added_lines_by_file.items()} if added_lines_by_file is not None else None

        blocking: List[ShapeCloneFinding] = []
        advisory: List[ShapeCloneFinding] = []
        self._compare_shape_lists(buckets["ZOD_SCHEMA"], buckets["DOMAIN_TYPE"], False, RULE_ZOD_INTERFACE_DUP, imports_by_file, scoped_set, norm_added, blocking, advisory)
        self._compare_shape_lists(buckets["ZOD_SCHEMA"], buckets["ZOD_SCHEMA"], True, RULE_ZOD_CLONE, imports_by_file, scoped_set, norm_added, blocking, advisory)
        self._compare_shape_lists(buckets["DOMAIN_TYPE"], buckets["DOMAIN_TYPE"], True, RULE_SIBLING_TYPE, imports_by_file, scoped_set, norm_added, blocking, advisory)
        self._compare_shape_lists(buckets["UI_PROPS"], buckets["UI_PROPS"], True, RULE_UI_PROPS_CLONE, imports_by_file, scoped_set, norm_added, blocking, advisory)
        self._compare_micro_helpers(buckets["MICRO_HELPER"], scoped_set, norm_added, blocking)

        sort_key = lambda f: (-f.score, f.rule_id, f.left_file, f.left_line, f.right_file, f.right_line)
        blocking.sort(key=sort_key)
        advisory.sort(key=sort_key)

        return ShapeCloneReport(
            target_path=str(target_path), extractor_mode=extractor_mode, files_scanned=files_scanned,
            inventory_counts={
                "domain_types": len(buckets["DOMAIN_TYPE"]),
                "ui_props": len(buckets["UI_PROPS"]),
                "zod_schemas": len(buckets["ZOD_SCHEMA"]),
                "micro_helpers": len(buckets["MICRO_HELPER"]),
            },
            findings=blocking, advisory_findings=advisory, clusters=_build_clusters(blocking),
        )


def format_shape_clones_toon(report: ShapeCloneReport) -> str:
    """Encode a `ShapeCloneReport` into compact TOON format."""
    return encode({
        "shape_clones": {
            "extractor_mode": report.extractor_mode,
            "files_scanned": report.files_scanned,
            "inventory": report.inventory_counts,
            "findings": [
                {
                    "rule_id": f.rule_id,
                    "score": round(f.score, 3),
                    "left": f"{f.left_file}:{f.left_symbol}:{f.left_line}",
                    "right": f"{f.right_file}:{f.right_symbol}:{f.right_line}",
                    "fix": f.suggested_fix,
                }
                for f in report.findings
            ],
            "advisory_count": len(report.advisory_findings),
        }
    })


def format_shape_clones_markdown(report: ShapeCloneReport) -> str:
    """Render a `ShapeCloneReport` as Markdown."""
    lines = [
        "## Shape, Zod, UI-Props & Micro-Helper Clones",
        f"> **Extractor:** `{report.extractor_mode}` | **Files:** {report.files_scanned} | "
        f"**Blocking:** {len(report.findings)} | **Advisory:** {len(report.advisory_findings)}",
        "",
    ]
    if not report.findings and not report.advisory_findings:
        lines.append("No shape clone findings detected.")
        return "\n".join(lines)
    for f in report.findings:
        lines.append(
            f"- **`{f.rule_id}`** ({f.score * 100:.1f}%): "
            f"`{f.left_symbol}` ({f.left_file}:{f.left_line}) <-> "
            f"`{f.right_symbol}` ({f.right_file}:{f.right_line}) — {f.suggested_fix}"
        )
    for f in report.advisory_findings:
        lines.append(
            f"- *[advisory]* **`{f.rule_id}`** ({f.score * 100:.1f}%): "
            f"`{f.left_symbol}` ({f.left_file}:{f.left_line}) <-> "
            f"`{f.right_symbol}` ({f.right_file}:{f.right_line})"
        )
    return "\n".join(lines)


def format_shape_clones_human(report: ShapeCloneReport) -> str:
    """Render a `ShapeCloneReport` for terminal output."""
    lines = [
        "=" * 80,
        f"SHAPE CLONES ({report.extractor_mode} | {len(report.findings)} blocking, {len(report.advisory_findings)} advisory)",
        "=" * 80,
    ]
    if not report.findings and not report.advisory_findings:
        lines.append("No shape clone findings detected.")
        return "\n".join(lines)
    for f in report.findings:
        lines.append(
            f"[{f.rule_id}] {f.score * 100:.1f}% | "
            f"{f.left_symbol} ({f.left_file}:{f.left_line}) <-> "
            f"{f.right_symbol} ({f.right_file}:{f.right_line})"
        )
        if f.suggested_fix:
            lines.append(f"  fix: {f.suggested_fix}")
    for f in report.advisory_findings:
        lines.append(
            f"[advisory {f.rule_id}] {f.score * 100:.1f}% | "
            f"{f.left_symbol} ({f.left_file}:{f.left_line}) <-> "
            f"{f.right_symbol} ({f.right_file}:{f.right_line})"
        )
    return "\n".join(lines)
