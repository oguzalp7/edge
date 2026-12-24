"""
Ephemeral agy wrapper shim and model quota protector.
"""

import os
import shutil
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Generator, List


_KNOWN_AGY_LOCATIONS: List[str] = [
    "/opt/homebrew/bin/agy",
    "/usr/local/bin/agy",
    "~/.local/bin/agy",
    "~/.gemini/antigravity/bin/agy",
    "~/Library/Application Support/Antigravity/bin/agy",
]

_KNOWN_WINDOWS_AGY_LOCATIONS: List[str] = [
    r"%USERPROFILE%\.gemini\antigravity\bin\agy.cmd",
    r"%APPDATA%\Antigravity\bin\agy.cmd",
    r"%LOCALAPPDATA%\Programs\antigravity\bin\agy.cmd",
]

_SHIM_BINARIES: List[str] = ["agy", "antigravity"]


def _find_windows_agy() -> str:
    """Finds the underlying host agy.cmd binary on Windows."""
    for loc in _KNOWN_WINDOWS_AGY_LOCATIONS:
        expanded = os.path.expandvars(loc)
        if "%" not in expanded and os.path.exists(expanded):
            return expanded
    return str(Path.home() / ".gemini" / "antigravity" / "bin" / "agy.cmd")


def _find_real_agy() -> str:
    """Finds the underlying host agy binary before PATH manipulation."""
    found = shutil.which("agy")
    if found:
        return found
    if os.name == "nt":
        return _find_windows_agy()
    home_agy = str(Path.home() / ".local" / "bin" / "agy")
    for loc in [home_agy, *_KNOWN_AGY_LOCATIONS]:
        expanded = os.path.expanduser(loc)
        if os.path.exists(expanded):
            return expanded
    return "/usr/local/bin/agy"


def _generate_shim_content(real_agy: str, model: str) -> str:
    return f"""#!/usr/bin/env bash
REAL_AGY="{real_agy}"
MODEL="{model}"

filtered_args=()
has_model=false

for arg in "$@"; do
  if [ "$arg" = "--verbose" ] || [ "$arg" = "-verbose" ]; then
    continue
  fi
  if [[ "$arg" == --model* ]] || [ "$arg" = "-m" ]; then
    has_model=true
  fi
  filtered_args+=("$arg")
done

if [ "$has_model" = true ]; then
  exec "$REAL_AGY" "${{filtered_args[@]}}"
else
  exec "$REAL_AGY" --model "$MODEL" "${{filtered_args[@]}}"
fi
"""


def _generate_windows_cmd_content() -> str:
    """Generates a Windows batch (.cmd) wrapper that delegates to _agy_shim.py."""
    return (
        "@echo off\r\n"
        f'"{sys.executable}" "%~dp0_agy_shim.py" %*\r\n'
        "exit /b %ERRORLEVEL%\r\n"
    )


def _generate_windows_helper_content(real_agy: str, model: str) -> str:
    """Generates the Python helper script (_agy_shim.py) for Windows shims."""
    return (
        "import subprocess\n"
        "import sys\n"
        "from pathlib import Path\n\n"
        f"REAL_AGY = {real_agy!r}\n"
        f"MODEL = {model!r}\n\n"
        "def main() -> int:\n"
        "    shim_dir = Path(__file__).resolve().parent\n"
        "    real_path = Path(REAL_AGY).resolve()\n"
        "    if real_path == shim_dir or shim_dir in real_path.parents:\n"
        "        sys.stderr.write(f'Refusing recursive shim invocation: {REAL_AGY}\\n')\n"
        "        return 127\n"
        "    filtered: list[str] = []\n"
        "    has_model = False\n"
        "    for arg in sys.argv[1:]:\n"
        "        if arg in ('--verbose', '-verbose'):\n"
        "            continue\n"
        "        if arg == '-m' or arg == '--model' or arg.startswith('--model='):\n"
        "            has_model = True\n"
        "        filtered.append(arg)\n"
        "    final_args = filtered if has_model else ['--model', MODEL, *filtered]\n"
        "    proc = subprocess.run([REAL_AGY, *final_args])\n"
        "    return proc.returncode\n\n"
        "if __name__ == '__main__':\n"
        "    sys.exit(main())\n"
    )


def _write_shim_scripts(shim_dir: Path, real_agy: str, model: str) -> None:
    """Writes the wrapper scripts for all binary candidates in the shim directory."""
    if os.name == "nt":
        helper_path = shim_dir / "_agy_shim.py"
        helper_path.write_text(_generate_windows_helper_content(real_agy, model), encoding="utf-8")
        cmd_content = _generate_windows_cmd_content()
        for bin_name in _SHIM_BINARIES:
            script_path = shim_dir / f"{bin_name}.cmd"
            with open(script_path, "w", encoding="utf-8", newline="") as f:
                f.write(cmd_content)
        return

    script_content = _generate_shim_content(real_agy, model)
    for bin_name in _SHIM_BINARIES:
        script_path = shim_dir / bin_name
        script_path.write_text(script_content, encoding="utf-8")
        script_path.chmod(0o755)


@contextmanager
def create_agy_shim(model: str = "gemini-3.8-flash-medium") -> Generator[Path, None, None]:
    """
    Creates an ephemeral directory containing executable 'agy' and 'antigravity' wrappers.
    Prepends this directory to PATH for child subprocesses.
    Guarantees clean teardown on exit.
    """
    real_agy = _find_real_agy()
    temp_dir_str = tempfile.mkdtemp(prefix="edge-gnhf-shim-")
    temp_dir = Path(temp_dir_str)
    orig_path = os.environ.get("PATH", "")

    try:
        _write_shim_scripts(temp_dir, real_agy, model)
        os.environ["PATH"] = f"{temp_dir}{os.pathsep}{orig_path}" if orig_path else str(temp_dir)
        yield temp_dir
    finally:
        os.environ["PATH"] = orig_path
        shutil.rmtree(temp_dir, ignore_errors=True)
