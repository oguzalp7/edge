"""Path resolution, atomic JSON writes, and watermark state manager for edge-distill."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Optional, Tuple

from tools.distill.models import DistillWatermarkState

TIMESTAMP_LINE_PATTERN = re.compile(r"^(?:Created|Completed)\s+At:\s*.*$", re.MULTILINE | re.IGNORECASE)
ISO8601_TIMESTAMP_PATTERN = re.compile(r"\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})\b")
WSL_RELAY_PID_PATTERN = re.compile(r"WSL\s*\(\s*\d+\s*-\s*Relay\s*\)", re.IGNORECASE)
EPHEMERAL_PATH_PATTERN = re.compile(
    r'''(?:/tmp/|/var/folders/|[A-Za-z]:[\\/]Users[\\/][^\\/]+[\\/]AppData[\\/]Local[\\/]Temp[\\/])[^\s"'`:;]+''',
    re.IGNORECASE,
)
EPHEMERAL_TEST_DIR_PATTERN = re.compile(
    r"(?:^|[\\/])(?:pytest-[^\\/]+|test_[^\\/]+|unittest|tmp[^\\/]*|temp[^\\/]*)(?:[\\/]|$)"
    r"|(?:^|[\\/])(?:tmp|var[\\/]folders|AppData[\\/]Local[\\/]Temp)(?:[\\/]|$)",
    re.IGNORECASE,
)
ANSI_CSI_PATTERN = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
CONTROL_CHAR_PATTERN = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
BENIGN_WSL_RELAY_BANNER_RE = re.compile(
    r"(?:"
    r"<3>WSL[ \t]*\([ \t]*\d+[ \t]*-[ \t]*Relay[ \t]*\)[ \t]*ERROR:[ \t]*"
    r"(?:UtilBindVsockAnyPort|CreateProcessCommon|CreateProcessParseCommon):\d+:[^\r\n]*"
    r"|(?:<3>)?WSL[ \t]*\([ \t]*\d+[ \t]*-[ \t]*Relay[ \t]*\)[ \t]*ERROR:[ \t]*CreateProcessParseCommon[^\r\n]*"
    r")",
    re.IGNORECASE,
)
BRAIN_STEP_PATH_PATTERN = re.compile(
    r"(brain[\\/])[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"([\\/](?:\.system_generated[\\/])?steps[\\/])\d+([\\/]output\.txt)",
    re.IGNORECASE,
)
BRAIN_UUID_PATTERN = re.compile(
    r"(brain[\\/])[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)
TASK_ID_PATTERN = re.compile(
    r"(?:\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}[\\/])?\btask-\d+\b",
    re.IGNORECASE,
)
_ANCHORED_ZERO_EXIT_RE = re.compile(r"(?m)^\s*Command exited with code\s+0\b")
_ANCHORED_NONZERO_EXIT_RE = re.compile(r"(?m)^\s*Command exited with code\s+([1-9]\d*)\b")
_EMPTY_EXIT_ONE_LINE_RE = re.compile(
    r"^(?:(?:Created|Completed)\s+At:.*|Command exited with code\s+1\.?|No output from the command\.?|Command output:)\s*$",
    re.IGNORECASE,
)
_MANAGE_TASK_DONE_RE = re.compile(r"(?m)^\s*Status:\s*DONE\b", re.IGNORECASE)
_TOOL_EXEC_ERROR_MARKER = "Encountered error in tool execution"
_BACKGROUND_NOTICE_MARKER = "Tool is running as a background task with task id:"
_TRUNCATED_NOTICE_MARKER = "The tool's output was truncated"
_MANAGE_TASK_FAILURE_MARKERS: Tuple[str, ...] = (
    _TOOL_EXEC_ERROR_MARKER,
    "was forcefully killed",
    "hung or required excessive polling",
    "Status: FAILED",
    "Status: ERROR",
)
EXPECTED_GUARDRAIL_MARKERS: Tuple[str, ...] = (
    "STATE TRANSITION BLOCKED",
    "Edge Verification Gate FAILED",
    "QA REPLAY FAILED",
    "Cannot start slice: Active ticket",
)
EDGE_HARNESS_ANCHORS: Tuple[str, ...] = (
    "brigade",
    "treehouse",
    "orchestrator_guard",
    "cli_guard",
    "swarm_guard",
    "tools/distill",
    "tools/brigade",
    "tools/gate",
    "tools/tracker",
    "tools/drift",
    "tools/ship",
    "tasks-axi",
    "frontier-axi",
    "gh-axi",
    "chrome-devtools-axi",
    "lavish-axi",
    "aborted in state",
    "examiner review: pass",
    "wsl_e_distro_not_found",
    "is not recognized as the name of a cmdlet",
    "not a valid statement separator",
    "station_escape",
    "was forcefully killed",
    "hung or required excessive polling",
    "task_killed",
    "background_hang",
)


def _strip_control_and_ansi(text: str) -> str:
    """Strip ANSI CSI escapes and non-printable control chars while keeping newlines."""
    if not text:
        return ""
    return CONTROL_CHAR_PATTERN.sub("", ANSI_CSI_PATTERN.sub("", text))


def _strip_benign_wsl_relay_lines(text: str) -> str:
    """Strip benign <3>WSL Relay banners while preserving genuine non-benign errors."""
    if not text:
        return ""
    return BENIGN_WSL_RELAY_BANNER_RE.sub("", text)


def _normalize_dynamic_tokens(text: str) -> str:
    """Normalize timestamps, WSL PIDs, ephemeral temp paths, brain UUIDs, and task IDs."""
    text = TIMESTAMP_LINE_PATTERN.sub("", text)
    text = ISO8601_TIMESTAMP_PATTERN.sub("<TIMESTAMP>", text)
    text = WSL_RELAY_PID_PATTERN.sub("WSL (<PID> - Relay)", text)
    text = EPHEMERAL_PATH_PATTERN.sub("<TMP_PATH>", text)
    text = BRAIN_STEP_PATH_PATTERN.sub(r"\1<BRAIN_UUID>\2<STEP>\3", text)
    text = BRAIN_UUID_PATTERN.sub(r"\1<BRAIN_UUID>", text)
    return TASK_ID_PATTERN.sub("task-<ID>", text)


def _sanitize_signal_summary(summary: str) -> str:
    if not summary:
        return ""
    text = _strip_control_and_ansi(summary)
    text = _strip_benign_wsl_relay_lines(text)
    text = _normalize_dynamic_tokens(text)
    return " ".join(text.split())


def _is_anchored_zero_exit(text: str) -> bool:
    """Return True when a line-anchored exit-0 header precedes any non-zero exit header."""
    m_zero = _ANCHORED_ZERO_EXIT_RE.search(text)
    if not m_zero:
        return False
    m_nonzero = _ANCHORED_NONZERO_EXIT_RE.search(text)
    return m_nonzero is None or m_zero.start() < m_nonzero.start()


def _is_empty_exit_one(text: str) -> bool:
    """Return True when output only contains exit-1 boilerplate and benign WSL banners."""
    if not text or not re.search(r"Command exited with code\s+1\b", text):
        return False
    if _TOOL_EXEC_ERROR_MARKER in text:
        return False
    cleaned = _strip_benign_wsl_relay_lines(_strip_control_and_ansi(text))
    residual = [
        ln.strip()
        for ln in cleaned.splitlines()
        if ln.strip() and not _EMPTY_EXIT_ONE_LINE_RE.match(ln.strip())
    ]
    return len(residual) == 0


def _is_benign_manage_task_status(text: str) -> bool:
    """Return True when manage_task reports Status: DONE without failure markers."""
    if not text or not _MANAGE_TASK_DONE_RE.search(text):
        return False
    return not any(marker in text for marker in _MANAGE_TASK_FAILURE_MARKERS)


def has_edge_harness_anchor(text: str) -> bool:
    """Return True if text contains an explicit Edge harness anchor."""
    if not text:
        return False
    lowered = text.replace("\\", "/").lower()
    return any(anchor in lowered for anchor in EDGE_HARNESS_ANCHORS)


def _is_ephemeral_test_path(path_str: str) -> bool:
    if not path_str:
        return False
    return bool(EPHEMERAL_TEST_DIR_PATTERN.search(str(path_str).replace("\\", "/")))


def _resolve_agent_rubric_path(root: Path, role: str) -> Path:
    clean_role = role.strip().lower()
    hyphen_path = root / "agents" / f"{clean_role.replace('_', '-')}.md"
    if hyphen_path.is_file():
        return hyphen_path
    underscore_path = root / "agents" / f"{clean_role.replace('-', '_')}.md"
    return underscore_path if underscore_path.is_file() else hyphen_path


def _default_state_path() -> Path:
    env_path = os.environ.get("EDGE_DISTILL_STATE_FILE")
    return Path(env_path).resolve() if env_path else (Path.home() / ".gemini" / "antigravity" / "edge_distill_state.json").resolve()


def _default_factory_inbox_path() -> Path:
    env_path = os.environ.get("EDGE_DISTILL_FACTORY_INBOX_FILE")
    return Path(env_path).resolve() if env_path else (Path.home() / ".gemini" / "antigravity" / "edge_factory_inbox.json").resolve()


def _default_candidates_path() -> Path:
    env_path = os.environ.get("EDGE_DISTILL_CANDIDATES_FILE")
    return Path(env_path).resolve() if env_path else (Path.home() / ".gemini" / "antigravity" / "edge_distill_candidates.json").resolve()


def _save_json_atomic(target_path: Path, data: Any) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_fd, tmp_path = tempfile.mkstemp(dir=target_path.parent, prefix="atomic_", suffix=".tmp")
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp_path, target_path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except Exception:
                pass


class DistillStateManager:
    """Manages atomic watermark state across harvest runs."""

    def __init__(self, state_file_override: Optional[Path] = None):
        self.state_file = Path(state_file_override).resolve() if state_file_override else _default_state_path()

    def load_state(self) -> DistillWatermarkState:
        if not self.state_file.exists():
            return DistillWatermarkState()
        try:
            return DistillWatermarkState.from_dict(json.loads(self.state_file.read_text(encoding="utf-8")))
        except Exception:
            return DistillWatermarkState()

    def save_state(self, state: DistillWatermarkState) -> None:
        _save_json_atomic(self.state_file, state.to_dict())

    def mark_session_processed(self, session_id: str, project_path: Optional[str] = None, mode: str = "project") -> None:
        state = self.load_state()
        if session_id not in state.processed_sessions:
            state.processed_sessions.append(session_id)
        if mode == "factory":
            if session_id not in state.factory_processed_sessions:
                state.factory_processed_sessions.append(session_id)
        elif project_path:
            p_sessions = state.project_sessions.setdefault(str(project_path), [])
            if session_id not in p_sessions:
                p_sessions.append(session_id)
        state.last_harvested_at = datetime.now(timezone.utc).isoformat()
        state.metrics["total_harvested"] = len(state.processed_sessions)
        self.save_state(state)

    def is_session_processed(self, session_id: str, project_path: Optional[str] = None, mode: str = "all") -> bool:
        state = self.load_state()
        if mode == "factory":
            return session_id in state.factory_processed_sessions
        if mode == "project" and project_path and str(project_path) in state.project_sessions:
            return session_id in state.project_sessions[str(project_path)]
        return session_id in state.processed_sessions
