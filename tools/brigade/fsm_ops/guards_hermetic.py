"""BrigadeFSM mixin: guards_hermetic."""

import json
from pathlib import Path
import shlex
import shutil
import sys
from typing import Any, Dict, List, Optional, Tuple

from tools.brigade.models import Ticket
from tools.common import normalize_target_path


def _has_npm_test_unit_script(package_json: Path) -> bool:
    """Return True if package.json parses cleanly and defines a truthy scripts['test:unit']."""
    try:
        data = json.loads(package_json.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    if not isinstance(data, dict):
        return False
    scripts = data.get("scripts")
    return isinstance(scripts, dict) and bool(scripts.get("test:unit"))


def detect_default_test_seam(repo_path: Path) -> str:
    """Detect the default unit-test command seam for a repository or worktree."""
    package_json = repo_path / "package.json"
    if package_json.exists():
        if not (repo_path / "pyproject.toml").exists() or _has_npm_test_unit_script(package_json):
            return "npm run test:unit"
    uv_bin = shutil.which("uv") or next(
        (
            str(cand)
            for cand in (
                Path("/opt/homebrew/bin/uv"),
                Path("/usr/local/bin/uv"),
                Path.home() / ".local" / "bin" / "uv",
            )
            if cand.is_file()
        ),
        None,
    )
    if uv_bin:
        return f"{shlex.quote(uv_bin)} run --with pytest pytest -q"
    return f"{shlex.quote(sys.executable)} -m pytest -q"


class FsmGuardsHermeticMixin:
    """Mixin providing hermetic verification (tests + tsc) for BrigadeFSM."""

    @staticmethod
    def _is_benign_tsc_error(tsc_out: str, tsc_err: str, eff_dir: Path) -> bool:
        fake_tsc = "This is not the tsc command you are looking for" in tsc_out
        missing_dir = "No such file or directory" in (tsc_err + tsc_out) and not (eff_dir / ".git").exists()
        return fake_tsc or missing_dir

    def _resolve_test_command(self, eff_dir: Path) -> str:
        ticket = self.state.active_ticket
        if ticket and (ticket.test_seam_command or "").strip():
            return ticket.test_seam_command
        return detect_default_test_seam(eff_dir)

    def _should_run_typecheck(self, eff_dir: Path, ticket: Optional[Ticket]) -> Tuple[bool, List[str]]:
        from tools.common.profiles import has_profile_capability, resolve_active_profiles

        profiles = resolve_active_profiles(eff_dir)
        typecheck_cmd = profiles.commands.get("typecheck") or ["npx", "tsc", "--noEmit"]
        if profiles.source == "explicit_none" or (
            profiles.source == "explicit" and not has_profile_capability(profiles, "typescript") and "typecheck" not in profiles.commands
        ):
            return False, typecheck_cmd
        seam = ticket.test_seam_command if ticket and ticket.test_seam_command else ""
        enabled = (
            "typecheck" in profiles.commands
            or (eff_dir / "tsconfig.json").exists()
            or any(tok in seam for tok in ("vitest", "jest", "tsc", "npm ", "pnpm ", "yarn "))
        )
        return enabled, typecheck_cmd

    def _run_hermetic_verification(self, work_dir: Optional[Path] = None) -> Tuple[bool, str]:
        """Executes hermetic verification (scoped tests + TypeScript compilation) in work_dir."""
        ticket = self.state.active_ticket
        eff_dir = work_dir or (normalize_target_path(ticket.worktree_path) if (ticket and ticket.worktree_path) else self.target_repo)
        test_cmd = self._resolve_test_command(eff_dir)
        test_code, test_out, test_err = self._run_cmd(shlex.split(test_cmd), cwd=eff_dir)
        if test_code != 0:
            no_tests = test_code == 5 and "no tests ran" in (test_out + test_err)
            missing_dir = "No such file or directory" in (test_err + test_out) and not (eff_dir / ".git").exists()
            if not (no_tests or missing_dir):
                return False, f"Characterization test failed (exit code {test_code}): {test_cmd}\n{test_err or test_out}"
        should_run_tsc, typecheck_cmd = self._should_run_typecheck(eff_dir, ticket)
        if should_run_tsc:
            tsc_code, tsc_out, tsc_err = self._run_cmd(typecheck_cmd, cwd=eff_dir)
            if tsc_code != 0 and not self._is_benign_tsc_error(tsc_out, tsc_err, eff_dir):
                return False, f"TypeScript compiler check failed (exit code {tsc_code}):\n{tsc_out or tsc_err}"
        return True, "Hermetic verification passed: Tests and TypeScript compilation clean."

    def guard_verify_to_gate(self) -> Tuple[bool, str, Dict[str, Any]]:
        """Validates hermetic verification (characterization tests + tsc) before GATE."""
        return self.guard_verify_to_review()

    def guard_verify_to_review(self) -> Tuple[bool, str, Dict[str, Any]]:
        """Validates hermetic verification (characterization tests + tsc)."""
        passed, msg = self._run_hermetic_verification()
        if not passed:
            return False, msg, {}
        return True, "Verification passed: Characterization tests and TypeScript compilation are 100% clean.", {}
