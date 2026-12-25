"""Role-scoped Brigade CLI ownership guard for run_command invocations (stdlib-only)."""

import re
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

from tools.brigade.guard.role_detection import normalize_role

_BRIGADE_BINS = frozenset({"brigade", "brigade.cmd", "brigade.exe", "brigade.bat"})
_SHELL_BINS = frozenset({"bash", "sh", "zsh", "dash", "bash.exe", "sh.exe"})
_WSL_VALUE_FLAGS = frozenset({"-d", "--distribution", "--cd", "-u", "--user", "--shell-type"})
_WSL_STOP_FLAGS = frozenset({"--", "-e", "--exec"})
_UV_VALUE_FLAGS = frozenset({"--with", "--python", "--directory", "--project", "--from", "--index-url"})
_UV_STOP_FLAGS = frozenset({"--"})

_EXAMINER_ALLOWED = frozenset({
    "seal-review", "add-finding", "clear-findings", "status", "ticket", "advance", "graph", "stations", "help",
})
_WORKER_ALLOWED = frozenset({"advance", "status", "ticket", "escalate", "graph", "stations", "help"})
_WORKER_EXTRA_ALLOWED: Dict[str, FrozenSet[str]] = {
    "QA_ENGINEER": frozenset({"qa-inspect", "triage-e2e", "add-finding", "clear-findings"}),
    "SURGEON": frozenset({"seal-refactor"}),
}
_PLANNING_ALLOWED = frozenset({"status", "ticket", "escalate", "prototype", "critique-spec", "triage-e2e", "graph", "stations", "help"})
_PLANNING_ROLES = frozenset({"SPEC_WRITER", "RESEARCHER", "SPEC_CRITIC"})
_WORKER_ROLES = frozenset({"SEAM_ARCHITECT", "CODER", "SURGEON", "QA_ENGINEER"})
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")


def _basename_lower(token: str) -> str:
    norm = token.replace("\\", "/").rstrip("/")
    return norm.rsplit("/", 1)[-1].lower()


def _consume_quoted_char(cmd: str, idx: int, quote: str, buf: List[str]) -> Tuple[int, Optional[str]]:
    ch = cmd[idx]
    buf.append(ch)
    if ch == "\\" and quote == '"' and idx + 1 < len(cmd):
        buf.append(cmd[idx + 1])
        return idx + 2, quote
    return idx + 1, (None if ch == quote else quote)


def _operator_step(cmd: str, idx: int) -> int:
    if cmd[idx : idx + 2] in ("&&", "||"):
        return 2
    if cmd[idx] in (";", "|", "\n", "\r"):
        return 1
    return 0


def _split_unquoted_segments(cmd: str) -> List[str]:
    segments: List[str] = []
    buf: List[str] = []
    quote: Optional[str] = None
    idx = 0
    while idx < len(cmd):
        if quote is not None:
            idx, quote = _consume_quoted_char(cmd, idx, quote, buf)
            continue
        step = _operator_step(cmd, idx)
        if step:
            if buf:
                segments.append("".join(buf).strip())
                buf.clear()
            idx += step
            continue
        ch = cmd[idx]
        if ch in ("'", '"'):
            quote = ch
        buf.append(ch)
        idx += 1
    if buf:
        segments.append("".join(buf).strip())
    return [s for s in segments if s]


def _read_quoted_token(segment: str, idx: int, quote: str) -> Tuple[str, int]:
    out: List[str] = []
    idx += 1
    while idx < len(segment):
        ch = segment[idx]
        if ch == "\\" and quote == '"' and idx + 1 < len(segment):
            out.append(segment[idx + 1])
            idx += 2
            continue
        if ch == quote:
            return "".join(out), idx + 1
        out.append(ch)
        idx += 1
    return "".join(out), idx


def _tokenize_segment(segment: str) -> List[str]:
    tokens: List[str] = []
    cur: List[str] = []
    idx = 0
    while idx < len(segment):
        ch = segment[idx]
        if ch.isspace():
            if cur:
                tokens.append("".join(cur))
                cur.clear()
            idx += 1
            continue
        if ch in ("'", '"'):
            part, idx = _read_quoted_token(segment, idx, ch)
            cur.append(part)
            continue
        cur.append(ch)
        idx += 1
    if cur:
        tokens.append("".join(cur))
    return tokens


def _strip_env_prefixes(tokens: List[str]) -> List[str]:
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if tok in ("env", "command") or _ENV_ASSIGN_RE.match(tok):
            idx += 1
            continue
        break
    return tokens[idx:]


def _skip_wrapper_flags(
    tokens: List[str],
    start: int,
    value_flags: FrozenSet[str],
    stop_flags: FrozenSet[str] = _UV_STOP_FLAGS,
) -> int:
    idx = start
    while idx < len(tokens):
        tok = tokens[idx]
        if tok in stop_flags:
            return idx + 1
        if tok in value_flags:
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        break
    return idx


def _unwrap_command_wrappers(tokens: List[str]) -> List[str]:
    cur = list(tokens)
    while cur:
        cur = _strip_env_prefixes(cur)
        if not cur:
            break
        exe = _basename_lower(cur[0])
        if exe in ("wsl", "wsl.exe"):
            cur = cur[_skip_wrapper_flags(cur, 1, _WSL_VALUE_FLAGS, _WSL_STOP_FLAGS):]
            continue
        if exe in ("uv", "uv.exe") and len(cur) > 1 and cur[1] == "run":
            cur = cur[_skip_wrapper_flags(cur, 2, _UV_VALUE_FLAGS, _UV_STOP_FLAGS):]
            continue
        break
    return cur


def _extract_shell_c_script(tokens: List[str]) -> Optional[str]:
    if not tokens or _basename_lower(tokens[0]) not in _SHELL_BINS:
        return None
    idx = 1
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "--":
            return None
        if tok.startswith("-") and "c" in tok[1:]:
            return tokens[idx + 1] if idx + 1 < len(tokens) else None
        if not tok.startswith("-"):
            return None
        idx += 1
    return None


def _first_non_flag(tokens: List[str], start: int) -> Optional[str]:
    for tok in tokens[start:]:
        if not tok.startswith("-"):
            return tok.strip().lower()
    return None


def _extract_python_brigade_subcmd(tokens: List[str]) -> Optional[str]:
    idx = 1
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "-c":
            return None
        if tok == "-m":
            mod = tokens[idx + 1] if idx + 1 < len(tokens) else ""
            return _first_non_flag(tokens, idx + 2) if mod == "tools.brigade.cli" else None
        if tok.startswith("-"):
            idx += 1
            continue
        norm = tok.replace("\\", "/").lower()
        return _first_non_flag(tokens, idx + 1) if norm.endswith("tools/brigade/cli.py") else None
    return None


def _is_python_exe(exe: str) -> bool:
    return exe in ("python", "python3", "py", "python.exe", "python3.exe", "py.exe") or exe.startswith("python3.")


def _extract_brigade_subcommands(cmd: str, depth: int = 0) -> List[str]:
    if depth > 4 or not cmd.strip():
        return []
    found: List[str] = []
    for segment in _split_unquoted_segments(cmd):
        tokens = _unwrap_command_wrappers(_tokenize_segment(segment))
        if not tokens:
            continue
        inner = _extract_shell_c_script(tokens)
        if inner is not None:
            found.extend(_extract_brigade_subcommands(inner, depth + 1))
            continue
        exe = _basename_lower(tokens[0])
        subcmd = (
            _first_non_flag(tokens, 1)
            if exe in _BRIGADE_BINS
            else (_extract_python_brigade_subcmd(tokens) if _is_python_exe(exe) else None)
        )
        if subcmd:
            found.append(subcmd)
    return found


def _allowed_subcommands_for_role(canonical: str) -> Optional[FrozenSet[str]]:
    if not canonical or canonical in ("UNKNOWN", "ORCHESTRATOR"):
        return None
    if canonical == "EXAMINER":
        return _EXAMINER_ALLOWED
    if canonical in _WORKER_ROLES:
        return _WORKER_ALLOWED | _WORKER_EXTRA_ALLOWED.get(canonical, frozenset())
    if canonical in _PLANNING_ROLES:
        return _PLANNING_ALLOWED
    return None


def _handle_brigade_cli_guard(tool_name: str, args: Dict[str, Any], role: str) -> Optional[Dict[str, Any]]:
    """Enforce role-scoped brigade CLI ownership on run_command invocations."""
    if tool_name != "run_command":
        return None
    canonical = normalize_role(role) or str(role or "").strip().upper()
    allowed = _allowed_subcommands_for_role(canonical)
    if allowed is None:
        return None
    cmd = str(args.get("CommandLine") or args.get("command") or "")
    if not cmd.strip():
        return None
    for subcmd in _extract_brigade_subcommands(cmd):
        if subcmd not in allowed:
            allowed_csv = ", ".join(sorted(allowed))
            return {
                "decision": "deny",
                "reason": (
                    f"❌ [EDGE BRIGADE CLI GUARD]: Station '{canonical}' cannot invoke `brigade {subcmd}`.\n"
                    f"Permitted brigade subcommands for '{canonical}': {allowed_csv}."
                ),
            }
    return None
