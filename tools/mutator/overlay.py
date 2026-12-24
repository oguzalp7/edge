"""Worker Overlay Materialization and Leak-Free Cleanup."""

import os
from pathlib import Path
import shutil
import stat
import subprocess
from typing import Dict, List, Optional, Set, Union
import uuid

CONFIG_FILES = [
    "vitest.config.ts", "vitest.config.mts", "vitest.config.js", "vite.config.ts",
    "tsconfig.json", "package.json", "pyproject.toml", "pytest.ini",
]
_IMPORTER_CACHE: Dict[str, List[Path]] = {}
_IGNORED_DIRS = {".git", "node_modules", ".edge", ".next", "dist", "build", ".venv"}
_SOURCE_EXTS = (".ts", ".tsx", ".js", ".jsx", ".py")


def clear_importer_cache(repo_root: Optional[Union[Path, str]] = None) -> None:
    """Clear cached candidate source/test index for one repo or all repos."""
    if repo_root is None:
        _IMPORTER_CACHE.clear()
        return
    _IMPORTER_CACHE.pop(str(Path(repo_root).resolve()), None)


def _get_cached_repo_files(repo_root: Path) -> List[Path]:
    key = str(repo_root.resolve())
    if key in _IMPORTER_CACHE:
        return [p for p in _IMPORTER_CACHE[key] if p.exists()]
    files = [p for p in repo_root.rglob("*") if p.is_file() and p.suffix in _SOURCE_EXTS and not any(d in p.parts for d in _IGNORED_DIRS)]
    _IMPORTER_CACHE[key] = files
    return files


def _build_import_tokens(target_rel: str) -> Set[str]:
    tokens = {Path(target_rel).stem, target_rel}
    if target_rel.endswith(_SOURCE_EXTS):
        no_ext = target_rel.rsplit(".", 1)[0]
        tokens.add(no_ext)
        if no_ext.startswith("src/"):
            tokens.update(("@/" + no_ext[4:], no_ext[4:]))
    return tokens


def _find_all_importers(repo_root: Path, target_rel_path: str) -> Set[Path]:
    target_rel = Path(target_rel_path).as_posix()
    tokens, resolved_root = _build_import_tokens(target_rel), repo_root.resolve()
    importers: Set[Path] = set()
    for p in _get_cached_repo_files(repo_root):
        try:
            rel = p.resolve().relative_to(resolved_root).as_posix()
            if rel != target_rel and any(tok in p.read_text(encoding="utf-8", errors="ignore") for tok in tokens):
                importers.add(p)
        except Exception:
            continue
    return importers


def _copy_profile_configs(repo: Path, overlay: Path) -> None:
    from tools.common.profiles import has_profile_capability, resolve_active_profiles

    prof = resolve_active_profiles(repo)
    ts_active = prof.source not in ("explicit", "explicit_none") or has_profile_capability(prof, "typescript")
    cfg_list = CONFIG_FILES if ts_active else ["package.json", "pyproject.toml", "pytest.ini"]
    for cfg in cfg_list:
        cfg_path = repo / cfg
        if cfg_path.is_file():
            shutil.copy2(cfg_path, overlay / cfg)


def _is_reparse_link(path: Path) -> bool:
    """Return True if path is a symlink or a Windows directory junction."""
    if path.is_symlink():
        return True
    if hasattr(path, "is_junction") and path.is_junction():
        return True
    if hasattr(os.path, "isjunction") and os.path.isjunction(path):
        return True
    if os.name == "nt":
        try:
            st = os.lstat(path)
            return bool(getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
        except OSError:
            return False
    return False


def _try_win_junction(src: Path, dst: Path) -> bool:
    """Attempt to create an NTFS directory junction on Windows."""
    try:
        import _winapi

        if hasattr(_winapi, "CreateJunction"):
            _winapi.CreateJunction(str(src), str(dst))
            return True
    except (ImportError, AttributeError, OSError):
        pass
    try:
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(dst), str(src)],
            check=True,
            capture_output=True,
        )
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def _create_dir_fallback(src: Path, dst: Path) -> None:
    """Create a Windows directory junction or copy directory as fallback."""
    if os.name == "nt" and _try_win_junction(src, dst):
        return
    try:
        shutil.copytree(src, dst)
    except OSError:
        pass


def _create_file_fallback(src: Path, dst: Path) -> None:
    """Create a hardlink or copy file when symlink creation fails."""
    try:
        os.link(src, dst)
        return
    except OSError:
        pass
    try:
        shutil.copy2(src, dst)
    except OSError:
        pass


def _safe_symlink(src: Path, dst: Path, is_dir: bool) -> None:
    """Materialize a symlink from dst to src, with non-admin Windows fallbacks."""
    if dst.exists() or _is_reparse_link(dst):
        return
    try:
        os.symlink(src, dst, target_is_directory=is_dir)
    except OSError:
        if is_dir:
            _create_dir_fallback(src, dst)
        else:
            _create_file_fallback(src, dst)


def _populate_dir(repo: Path, overlay: Path, current_rel: Path, required_dirs: Set[str]) -> None:
    (overlay / current_rel).mkdir(parents=True, exist_ok=True)
    for entry in (repo / current_rel).iterdir():
        if entry.name in (".git", ".edge") or entry.name in CONFIG_FILES:
            continue
        entry_rel = (current_rel / entry.name) if str(current_rel) != "." else Path(entry.name)
        entry_posix = entry_rel.as_posix()
        if entry.is_dir() and entry_posix in required_dirs:
            _populate_dir(repo, overlay, entry_rel, required_dirs)
        elif entry.is_dir() or entry.is_file():
            _safe_symlink(entry, overlay / entry_posix, entry.is_dir())


def _collect_required_dirs(copied_rel_files: Set[str]) -> Set[str]:
    required_dirs: Set[str] = set()
    for rel_f in copied_rel_files:
        p = Path(rel_f).parent
        while p != Path("."):
            required_dirs.add(p.as_posix())
            p = p.parent
    return required_dirs


def create_worker_overlay(
    repo_root: Union[Path, str], target_rel_path: str, mutated_bytes: bytes, work_root: Optional[Union[Path, str]] = None,
) -> Path:
    """Create isolated worker overlay with configs, mutated target, importers, and symlinks."""
    repo = Path(repo_root).resolve()
    target_norm = Path(target_rel_path).as_posix()
    base_work = Path(work_root).resolve() if work_root else (repo / ".edge" / "mutation-workers")
    overlay = base_work / f"worker-{uuid.uuid4().hex[:8]}"
    overlay.mkdir(parents=True, exist_ok=True)
    _copy_profile_configs(repo, overlay)
    mut_dest = overlay / target_norm
    mut_dest.parent.mkdir(parents=True, exist_ok=True)
    mut_dest.write_bytes(mutated_bytes)
    importers = _find_all_importers(repo, target_norm)
    for imp in importers:
        dest = overlay / imp.relative_to(repo).as_posix()
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(imp, dest)
    copied = {target_norm} | {imp.relative_to(repo).as_posix() for imp in importers}
    _populate_dir(repo, overlay, Path("."), _collect_required_dirs(copied))
    return overlay


def _remove_reparse_link(path: Path) -> None:
    """Remove a symlink or Windows directory junction without touching its target."""
    try:
        if path.is_symlink():
            path.unlink()
        else:
            path.rmdir()
    except OSError:
        try:
            path.rmdir()
        except OSError:
            pass


def _remove_tree_safe(path: Path) -> None:
    """Recursively remove a directory tree without descending into symlinks or junctions."""
    if _is_reparse_link(path):
        _remove_reparse_link(path)
        return
    try:
        if path.is_dir():
            for child in list(path.iterdir()):
                _remove_tree_safe(child)
            path.rmdir()
        else:
            path.unlink()
    except OSError:
        pass


def cleanup_worker_overlay(overlay_path: Union[Path, str]) -> None:
    """Safely remove worker overlay without following symlinks or junctions into the real repo."""
    overlay = Path(overlay_path)
    if not overlay.exists() and not _is_reparse_link(overlay):
        return
    _remove_tree_safe(overlay)
