"""TSX/TS import/export extraction and relative path helpers for GraphBuilder."""

from pathlib import Path
import re
from typing import List, Optional

from .models import ComponentImport, ComponentReexport

_NAMED_EXPORT_RE = re.compile(r"export\s+(?:default\s+)?(?:function|const|class|let)\s+([A-Za-z0-9_]+)")
_DEFAULT_EXPORT_RE = re.compile(r"export\s+default\s+([A-Za-z0-9_]+)\s*;")
_IMPORT_STMT_RE = re.compile(r"import\s+(?:type\s+)?(?:([A-Za-z0-9_]+)\s*,?\s*)?(?:\{([^}]+)\})?\s*from\s*['\"]([^'\"]+)['\"]", re.MULTILINE)
_STRIP_IMPORTS_RE = re.compile(r"import\s+(?:type\s+)?(?:[\s\S]*?from\s+)?['\"][^'\"]+['\"]\s*;?")
_TYPE_PREFIX_RE = re.compile(r"^type\s+")
_NAMED_REEXPORT_RE = re.compile(r"export\s+(?:type\s+)?\{([^}]+)\}\s*from\s*['\"]([^'\"]+)['\"]", re.MULTILINE)
_WILDCARD_REEXPORT_RE = re.compile(r"export\s+\*(?:\s+as\s+([A-Za-z0-9_]+))?\s+from\s*['\"]([^'\"]+)['\"]", re.MULTILINE)


def relativize_src_path(file_path: Path, root_dir: Path, src_dir: Path) -> Optional[str]:
    """Normalize file_path relative to root_dir or src_dir."""
    try:
        return file_path.relative_to(root_dir).as_posix()
    except ValueError:
        try:
            p = file_path.relative_to(src_dir).as_posix()
            return p if p.startswith("src/") else f"src/{p}"
        except ValueError:
            return None


def extract_exports(content: str, default_name: str) -> List[str]:
    """Extract exported symbol names from TSX/TS source."""
    exports = list(_NAMED_EXPORT_RE.findall(content))
    default_match = _DEFAULT_EXPORT_RE.search(content)
    if default_match:
        exports.append(default_match.group(1))
    elif "export default" in content:
        exports.append(default_name)
    return list(set(exports))


def _clean_specifier(spec: str) -> str:
    """Strip inline 'type ' prefix and extract local alias if 'as' is present."""
    p = _TYPE_PREFIX_RE.sub("", spec.strip()).strip()
    if not p:
        return ""
    if " as " in p:
        return _TYPE_PREFIX_RE.sub("", p.split(" as ", 1)[1].strip()).strip()
    return p


def _parse_import_symbols(default_sym: Optional[str], named_block: Optional[str]) -> List[str]:
    symbols: List[str] = [default_sym.strip()] if default_sym else []
    for part in (named_block or "").split(","):
        local_sym = _clean_specifier(part)
        if local_sym:
            symbols.append(local_sym)
    return symbols


def extract_imports(content: str) -> List[ComponentImport]:
    """Extract import statements and identify dead vs used symbols."""
    body_content = _STRIP_IMPORTS_RE.sub("", content)
    imports: List[ComponentImport] = []
    for match in _IMPORT_STMT_RE.finditer(content):
        default_sym = match.group(1).strip() if match.group(1) else None
        source_str = match.group(3)
        symbols = _parse_import_symbols(default_sym, match.group(2))
        used = [s for s in symbols if re.search(rf"\b{re.escape(s)}\b", body_content)]
        exempt_react_default = default_sym == "React" and source_str == "react"
        dead = [s for s in symbols if s not in used and not (exempt_react_default and s == "React")]
        imports.append(ComponentImport(source_str=source_str, imported_symbols=symbols, used_symbols=used, dead_symbols=dead))
    return imports


def extract_reexports(content: str) -> List[ComponentReexport]:
    """Extract named, aliased, multi-line, and wildcard barrel re-exports."""
    reexports: List[ComponentReexport] = []
    for match in _NAMED_REEXPORT_RE.finditer(content):
        exported = [s for part in match.group(1).split(",") if (s := _clean_specifier(part))]
        reexports.append(ComponentReexport(source_str=match.group(2), exported_symbols=exported, is_wildcard=False))
    for match in _WILDCARD_REEXPORT_RE.finditer(content):
        alias = match.group(1).strip() if match.group(1) else None
        reexports.append(
            ComponentReexport(
                source_str=match.group(2),
                exported_symbols=[alias] if alias else [],
                is_wildcard=True,
            )
        )
    return reexports


def resolve_import_path(current_file: Path, source_str: str, root_dir: Path, src_dir: Path) -> Optional[str]:
    """Resolve @/ or relative import target to normalized repository-relative path."""
    if source_str.startswith("@/"):
        target_path = src_dir / source_str[2:]
    elif source_str.startswith("."):
        target_path = (current_file.parent / source_str).resolve()
    else:
        return None
    for cand in (target_path.with_suffix(".tsx"), target_path.with_suffix(".ts"), target_path / "index.tsx", target_path / "index.ts", target_path):
        if cand.is_file():
            return relativize_src_path(cand, root_dir, src_dir)
    return None
