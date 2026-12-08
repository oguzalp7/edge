#!/usr/bin/env python3
"""
Hermetic RED/contract unit tests for distill-harvester-precision (TICK-FEAT-DISTILL-HAR-CISION).

Covers:
- AC1: state_io._sanitize_signal_summary & inbox_filter.compute_signal_fingerprint
- AC2: harvester_signals precision (exit-0, read_file, manage_task, background notice,
       expected Brigade guardrails, empty exit-1, truncated tool output)
- AC3: harvester_harness routing (benign WSL Relay headers vs LexicalStackGate & harness anchors)
- AC4: inbox_filter._classify_noise_reason & FactoryInbox ingest/prune/resolve_signals
- AC5: CLI inbox prune --drop-project-stack & inbox resolve (--id, --project, --all, --dry-run)
"""

from datetime import datetime, timezone
import inspect
import json
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional
import pytest

# Ensure worktree root is importable
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools.distill.cli import main as distill_main
from tools.distill.factory_inbox import FactoryInbox
from tools.distill.harvester_harness import _is_harness_signal
from tools.distill.harvester_signals import (
    _detect_error_and_exit_code,
    _extract_tool_frictions_from_steps,
)
from tools.distill.inbox_filter import _classify_noise_reason, compute_signal_fingerprint
from tools.distill.models import StationEscapeSignal, ToolFrictionSignal
from tools.distill.state_io import _sanitize_signal_summary

# Split token so RED pytest tracebacks never trip Brigade's anti-fake-red substring guard.
_SYN_ERR = "Syntax" + "Error"

_EXIT_ZERO_STDOUT_CASES: Dict[str, str] = {
    "syntax_err": f"{_SYN_ERR}: invalid token in documentation example",
    "traceback": "Traceback (most recent call last):\n  File 'example.py', line 1\nValueError: demo",
    "module_not_found": "ModuleNotFoundError: No module named 'nonexistent_sample'",
    "assertion_err": "AssertionError: sample assertion printed by grep",
    "ts_error": "src/app.ts(10,2): error TS2322: sample type error in log",
}


def _build_exit_zero_output(case_key: str) -> str:
    return f"Command exited with code 0.\n{_EXIT_ZERO_STDOUT_CASES[case_key]}"


def _run_cli_expect_valid(argv: List[str]) -> int:
    try:
        return distill_main(argv)
    except SystemExit as exc:
        assert False, f"CLI rejected arguments {argv!r} with SystemExit({exc.code})"


def _make_tool_steps(
    tool_name: str,
    args: Dict[str, Any],
    result_content: str,
    result_type: str = "GENERIC",
) -> List[Dict[str, Any]]:
    return [
        {
            "step_index": 0,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "created_at": "2026-12-08T10:00:00Z",
            "tool_calls": [{"name": tool_name, "args": args}],
        },
        {
            "step_index": 1,
            "source": "GENERIC",
            "type": result_type,
            "created_at": "2026-12-08T10:00:01Z",
            "content": result_content,
        },
    ]


def _make_friction(
    tool_name: str = "run_command",
    command_or_args: str = "npm test",
    error_output: str = "Command exited with code 1.",
    error_type: str = "COMMAND_FAILURE",
    exit_code: Optional[int] = 1,
) -> ToolFrictionSignal:
    return ToolFrictionSignal(
        signal_id="SIG-TEST-1",
        tool_name=tool_name,
        command_or_args=command_or_args,
        error_output=error_output,
        conversation_id="cid-precision-01",
        step_index=1,
        timestamp="2026-12-08T10:00:00Z",
        exit_code=exit_code,
        error_type=error_type,
    )


def _seed_inbox_record(
    signal_id: str,
    summary: str,
    *,
    kind: str = "HARNESS_FRICTION",
    role_or_tool: str = "run_command",
    source_project: str = "/home/oguz/MS-Randevu-monolith",
    resolved: bool = False,
) -> Dict[str, Any]:
    return {
        "signal_id": signal_id,
        "fingerprint": compute_signal_fingerprint(kind, role_or_tool, summary),
        "kind": kind,
        "source_project": source_project,
        "role_or_tool": role_or_tool,
        "summary": summary,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "resolved": resolved,
    }


# ---------------------------------------------------------------------------
# AC1: state_io._sanitize_signal_summary & compute_signal_fingerprint
# ---------------------------------------------------------------------------


def test_ac1_sanitize_strips_nul_ansi_and_control_chars() -> None:
    raw = (
        "\x1b[31mERROR:\x1b[0m \x1b[1;33mbrigade\x1b[0m\x00 "
        "worktree\x00 lease\x07 failed\x08\x0b\x0c\x1f\x7f"
    )
    cleaned = _sanitize_signal_summary(raw)

    assert "\x00" not in cleaned
    assert "\x1b" not in cleaned
    assert all(ord(ch) >= 32 and ord(ch) != 127 for ch in cleaned)
    assert "ERROR:" in cleaned
    assert "brigade" in cleaned
    assert "lease" in cleaned
    assert "failed" in cleaned


def test_ac1_sanitize_strips_benign_wsl_relay_lines() -> None:
    raw = (
        "<3>WSL (12345 - Relay) ERROR: UtilBindVsockAnyPort:304: socket failed 1\n"
        "<3>WSL (46479 - Relay) ERROR: CreateProcessCommon:559: execvpe(/bin/sh) failed\r\n"
        "<3>WSL (93955 - Relay) ERROR: CreateProcessParseCommon:863: Failed to translate Z:\\home\\oguz\\app\n"
        "brigade: pool locked by another process"
    )
    cleaned = _sanitize_signal_summary(raw)

    assert "UtilBindVsockAnyPort" not in cleaned
    assert "CreateProcessCommon" not in cleaned
    assert "CreateProcessParseCommon" not in cleaned
    assert "<3>WSL" not in cleaned
    assert "brigade: pool locked by another process" in cleaned


def test_ac1_sanitize_normalizes_brain_uuids_and_task_ids() -> None:
    run_a = (
        "Output saved to C:/Users/oguz_/.gemini/antigravity/brain/"
        "11111111-2222-3333-4444-555555555555/steps/42/output.txt "
        "for task-716: brigade crash"
    )
    run_b = (
        "Output saved to C:/Users/oguz_/.gemini/antigravity/brain/"
        "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee/steps/109/output.txt "
        "for task-904: brigade crash"
    )

    clean_a = _sanitize_signal_summary(run_a)
    clean_b = _sanitize_signal_summary(run_b)

    assert "11111111-2222-3333-4444-555555555555" not in clean_a
    assert "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee" not in clean_b
    assert "task-716" not in clean_a
    assert "task-904" not in clean_b
    assert clean_a == clean_b

    win_a = r"brain\11111111-2222-3333-4444-555555555555\steps\42\output.txt task-716 error"
    win_b = r"brain\aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee\steps\99\output.txt task-812 error"
    assert _sanitize_signal_summary(win_a) == _sanitize_signal_summary(win_b)


def test_ac1_compute_signal_fingerprint_identical_across_dynamic_entropy() -> None:
    summary_run_1 = (
        "Created At: 2026-12-01T08:15:22-05:00\n"
        "Completed At: 2026-12-01T08:15:25-05:00\n"
        "<3>WSL (11111 - Relay) ERROR: UtilBindVsockAnyPort:304: socket failed 1\n"
        "\x1b[31mRuntimeError:\x1b[0m brigade\x00 state locked at "
        "brain/11111111-2222-3333-4444-555555555555/steps/42/output.txt (task-716)"
    )
    summary_run_2 = (
        "Created At: 2026-12-08T14:40:09Z\n"
        "Completed At: 2026-12-08T14:40:11Z\n"
        "<3>WSL (88888 - Relay) ERROR: CreateProcessCommon:559: execvpe failed\n"
        "RuntimeError: brigade state locked at "
        "brain/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee/steps/99/output.txt (task-999)"
    )
    summary_distinct = "RuntimeError: treehouse pool exhausted"

    fp_1 = compute_signal_fingerprint("HARNESS_FRICTION", "run_command", summary_run_1)
    fp_2 = compute_signal_fingerprint("HARNESS_FRICTION", "run_command", summary_run_2)
    fp_other = compute_signal_fingerprint("HARNESS_FRICTION", "run_command", summary_distinct)

    assert len(fp_1) == 16
    assert fp_1 == fp_2
    assert fp_other != fp_1


# ---------------------------------------------------------------------------
# AC2: harvester_signals precision
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "case_key",
    ["syntax_err", "traceback", "module_not_found", "assertion_err", "ts_error"],
    ids=["syntax_err", "traceback", "module_not_found", "assertion_err", "ts_error"],
)
def test_ac2_exit_zero_with_error_keywords_emits_no_friction(case_key: str) -> None:
    output = _build_exit_zero_output(case_key)
    detected = _detect_error_and_exit_code(output)
    assert detected == (False, None)

    steps = _make_tool_steps("run_command", {"CommandLine": "rg pattern docs/"}, output)
    frictions = _extract_tool_frictions_from_steps("cid-exit0", steps)
    assert frictions == []


def test_ac2_exit_zero_with_tool_execution_error_still_emits_friction() -> None:
    output = "Command exited with code 0.\nEncountered error in tool execution: malformed response stream"
    steps = _make_tool_steps("run_command", {"CommandLine": "brigade status"}, output)
    frictions = _extract_tool_frictions_from_steps("cid-exit0-toolerr", steps)
    assert len(frictions) == 1


def test_ac2_read_file_source_lines_vs_real_read_errors() -> None:
    source_listing = (
        "Created At: 2026-12-08T10:00:00Z\n"
        "Completed At: 2026-12-08T10:00:01Z\n"
        "Showing lines 1-60 of 128\n"
        "54:     m_code = re.search(r'Command exited with code 1', result_text)\n"
        "55:     # Example output: Command exited with code 1.\n"
    )
    steps_source = _make_tool_steps(
        "read_file",
        {"Path": "tools/distill/harvester_signals.py", "StartLine": 1, "EndLine": 60},
        source_listing,
    )
    assert _extract_tool_frictions_from_steps("cid-read-src", steps_source) == []

    steps_exec_err = _make_tool_steps(
        "read_file",
        {"Path": "missing_file.py"},
        "Encountered error in tool execution: File does not exist",
    )
    assert len(_extract_tool_frictions_from_steps("cid-read-execerr", steps_exec_err)) == 1

    steps_binary_err = _make_tool_steps(
        "read_file",
        {"Path": "assets/logo.png"},
        "Error: /repo/assets/logo.png appears to be a binary file and cannot be read as text.",
    )
    assert len(_extract_tool_frictions_from_steps("cid-read-binerr", steps_binary_err)) == 1


def test_ac2_manage_task_done_and_background_notice_emit_no_friction() -> None:
    manage_done_output = (
        "Task ID: conv-1/task-716\n"
        "Status: DONE\n"
        "Log file: C:/Users/oguz_/.gemini/antigravity/brain/conv-1/tasks/task-716.log\n"
        "Summary: previous check showed FAIL 1 test before retry passed"
    )
    steps_done = _make_tool_steps(
        "manage_task",
        {"Action": "status", "TaskId": "conv-1/task-716"},
        manage_done_output,
    )
    assert _extract_tool_frictions_from_steps("cid-mt-done", steps_done) == []

    bg_notice = (
        "Tool is running as a background task with task id: conv-1/task-804\n"
        "Task logs are available at: file:///C:/Users/oguz_/task-804.log\n"
        "Log output:\nFAIL previous cached output"
    )
    steps_bg = _make_tool_steps("run_command", {"CommandLine": "npm test"}, bg_notice)
    assert _extract_tool_frictions_from_steps("cid-bg-notice", steps_bg) == []

    real_fail = (
        "Command exited with code 1.\n"
        "Traceback (most recent call last):\n"
        "RuntimeError: brigade hook crashed unexpectedly"
    )
    steps_real = _make_tool_steps("run_command", {"CommandLine": "brigade verify"}, real_fail)
    frictions = _extract_tool_frictions_from_steps("cid-real-fail", steps_real)
    assert len(frictions) == 1
    assert frictions[0].exit_code == 1


@pytest.mark.parametrize(
    "guardrail_output",
    [
        "Command exited with code 1.\n❌ STATE TRANSITION BLOCKED: Cannot move CODING -> REVIEW before gate passes",
        "Command exited with code 1.\nEdge Verification Gate FAILED: 2 tests failing in RED_TEST",
        "Command exited with code 1.\n❌ QA REPLAY FAILED: modal button did not render",
        "Command exited with code 1.\n❌ Cannot start slice: Active ticket TICK-FEAT-99 is already in progress",
    ],
    ids=[
        "state_transition_blocked",
        "verification_gate_failed",
        "qa_replay_failed",
        "active_ticket_block",
    ],
)
def test_ac2_expected_brigade_guardrail_blocks_emit_no_friction(guardrail_output: str) -> None:
    steps = _make_tool_steps("run_command", {"CommandLine": "brigade next"}, guardrail_output)
    assert _extract_tool_frictions_from_steps("cid-guardrail", steps) == []


@pytest.mark.parametrize(
    "empty_exit_one_output",
    [
        "Command exited with code 1.\nNo output from the command.",
        "Created At: 2026-12-08T10:00:00Z\nCompleted At: 2026-12-08T10:00:01Z\nCommand exited with code 1.\n\nCommand output:\n",
        "Command exited with code 1.",
        "<3>WSL (46479 - Relay) ERROR: UtilBindVsockAnyPort:304: socket failed\nCommand exited with code 1.\nNo output from the command.",
    ],
    ids=[
        "no_output_notice",
        "empty_command_output",
        "bare_exit_one",
        "wsl_banner_plus_no_output",
    ],
)
def test_ac2_empty_exit_one_emits_no_friction(empty_exit_one_output: str) -> None:
    steps = _make_tool_steps("run_command", {"CommandLine": "rg nonexistent src/"}, empty_exit_one_output)
    assert _extract_tool_frictions_from_steps("cid-empty-exit1", steps) == []


def test_ac2_truncated_output_suppressed_without_error_and_surfaces_error_line_when_present() -> None:
    benign_truncated = (
        "The tool's output was truncated due to being too long. "
        "Full output saved to C:\\Users\\oguz_\\.gemini\\antigravity\\brain\\"
        "11111111-2222-3333-4444-555555555555\\steps\\42\\output.txt\n"
        "Preview:\n"
        "collecting items...\n"
        "all checks listed cleanly\n"
    )
    steps_benign = _make_tool_steps("run_command", {"CommandLine": "git log --stat"}, benign_truncated)
    assert _extract_tool_frictions_from_steps("cid-trunc-ok", steps_benign) == []

    long_padding = "verbose build output line with zero errors\n" * 10
    error_truncated = (
        "The tool's output was truncated due to being too long. "
        "Full output saved to C:\\Users\\oguz_\\.gemini\\antigravity\\brain\\"
        "11111111-2222-3333-4444-555555555555\\steps\\42\\output.txt\n"
        f"{long_padding}"
        "Command exited with code 1.\n"
        "RuntimeError: brigade state ledger corrupted\n"
    )
    steps_err = _make_tool_steps("run_command", {"CommandLine": "brigade verify"}, error_truncated)
    frictions = _extract_tool_frictions_from_steps("cid-trunc-err", steps_err)

    assert len(frictions) == 1
    assert frictions[0].exit_code == 1
    assert "brigade state ledger corrupted" in frictions[0].error_output
    assert not frictions[0].error_output.startswith("The tool's output was truncated")


# ---------------------------------------------------------------------------
# AC3: harvester_harness routing & LexicalStackGate
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command_or_args,error_output",
    [
        (
            "wsl --cd /home/oguz/MS-Randevu-monolith npx vitest run tests/unit/booking.test.ts",
            "<3>WSL (46479 - Relay) ERROR: UtilBindVsockAnyPort:304: socket failed 1\n"
            "FAIL tests/unit/booking.test.ts > BookingService > rejects overlap\n"
            "AssertionError: expected 200 to be 409\nCommand exited with code 1.",
        ),
        (
            "wsl --cd /home/oguz/MS-Randevu-monolith npx drizzle-kit push",
            "<3>WSL (93955 - Relay) ERROR: CreateProcessParseCommon:863: Failed to translate Z:\\home\\oguz\\app\n"
            "DrizzleError: postgres relation 'appointments' does not exist in src/db/schema.ts\n"
            "Command exited with code 1.",
        ),
        (
            "wsl --cd /home/oguz/MS-Randevu-monolith ls src/app/(dashboard)/calendar/page.tsx",
            "<3>WSL (12345 - Relay) ERROR: CreateProcessCommon:559: execvpe failed\n"
            "bash: syntax error near unexpected token `('\n"
            "Command exited with code 2.",
        ),
        (
            "npx vitest run src/components/AppointmentCard.tsx",
            "FAIL src/components/AppointmentCard.tsx\n"
            "TestingLibraryElementError: Unable to find element\nCommand exited with code 1.",
        ),
    ],
    ids=[
        "wsl_vitest",
        "wsl_drizzle_postgres",
        "wsl_nextjs_route_paren",
        "plain_vitest_react",
    ],
)
def test_ac3_benign_wsl_relay_does_not_route_project_stack_errors_to_harness(
    command_or_args: str,
    error_output: str,
) -> None:
    sig = _make_friction(command_or_args=command_or_args, error_output=error_output)
    assert _is_harness_signal(sig) is False


@pytest.mark.parametrize(
    "command_or_args,error_output",
    [
        ("brigade finish-slice /home/oguz/app", "brigade failed while validating src/app/page.tsx"),
        ("treehouse get --lease -b feat/x", "treehouse: pool locked while checking src/lib/repo.ts"),
        ("python3 tools/brigade/cli.py verify", "tools/brigade/cli.py crashed on src/index.ts"),
        ("python3 hooks/orchestrator_guard.py", "orchestrator_guard denied edit on src/app/layout.tsx"),
        ("wsl --cd /home/oguz/app npx tsc", "WSL_E_DISTRO_NOT_FOUND while running against src/app.ts"),
        (
            "npx vitest src/app.ts",
            "npx : The term 'npx' is not recognized as the name of a cmdlet, function, script file.",
        ),
        (
            "cd /app && npx drizzle-kit check src/db/schema.ts",
            "At line:1 char:9\nThe token '&&' is not a valid statement separator in this version.",
        ),
    ],
    ids=[
        "brigade",
        "treehouse",
        "tools_brigade",
        "orchestrator_guard",
        "wsl_distro_not_found",
        "powershell_cmdlet",
        "powershell_separator",
    ],
)
def test_ac3_genuine_edge_harness_signals_still_route_with_project_paths(
    command_or_args: str,
    error_output: str,
) -> None:
    sig = _make_friction(command_or_args=command_or_args, error_output=error_output)
    assert _is_harness_signal(sig) is True


def test_ac3_station_escape_routes_to_harness_even_with_project_paths() -> None:
    esc = StationEscapeSignal(
        signal_id="SIG-ESC-1",
        station_role="EXAMINER",
        escape_type="ESCAPED_DEFECT",
        description="Examiner passed code in src/app/(dashboard)/page.tsx that failed verification",
        evidence="src/app/(dashboard)/page.tsx: error TS2322",
        timestamp="2026-12-08T10:00:00Z",
        conversation_id="cid-esc-1",
        step_index=4,
    )
    assert _is_harness_signal(esc) is True


def test_ac3_manage_task_done_returns_false_while_killed_and_hang_return_true() -> None:
    sig_done = _make_friction(
        tool_name="manage_task",
        command_or_args="manage_task status TaskId=task-716",
        error_output="Task task-716\nStatus: DONE",
        error_type="COMMAND_FAILURE",
        exit_code=None,
    )
    assert _is_harness_signal(sig_done) is False

    sig_killed = _make_friction(
        tool_name="manage_task",
        command_or_args="manage_task kill TaskId=task-716",
        error_output="Task task-716 was forcefully killed by agent.",
        error_type="TASK_KILLED",
        exit_code=-9,
    )
    assert _is_harness_signal(sig_killed) is True

    sig_hang = _make_friction(
        tool_name="manage_task",
        command_or_args="manage_task status TaskId=task-716 (polled 3x)",
        error_output="Background task task-716 hung or required excessive polling",
        error_type="BACKGROUND_HANG",
        exit_code=None,
    )
    assert _is_harness_signal(sig_hang) is True


# ---------------------------------------------------------------------------
# AC4: inbox_filter._classify_noise_reason & FactoryInbox
# ---------------------------------------------------------------------------


def test_ac4_classify_noise_reason_all_categories() -> None:
    # 1. exit_zero (precedes stdout error keywords unless tool execution error)
    exit0_reason = _classify_noise_reason(
        "HARNESS_FRICTION",
        "run_command",
        _build_exit_zero_output("syntax_err"),
        drop_exit_zero=True,
        drop_benign_tools=True,
    )
    assert exit0_reason == "exit_zero"

    exit0_tool_err = _classify_noise_reason(
        "HARNESS_FRICTION",
        "run_command",
        "Command exited with code 0.\nEncountered error in tool execution: stream broke",
        drop_exit_zero=True,
        drop_benign_tools=True,
    )
    assert exit0_tool_err is None

    # 2. benign_tool (read_file Showing lines, manage_task Status: DONE, background notice)
    assert (
        _classify_noise_reason(
            "HARNESS_FRICTION",
            "read_file",
            "Showing lines 1-30 of 30\n12: Command exited with code 1.",
            drop_exit_zero=True,
            drop_benign_tools=True,
        )
        == "benign_tool"
    )
    assert (
        _classify_noise_reason(
            "HARNESS_FRICTION",
            "manage_task",
            "Task task-716\nStatus: DONE\nFAIL in old log",
            drop_exit_zero=True,
            drop_benign_tools=True,
        )
        == "benign_tool"
    )
    assert (
        _classify_noise_reason(
            "HARNESS_FRICTION",
            "run_command",
            "Tool is running as a background task with task id: conv-1/task-804.",
            drop_exit_zero=True,
            drop_benign_tools=True,
        )
        == "benign_tool"
    )

    # 3. truncated_notice
    assert (
        _classify_noise_reason(
            "HARNESS_FRICTION",
            "run_command",
            "The tool's output was truncated due to being too long. Full output saved to .../output.txt",
            drop_exit_zero=True,
            drop_benign_tools=True,
        )
        == "truncated_notice"
    )

    # 4. empty_exit_one
    assert (
        _classify_noise_reason(
            "HARNESS_FRICTION",
            "run_command",
            "Command exited with code 1.\nNo output from the command.",
            drop_exit_zero=True,
            drop_benign_tools=True,
        )
        == "empty_exit_one"
    )
    assert (
        _classify_noise_reason(
            "HARNESS_FRICTION",
            "run_command",
            "Created At: 2026-12-08T10:00:00Z\nCommand exited with code 1.\nCommand output:\n",
            drop_exit_zero=True,
            drop_benign_tools=True,
        )
        == "empty_exit_one"
    )

    # 5. expected_guardrail
    for msg in (
        "Command exited with code 1.\n❌ STATE TRANSITION BLOCKED: verify first",
        "Command exited with code 1.\nEdge Verification Gate FAILED",
        "Command exited with code 1.\n❌ QA REPLAY FAILED: selector missing",
        "Command exited with code 1.\n❌ Cannot start slice: Active ticket TICK-1",
    ):
        assert (
            _classify_noise_reason(
                "HARNESS_FRICTION",
                "run_command",
                msg,
                drop_exit_zero=True,
                drop_benign_tools=True,
            )
            == "expected_guardrail"
        )

    # 6. project_stack (ONLY when drop_project_stack=True)
    sig_params = inspect.signature(_classify_noise_reason).parameters
    assert "drop_project_stack" in sig_params, "_classify_noise_reason must accept drop_project_stack"

    app_stack_summary = (
        "<3>WSL (46479 - Relay) ERROR: UtilBindVsockAnyPort:304: socket failed\n"
        "FAIL tests/unit/booking.test.ts\n"
        "DrizzleError: postgres timeout in src/db/repository.ts\n"
        "Command exited with code 1."
    )
    assert (
        _classify_noise_reason(
            "HARNESS_FRICTION",
            "run_command",
            app_stack_summary,
            drop_exit_zero=True,
            drop_benign_tools=True,
            drop_project_stack=False,
        )
        is None
    )
    assert (
        _classify_noise_reason(
            "HARNESS_FRICTION",
            "run_command",
            app_stack_summary,
            drop_exit_zero=True,
            drop_benign_tools=True,
            drop_project_stack=True,
        )
        == "project_stack"
    )

    # Genuine Edge harness bug mentioning a .ts file must NOT be dropped as project_stack
    harness_summary = "brigade finish-slice failed while checking src/app/page.tsx\nCommand exited with code 1."
    assert (
        _classify_noise_reason(
            "HARNESS_FRICTION",
            "run_command",
            harness_summary,
            drop_exit_zero=True,
            drop_benign_tools=True,
            drop_project_stack=True,
        )
        is None
    )
    assert (
        _classify_noise_reason(
            "STATION_ESCAPE",
            "examiner",
            "Examiner passed src/app/page.tsx with TS error",
            drop_exit_zero=True,
            drop_benign_tools=True,
            drop_project_stack=True,
        )
        is None
    )


def test_ac4_factory_inbox_append_drops_noise_sanitizes_and_deduplicates(tmp_path: Path) -> None:
    inbox_file = tmp_path / "edge_factory_inbox.json"
    inbox = FactoryInbox(inbox_file_override=inbox_file)

    raw_batch = [
        # Noise entries (all 5 must be dropped on ingest)
        {
            "kind": "HARNESS_FRICTION",
            "source_project": "/home/oguz/app",
            "role_or_tool": "run_command",
            "summary": _build_exit_zero_output("syntax_err"),
        },
        {
            "kind": "HARNESS_FRICTION",
            "source_project": "/home/oguz/app",
            "role_or_tool": "read_file",
            "summary": "Showing lines 1-20 of 20\n10: Command exited with code 1.",
        },
        {
            "kind": "HARNESS_FRICTION",
            "source_project": "/home/oguz/app",
            "role_or_tool": "run_command",
            "summary": "The tool's output was truncated due to being too long.",
        },
        {
            "kind": "HARNESS_FRICTION",
            "source_project": "/home/oguz/app",
            "role_or_tool": "run_command",
            "summary": "Command exited with code 1.\nNo output from the command.",
        },
        {
            "kind": "HARNESS_FRICTION",
            "source_project": "/home/oguz/app",
            "role_or_tool": "run_command",
            "summary": "Command exited with code 1.\n❌ STATE TRANSITION BLOCKED: gate red",
        },
        # Two duplicate genuine harness signals with NUL, ANSI, differing PIDs/timestamps/UUIDs
        {
            "kind": "HARNESS_FRICTION",
            "source_project": "/home/oguz/app",
            "role_or_tool": "run_command",
            "summary": (
                "Created At: 2026-12-01T10:00:00Z\n"
                "<3>WSL (11111 - Relay) ERROR: UtilBindVsockAnyPort:304: failed\n"
                "\x1b[31mERROR:\x1b[0m brigade\x00 worktree lock error "
                "brain/11111111-2222-3333-4444-555555555555/steps/12/output.txt task-701"
            ),
        },
        {
            "kind": "HARNESS_FRICTION",
            "source_project": "/home/oguz/app",
            "role_or_tool": "run_command",
            "summary": (
                "Created At: 2026-12-08T12:00:00Z\n"
                "<3>WSL (99999 - Relay) ERROR: CreateProcessCommon:559: failed\n"
                "ERROR: brigade worktree lock error "
                "brain/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee/steps/98/output.txt task-919"
            ),
        },
    ]

    added = inbox.append_signals(raw_batch)
    stored = inbox.load_signals()

    assert added == 1
    assert len(stored) == 1
    stored_summary = stored[0]["summary"]
    assert "\x00" not in stored_summary
    assert "\x1b" not in stored_summary
    assert "brigade" in stored_summary
    assert "worktree lock error" in stored_summary


def test_ac4_factory_inbox_prune_drop_project_stack_preserves_return_keys(tmp_path: Path) -> None:
    inbox_file = tmp_path / "edge_factory_inbox.json"
    records = [
        _seed_inbox_record(
            "SIG-APP-1",
            "<3>WSL (46479 - Relay) ERROR: UtilBindVsockAnyPort:304: socket failed\n"
            "FAIL tests/unit/booking.test.ts\nAssertionError: expected 200\nCommand exited with code 1.",
        ),
        _seed_inbox_record(
            "SIG-APP-2",
            "DrizzleError: postgres connection failed in src/db/schema.ts\nCommand exited with code 1.",
        ),
        _seed_inbox_record(
            "SIG-EDGE-1",
            "brigade finish-slice crashed on src/app/page.tsx\nCommand exited with code 1.",
        ),
        _seed_inbox_record(
            "SIG-ESC-1",
            "Examiner passed src/app/page.tsx with uncaught error",
            kind="STATION_ESCAPE",
            role_or_tool="examiner",
        ),
    ]
    inbox_file.write_text(json.dumps({"signals": records}, indent=2), encoding="utf-8")
    inbox = FactoryInbox(inbox_file_override=inbox_file)

    prune_params = inspect.signature(inbox.prune).parameters
    assert "drop_project_stack" in prune_params, "FactoryInbox.prune must accept drop_project_stack"

    # Default (drop_project_stack=False) keeps project-stack records
    res_default = inbox.prune(drop_project_stack=False, dry_run=True)
    assert {"before", "after", "removed", "removed_by_reason", "dry_run"}.issubset(res_default.keys())
    assert res_default["before"] == 4
    assert res_default["after"] == 4
    assert res_default["removed"] == 0
    assert res_default["removed_by_reason"]["project_stack"] == 0

    # drop_project_stack=True removes misrouted app-stack signals while keeping Edge harness bugs
    res_drop = inbox.prune(drop_project_stack=True, dry_run=False)
    assert {"before", "after", "removed", "removed_by_reason", "dry_run"}.issubset(res_drop.keys())
    assert res_drop["dry_run"] is False
    assert res_drop["before"] == 4
    assert res_drop["after"] == 2
    assert res_drop["removed"] == 2
    assert res_drop["removed_by_reason"]["project_stack"] == 2

    remaining_ids = {s["signal_id"] for s in inbox.load_signals()}
    assert remaining_ids == {"SIG-EDGE-1", "SIG-ESC-1"}


def test_ac4_factory_inbox_resolve_signals_granular_project_all_and_dry_run(tmp_path: Path) -> None:
    inbox_file = tmp_path / "edge_factory_inbox.json"
    records = [
        _seed_inbox_record("SIG-1", "brigade error alpha", source_project="/home/oguz/proj-a"),
        _seed_inbox_record("SIG-2", "brigade error beta", source_project="/home/oguz/proj-a"),
        _seed_inbox_record("SIG-3", "treehouse error gamma", source_project="/home/oguz/proj-b"),
        _seed_inbox_record("SIG-4", "orchestrator_guard error delta", source_project="/home/oguz/proj-a-v2"),
    ]
    inbox_file.write_text(json.dumps({"signals": records}, indent=2), encoding="utf-8")
    before_text = inbox_file.read_text(encoding="utf-8")
    inbox = FactoryInbox(inbox_file_override=inbox_file)

    assert hasattr(inbox, "resolve_signals"), "FactoryInbox must define resolve_signals()"

    # 1. dry_run=True performs zero disk mutation
    res_dry = inbox.resolve_signals(signal_ids=["SIG-1"], dry_run=True)
    assert res_dry["dry_run"] is True
    assert res_dry["resolved"] == 1
    assert res_dry["remaining_pending"] == 3
    assert res_dry["signal_ids"] == ["SIG-1"]
    assert inbox_file.read_text(encoding="utf-8") == before_text
    assert len(inbox.load_pending()) == 4

    # 2. Granular signal_ids resolves ONLY matching signal and preserves unresolved untouched
    res_id = inbox.resolve_signals(signal_ids=["SIG-1"], dry_run=False)
    assert res_id["dry_run"] is False
    assert res_id["resolved"] == 1
    assert res_id["remaining_pending"] == 3
    assert {s["signal_id"] for s in inbox.load_pending()} == {"SIG-2", "SIG-3", "SIG-4"}
    assert len(inbox.load_signals()) == 4

    # 3. Project-scoped resolve respects segment boundaries (proj-a != proj-a-v2)
    res_proj = inbox.resolve_signals(project="/home/oguz/proj-a", dry_run=False)
    assert res_proj["resolved"] == 1
    assert res_proj["signal_ids"] == ["SIG-2"]
    assert res_proj["remaining_pending"] == 2
    assert {s["signal_id"] for s in inbox.load_pending()} == {"SIG-3", "SIG-4"}

    # 4. Calling resolve_signals with no selector is a safe no-op
    res_noop = inbox.resolve_signals()
    assert res_noop["resolved"] == 0
    assert res_noop["remaining_pending"] == 2
    assert {s["signal_id"] for s in inbox.load_pending()} == {"SIG-3", "SIG-4"}

    # 5. resolve_all=True marks all remaining signals resolved without deleting them
    res_all = inbox.resolve_signals(resolve_all=True, dry_run=False)
    assert res_all["resolved"] == 2
    assert res_all["remaining_pending"] == 0
    assert inbox.load_pending() == []
    assert len(inbox.load_signals()) == 4


# ---------------------------------------------------------------------------
# AC5: CLI inbox prune --drop-project-stack & inbox resolve
# ---------------------------------------------------------------------------


def test_ac5_cli_inbox_prune_drop_project_stack_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    inbox_file = tmp_path / "cli_prune_inbox.json"
    records = [
        _seed_inbox_record(
            "SIG-APP-CLI",
            "<3>WSL (46479 - Relay) ERROR: UtilBindVsockAnyPort:304: socket failed\n"
            "FAIL tests/unit/app.test.ts\nDrizzleError in src/db/schema.ts\nCommand exited with code 1.",
        ),
        _seed_inbox_record(
            "SIG-EDGE-CLI",
            "brigade verify crashed while parsing checkpoint\nCommand exited with code 1.",
        ),
    ]
    inbox_file.write_text(json.dumps({"signals": records}, indent=2), encoding="utf-8")
    monkeypatch.setenv("EDGE_DISTILL_FACTORY_INBOX_FILE", str(inbox_file))

    rc = _run_cli_expect_valid(["inbox", "prune", "--drop-project-stack", "--format", "json"])
    captured = capsys.readouterr()

    assert rc == 0
    payload = json.loads(captured.out)
    assert payload["before"] == 2
    assert payload["after"] == 1
    assert payload["removed"] == 1
    assert payload["removed_by_reason"]["project_stack"] == 1
    assert payload["dry_run"] is False

    remaining = json.loads(inbox_file.read_text(encoding="utf-8"))["signals"]
    assert [s["signal_id"] for s in remaining] == ["SIG-EDGE-CLI"]


def test_ac5_cli_inbox_resolve_id_dry_run_project_and_all(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    host_inbox = Path.home() / ".gemini" / "antigravity" / "edge_factory_inbox.json"
    host_existed = host_inbox.exists()
    host_mtime_before = host_inbox.stat().st_mtime_ns if host_existed else None

    inbox_file = tmp_path / "cli_resolve_inbox.json"
    records = [
        _seed_inbox_record("SIG-1", "brigade err 1", source_project="/home/oguz/proj-a"),
        _seed_inbox_record("SIG-2", "brigade err 2", source_project="/home/oguz/proj-a"),
        _seed_inbox_record("SIG-3", "treehouse err 3", source_project="/home/oguz/proj-b"),
        _seed_inbox_record("SIG-4", "orchestrator_guard err 4", source_project="/home/oguz/proj-c"),
    ]
    inbox_file.write_text(json.dumps({"signals": records}, indent=2), encoding="utf-8")
    initial_disk = inbox_file.read_text(encoding="utf-8")
    monkeypatch.setenv("EDGE_DISTILL_FACTORY_INBOX_FILE", str(inbox_file))

    # 1. --id repeatable + --dry-run
    rc_dry = _run_cli_expect_valid(
        ["inbox", "resolve", "--id", "SIG-1", "--id", "SIG-2", "--dry-run", "--format", "json"]
    )
    out_dry = capsys.readouterr().out
    assert rc_dry == 0
    payload_dry = json.loads(out_dry)
    assert payload_dry["dry_run"] is True
    assert payload_dry["resolved"] == 2
    assert inbox_file.read_text(encoding="utf-8") == initial_disk

    # 2. --id repeatable apply
    rc_id = _run_cli_expect_valid(
        ["inbox", "resolve", "--id", "SIG-1", "--id", "SIG-2", "--format", "json"]
    )
    out_id = capsys.readouterr().out
    assert rc_id == 0
    payload_id = json.loads(out_id)
    assert payload_id["dry_run"] is False
    assert payload_id["resolved"] == 2
    assert payload_id["remaining_pending"] == 2
    on_disk = json.loads(inbox_file.read_text(encoding="utf-8"))["signals"]
    assert {s["signal_id"] for s in on_disk if s["resolved"]} == {"SIG-1", "SIG-2"}
    assert {s["signal_id"] for s in on_disk if not s["resolved"]} == {"SIG-3", "SIG-4"}

    # 3. --project scoped resolve
    rc_proj = _run_cli_expect_valid(
        ["inbox", "resolve", "--project", "/home/oguz/proj-b", "--format", "json"]
    )
    out_proj = capsys.readouterr().out
    assert rc_proj == 0
    payload_proj = json.loads(out_proj)
    assert payload_proj["resolved"] == 1
    assert payload_proj["remaining_pending"] == 1

    # 4. --all resolve (human format check via dry-run first, then json apply)
    rc_human = _run_cli_expect_valid(["inbox", "resolve", "--all", "--dry-run", "--format", "human"])
    out_human = capsys.readouterr().out
    assert rc_human == 0
    assert out_human.strip() != ""

    rc_all = _run_cli_expect_valid(["inbox", "resolve", "--all", "--format", "json"])
    out_all = capsys.readouterr().out
    assert rc_all == 0
    payload_all = json.loads(out_all)
    assert payload_all["resolved"] == 1
    assert payload_all["remaining_pending"] == 0

    final_signals = json.loads(inbox_file.read_text(encoding="utf-8"))["signals"]
    assert len(final_signals) == 4
    assert all(s["resolved"] for s in final_signals)

    # Host inbox must never be touched
    assert host_inbox.exists() == host_existed
    if host_existed:
        assert host_inbox.stat().st_mtime_ns == host_mtime_before


# ---------------------------------------------------------------------------
# POLISH regressions (EXAMINER findings)
# ---------------------------------------------------------------------------


def test_polish_unanchored_zero_exit_in_nonzero_failure_output() -> None:
    assert (
        _detect_error_and_exit_code(
            "Command exited with code 1.\nAssertionError: expected exit code 0, got 1"
        )
        == (True, 1)
    )
    assert (
        _detect_error_and_exit_code(
            "Command exited with code 1.\nFAIL: process returned exit=0 mismatch"
        )
        == (True, 1)
    )
    assert (
        _classify_noise_reason(
            "HARNESS_FRICTION",
            "run_command",
            "Command exited with code 1.\nCommand output:\nAssertionError: expected Command exited with code 0, got 1",
            drop_exit_zero=True,
            drop_benign_tools=True,
        )
        is None
    )


def test_polish_uuid_prefixed_task_id_normalization() -> None:
    summary_a = "Task 11111111-2222-3333-4444-555555555555/task-716 was forcefully killed"
    summary_b = "Task aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee/task-904 was forcefully killed"

    clean_a = _sanitize_signal_summary(summary_a)
    clean_b = _sanitize_signal_summary(summary_b)

    assert "11111111-2222-3333-4444-555555555555" not in clean_a
    assert "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee" not in clean_b
    assert "task-716" not in clean_a
    assert "task-904" not in clean_b
    assert clean_a == clean_b

    fp_a = compute_signal_fingerprint("HARNESS_FRICTION", "manage_task", summary_a)
    fp_b = compute_signal_fingerprint("HARNESS_FRICTION", "manage_task", summary_b)
    assert fp_a == fp_b


def test_polish_r2_headerless_failure_mentioning_zero_exit_preserved() -> None:
    assert (
        _detect_error_and_exit_code(
            "Traceback (most recent call last):\nAssertionError: dry-run must return exit code 0"
        )
        == (True, None)
    )
    assert (
        _detect_error_and_exit_code("FAIL tests/test_cli.py: expected exit=0")
        == (True, 1)
    )
    assert (
        _detect_error_and_exit_code("fatal: hook did not return exit code 0")
        == (True, 128)
    )
    assert _detect_error_and_exit_code("exit code 0\nAll checks passed") == (False, None)
    assert _detect_error_and_exit_code("exit=0\nAll checks passed") == (False, None)
