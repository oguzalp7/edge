"""
Hermetic RED contract tests for Slice 3 (#11):
Role-Scoped Brigade CLI Ownership Guard (tools/brigade/guard/cli_guard.py
wired through pre_tool.py & orchestrator_guard.py).

Validates:
- Pure stdlib module presence and facade hook wiring
- Shell wrapper unwrapping (wsl, bash -c/-lc, sh -c, uv run, python -m tools.brigade.cli,
  python3 tools/brigade/cli.py, ./bin/brigade, bin\\brigade.cmd, bare brigade)
- Compound shell command splitting (&&, ||, ;, |, newlines)
- Zero false positives on quoted string literals (commit messages, echo, grep, python -c)
- Complete 5-group role ownership matrix:
  UNKNOWN (passive), ORCHESTRATOR, EXAMINER,
  SEAM_ARCHITECT | CODER | SURGEON | QA_ENGINEER,
  SPEC_WRITER | RESEARCHER | SPEC_CRITIC
"""

import importlib
import importlib.util
from pathlib import Path
from unittest.mock import patch

import pytest

from tools.brigade import orchestrator_guard as guard


@pytest.fixture(autouse=True)
def _isolate_guard_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep active stations and tier state hermetic inside tmp_path."""
    monkeypatch.setattr(guard, "ACTIVE_STATIONS_FILE", tmp_path / "edge_active_stations.json")
    monkeypatch.setenv("EDGE_TIER_STATE_PATH", str(tmp_path / "edge_tier.json"))
    monkeypatch.delenv("EDGE_AFK", raising=False)
    monkeypatch.delenv("EDGE_AFK_MODE", raising=False)
    # CLI guard tests exercise POSIX compound syntax (&&, ||, grep) independently of Windows PS 5.1 guard.
    monkeypatch.setattr("tools.common.env.detect_os_mode", lambda: "linux")


def _eval_cmd(role: str, command: str, *, key: str = "CommandLine", tool: str = "run_command") -> dict:
    payload = {
        "conversationId": f"cid-{role.lower()}",
        "toolCall": {"name": tool, "args": {key: command}},
    }
    with patch.object(guard, "detect_session_role", return_value=(role, "test")):
        return guard.handle_pre_tool(payload)


def test_cli_guard_module_and_facade_wiring_exist() -> None:
    """tools.brigade.guard.cli_guard must exist and be wired into orchestrator_guard pre_tool dispatch."""
    spec = importlib.util.find_spec("tools.brigade.guard.cli_guard")
    assert spec is not None, "tools/brigade/guard/cli_guard.py must be implemented for Slice 3 (#11)"
    mod = importlib.import_module("tools.brigade.guard.cli_guard")
    assert mod is not None

    # Smoke check: CODER attempting finish-slice through handle_pre_tool must be denied
    res = _eval_cmd("CODER", "brigade finish-slice .")
    assert res.get("decision") == "deny"
    assert "finish-slice" in res.get("reason", "").lower()


@pytest.mark.parametrize(
    "wrapped_cmd",
    [
        "brigade finish-slice .",
        "./bin/brigade finish-slice .",
        "/opt/edge/bin/brigade abort . --reason test",
        r"bin\brigade.cmd finish-slice .",
        "bin/brigade.cmd abort .",
        "python3 tools/brigade/cli.py finish-slice .",
        "python tools/brigade/cli.py start-slice . --name demo",
        "python -m tools.brigade.cli finish-slice .",
        "python3 -m tools.brigade.cli confirm-merge .",
        "uv run python3 tools/brigade/cli.py finish-slice .",
        "uv run python -m tools.brigade.cli abort .",
        "uv run --with pytest python3 tools/brigade/cli.py triage .",
        "wsl --cd /tmp/repo brigade finish-slice .",
        "wsl --cd /tmp/repo python3 tools/brigade/cli.py start-slice . --name demo",
        "bash -c 'brigade finish-slice .'",
        "bash -lc 'python3 tools/brigade/cli.py abort .'",
        "sh -c 'brigade init .'",
        "wsl --cd /tmp/repo bash -lc 'brigade confirm-merge .'",
        "wsl -e brigade finish-slice .",
        "wsl --exec python3 tools/brigade/cli.py finish-slice .",
        "py -3 tools/brigade/cli.py finish-slice .",
    ],
)
def test_cli_guard_unwraps_wrappers_for_forbidden_subcommands(wrapped_cmd: str) -> None:
    """All shell/python/wsl/bin wrappers must be unwrapped and denied for CODER, allowed for ORCHESTRATOR & UNKNOWN."""
    res_coder = _eval_cmd("CODER", wrapped_cmd)
    assert res_coder.get("decision") == "deny", f"Expected CODER to be denied for: {wrapped_cmd}"
    reason = res_coder.get("reason", "")
    assert "WSL" not in reason.upper() and "POWERSHELL" not in reason.upper(), (
        f"Expected CLI ownership denial, not WSL guard denial: {reason}"
    )

    assert _eval_cmd("ORCHESTRATOR", wrapped_cmd).get("decision") == "allow"
    assert _eval_cmd("UNKNOWN", wrapped_cmd).get("decision") == "allow"


@pytest.mark.parametrize(
    "chained_cmd",
    [
        "pytest -q && brigade finish-slice .",
        "git status ; python3 tools/brigade/cli.py abort .",
        "false || brigade start-slice . --name foo",
        "echo ok | brigade init .",
        "git status\nbrigade seal-review . --verdict PASS --summary ok",
        "brigade status . && brigade triage .",
        "brigade advance . && brigade confirm-merge .",
    ],
)
def test_cli_guard_catches_forbidden_commands_in_compound_chains(chained_cmd: str) -> None:
    """Compound shell chains (&&, ||, ;, |, newlines) must inspect every segment."""
    res_coder = _eval_cmd("CODER", chained_cmd)
    assert res_coder.get("decision") == "deny", f"Expected CODER denial on compound chain: {chained_cmd}"
    assert _eval_cmd("ORCHESTRATOR", chained_cmd).get("decision") == "allow"
    assert _eval_cmd("UNKNOWN", chained_cmd).get("decision") == "allow"


def test_cli_guard_supports_lowercase_command_arg_key() -> None:
    """CLI guard must inspect both CommandLine and command arg keys."""
    assert _eval_cmd("CODER", "brigade finish-slice .", key="command").get("decision") == "deny"
    assert _eval_cmd("CODER", "brigade advance .", key="command").get("decision") == "allow"


@pytest.mark.parametrize(
    "quoted_cmd",
    [
        'git commit -m "docs: explain brigade finish-slice and brigade abort"',
        "git commit -m 'fix: guard brigade start-slice and brigade seal-review'",
        'echo "brigade abort ."',
        "echo 'python3 tools/brigade/cli.py finish-slice .'",
        'grep -rn "brigade finish-slice" docs/',
        'python3 -c \'print("brigade finish-slice .")\'',
        'git commit -m "chore: brigade init" && brigade status .',
        "uv run --with pytest pytest -q",
        "python3 tools/gate.py . --track core --base main",
    ],
)
def test_cli_guard_zero_false_positives_on_quoted_literals(quoted_cmd: str) -> None:
    """Quoted string literals mentioning brigade subcommands must NEVER trigger false-positive denials."""
    for role in ("CODER", "SEAM_ARCHITECT", "SURGEON", "QA_ENGINEER", "EXAMINER", "RESEARCHER", "SPEC_WRITER"):
        res = _eval_cmd(role, quoted_cmd)
        assert res.get("decision") == "allow", (
            f"False positive denial for role={role} on quoted command: {quoted_cmd} -> {res}"
        )


def test_cli_guard_enforces_full_role_ownership_matrix() -> None:
    """Validates exact allow/deny matrix across all 5 role groups per Epic #8 / Child #11."""
    lifecycle_mutations = (
        "start-slice . --name demo",
        "finish-slice .",
        "abort . --reason test",
        "confirm-merge .",
        "triage .",
        "init .",
    )

    # 1. UNKNOWN ([INV-ORCH-SESSION-GATE] passive) & ORCHESTRATOR: allow all
    for unrestricted_role in ("UNKNOWN", "ORCHESTRATOR"):
        for sub in (*lifecycle_mutations, "seal-review . --verdict PASS --summary ok", "advance .", "status .", "ticket ."):
            res = _eval_cmd(unrestricted_role, f"brigade {sub}")
            assert res.get("decision") == "allow", f"{unrestricted_role} must allow 'brigade {sub}'"

    # 2. EXAMINER: allow seal-review|add-finding|clear-findings|status|ticket|advance (+ diagnostics); deny lifecycle mutations
    examiner_allowed = (
        "seal-review . --verdict PASS --summary ok",
        "add-finding . --axis spec --severity CRITICAL --file a.py --rule R1 --desc d",
        "clear-findings .",
        "status .",
        "ticket .",
        "advance .",
        "graph .",
        "stations .",
    )
    for sub in examiner_allowed:
        assert _eval_cmd("EXAMINER", f"brigade {sub}").get("decision") == "allow", f"EXAMINER must allow {sub}"
    for sub in lifecycle_mutations:
        assert _eval_cmd("EXAMINER", f"brigade {sub}").get("decision") == "deny", f"EXAMINER must deny {sub}"

    # 3. Mid-chain workers (SEAM_ARCHITECT, CODER, SURGEON, QA_ENGINEER):
    #    allow advance|status|ticket|escalate (+ station helpers); deny lifecycle mutations & seal-review
    worker_allowed = ("advance .", "status .", "ticket .", "escalate . --reason blocked")
    worker_denied = (*lifecycle_mutations, "seal-review . --verdict PASS --summary ok")
    for worker_role in ("SEAM_ARCHITECT", "CODER", "SURGEON", "QA_ENGINEER"):
        for sub in worker_allowed:
            assert _eval_cmd(worker_role, f"brigade {sub}").get("decision") == "allow", f"{worker_role} must allow {sub}"
        for sub in worker_denied:
            assert _eval_cmd(worker_role, f"brigade {sub}").get("decision") == "deny", f"{worker_role} must deny {sub}"

    # Station-specific helpers stay allowed for their owning workers
    assert _eval_cmd("QA_ENGINEER", 'brigade qa-inspect "button" .').get("decision") == "allow"
    assert _eval_cmd("QA_ENGINEER", "brigade add-finding . --axis qa --severity CRITICAL --file a.tsx --rule QA --desc d").get("decision") == "allow"
    assert _eval_cmd("SURGEON", "brigade seal-refactor .").get("decision") == "allow"

    # 4. Planning/Recon/Critic (SPEC_WRITER, RESEARCHER, SPEC_CRITIC):
    #    allow status|ticket|escalate|prototype|critique-spec; deny advance AND all lifecycle mutations & seal-review
    planning_allowed = (
        "status .",
        "ticket .",
        "escalate . --reason need-input",
        "prototype . --action status",
        "critique-spec . --spec docs/s.md --native --json",
    )
    planning_denied = ("advance .", *lifecycle_mutations, "seal-review . --verdict PASS --summary ok")
    for plan_role in ("SPEC_WRITER", "RESEARCHER", "SPEC_CRITIC"):
        for sub in planning_allowed:
            assert _eval_cmd(plan_role, f"brigade {sub}").get("decision") == "allow", f"{plan_role} must allow {sub}"
        for sub in planning_denied:
            assert _eval_cmd(plan_role, f"brigade {sub}").get("decision") == "deny", f"{plan_role} must deny {sub}"
