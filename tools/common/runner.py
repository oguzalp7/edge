"""
Subprocess execution runner for Edge Tools.
Handles transparent dispatching between Windows host and WSL Linux environment.
"""

import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple, Union

from .env import get_wsl_distro
from .paths import is_wsl_path, to_wsl_path

WSL_DISTRO: str = get_wsl_distro()


_WSL_DISTRO_NOT_FOUND_MARKERS: Tuple[str, ...] = (
    "wsl_e_distro_not_found",
    "there is no distribution with the supplied name",
    "sağlanan ada sahip",
    "salanan ada sahip",
)
_NPM_SHIM_SCRIPT_RE = re.compile(r'(?:%~dp0|%dp0%)[\\/]([^"\'\r\n]+?\.(?:m|c)?js)', re.IGNORECASE)


def _unwrap_node_cmd_shim(
    shim_path: Path, which_fn: Callable[[str], Optional[str]]
) -> Optional[Tuple[str, str]]:
    """Extract (node_exe, script_js) from an npm/node .cmd/.bat shim if possible."""
    try:
        text = shim_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    for line in text.splitlines():
        if "%*" not in line:
            continue
        match = _NPM_SHIM_SCRIPT_RE.search(line)
        if not match:
            continue
        script_path = shim_path.parent / match.group(1).replace("\\", "/")
        if not script_path.is_file():
            continue
        sibling_node = shim_path.parent / "node.exe"
        node_exe = str(sibling_node) if sibling_node.is_file() else (which_fn("node") or "node")
        return node_exe, str(script_path)
    return None


def resolve_windows_argv(
    cmd: Sequence[str],
    *,
    which_fn: Optional[Callable[[str], Optional[str]]] = None,
    os_name: Optional[str] = None,
) -> List[str]:
    """Resolve Windows .cmd/.bat shims for shell=False execution, unwrapping npm/node shims."""
    if (os_name or os.name) != "nt" or not cmd:
        return list(cmd)
    lookup = which_fn or shutil.which
    resolved = lookup(cmd[0])
    if not resolved or Path(resolved).suffix.lower() not in (".cmd", ".bat"):
        return list(cmd)
    unwrapped = _unwrap_node_cmd_shim(Path(resolved), lookup)
    if unwrapped is not None:
        return [unwrapped[0], unwrapped[1], *cmd[1:]]
    return [resolved, *cmd[1:]]


def _build_wsl_bash_command(cmd: Union[List[str], str], wsl_cwd: str) -> str:
    """Builds a safely shlex-quoted bash command anchored to wsl_cwd."""
    inner_cmd = shlex.join(cmd) if isinstance(cmd, list) else cmd
    return f"cd {shlex.quote(wsl_cwd)} && {inner_cmd}"


def _is_wsl_distro_not_found(stdout: str, stderr: str) -> bool:
    """Detect WSL_E_DISTRO_NOT_FOUND in UTF-16LE (NUL-interleaved) or ASCII WSL output."""
    combined = f"{stdout or ''}\n{stderr or ''}".replace("\x00", "").lower()
    return any(marker in combined for marker in _WSL_DISTRO_NOT_FOUND_MARKERS)


def _prepare_exec_command(
    cmd: Union[List[str], str], cwd: Optional[Union[Path, str]]
) -> Tuple[Union[List[str], str], Optional[str], Optional[List[str]]]:
    work_dir = Path(cwd) if cwd else Path.cwd()
    if is_wsl_path(work_dir) and os.name == "nt":
        full_bash = _build_wsl_bash_command(cmd, to_wsl_path(work_dir))
        distro = get_wsl_distro() or WSL_DISTRO
        if distro:
            return ["wsl", "-d", distro, "bash", "-c", full_bash], None, ["wsl", "bash", "-c", full_bash]
        return ["wsl", "bash", "-c", full_bash], None, None
    resolved_cmd: Union[List[str], str] = resolve_windows_argv(cmd) if isinstance(cmd, list) else cmd
    return resolved_cmd, (str(work_dir) if work_dir.exists() else None), None


def _exec_subprocess(
    exec_cmd: Union[List[str], str], exec_cwd: Optional[str], timeout: int
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        exec_cmd,
        cwd=exec_cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=isinstance(exec_cmd, str),
        timeout=timeout,
    )


def run_command(
    cmd: Union[List[str], str],
    cwd: Optional[Union[Path, str]] = None,
    timeout: int = 300,
) -> Tuple[int, str, str]:
    """
    Executes a command cleanly.
    If the working directory is in WSL on Windows, routes via `wsl [-d <distro>] bash -c`.
    Retries once without `-d <distro>` on `WSL_E_DISTRO_NOT_FOUND`.
    Returns (exit_code, stdout, stderr).
    """
    exec_cmd, exec_cwd, fallback_wsl_cmd = _prepare_exec_command(cmd, cwd)
    try:
        res = _exec_subprocess(exec_cmd, exec_cwd, timeout)
        if res.returncode != 0 and fallback_wsl_cmd is not None and _is_wsl_distro_not_found(res.stdout, res.stderr):
            res = _exec_subprocess(fallback_wsl_cmd, None, timeout)
        return res.returncode, res.stdout.strip(), res.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", f"Error: Command timed out after {timeout} seconds"
    except Exception as e:
        return 1, "", f"Execution error: {str(e)}"
