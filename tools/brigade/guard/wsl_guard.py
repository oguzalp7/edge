"""WSL command safety and --cd auto-anchoring guard (stdlib-only)."""

import re
from typing import Any, Dict, List, Optional

WSL_INVOCATION_PATTERN = re.compile(r"^\s*(?:wsl(?:\.exe)?)(?:\s+|$)", re.IGNORECASE)
_QUOTE_TOKEN_RE = re.compile(r"""('[^']*')|("(?:`["$`]|\\.|[^"\\`]|`(?!["$`]))*")""")
UNESCAPED_PS_VAR_PATTERN = re.compile(r"(?<![`\\])\$([a-zA-Z_][a-zA-Z0-9_]*|\{[a-zA-Z_][a-zA-Z0-9_]*\})")
UNESCAPED_PS_SUBEXPR_PATTERN = re.compile(r"(?<![`\\])\$\(")
BASH_C_PATTERN = re.compile(r"\b(?:ba)?sh\s+-[a-zA-Z]*c\b", re.IGNORECASE)
SHELL_METACHAR_PATTERN = re.compile(r"[();|&]")
_TOP_LEVEL_CHAIN_PATTERN = re.compile(r"&&|\|\|")
_SEGMENT_SPLIT_PATTERN = re.compile(r"[;\r\n|]+")
_BARE_POSIX_TOOLS = frozenset({
    "grep", "tr", "pgrep", "pkill", "sed", "awk",
    "treehouse", "rg", "head", "tail", "chmod", "chown",
})
WSL_CD_CMD_PATTERN = re.compile(r"""(?:^|[\s;&|'"])cd\s+([\"']?)(~?/[^\"'\s;&|]+)\1""", re.IGNORECASE)
WSL_MANAGEMENT_FLAGS = ("--list", "-l", "--status", "--shutdown", "--terminate", "-t", "--help", "-h", "--version", "-v")
WSL_PREFIX_PATTERN = re.compile(r"^(\s*wsl(?:\.exe)?(?:\s+(?:-d|--distribution|-u|--user)\s+[^\s]+)*)", re.IGNORECASE)


def _is_wsl_invocation(command_line: str) -> bool:
    return bool(command_line and isinstance(command_line, str) and WSL_INVOCATION_PATTERN.search(command_line))


def _strip_quoted_segments(command_line: str) -> str:
    """Replace single- and double-quoted segments with spaces for top-level inspection."""
    return _QUOTE_TOKEN_RE.sub(" ", command_line)


def _iter_double_quoted_bodies(command_line: str) -> List[str]:
    """Return contents of top-level double-quoted segments (skipping single-quoted strings)."""
    return [m.group(2)[1:-1] for m in _QUOTE_TOKEN_RE.finditer(command_line) if m.group(2) is not None]


def _check_powershell_var_swallowing(command_line: str) -> Optional[Dict[str, Any]]:
    for body in _iter_double_quoted_bodies(command_line):
        var_match = UNESCAPED_PS_VAR_PATTERN.search(body)
        if not var_match:
            continue
        var_name = var_match.group(0)
        return {
            "decision": "deny",
            "reason": (
                f"❌ [POWERSHELL VARIABLE SWALLOWING GUARD]: Unescaped PowerShell variable '{var_name}' "
                "detected inside double quotes in WSL command. PowerShell will evaluate and swallow this variable "
                "locally before WSL launches. Wrap the bash command in single quotes ('...') or escape the variable "
                f"using backtick (e.g. `{var_name}) or backslash."
            ),
        }
    return None


def _check_powershell_subexpr_expansion(command_line: str) -> Optional[Dict[str, Any]]:
    for body in _iter_double_quoted_bodies(command_line):
        if UNESCAPED_PS_SUBEXPR_PATTERN.search(body):
            return {
                "decision": "deny",
                "reason": (
                    "❌ [POWERSHELL SUBEXPRESSION EXPANSION GUARD]: Unescaped '$(...)' command substitution "
                    "detected inside double quotes in WSL command. PowerShell evaluates '$(...)' locally before "
                    "WSL runs. Wrap the bash argument in single quotes ('...') or invoke a script file instead."
                ),
            }
    return None


def _check_top_level_chaining(unquoted: str) -> Optional[Dict[str, Any]]:
    match = _TOP_LEVEL_CHAIN_PATTERN.search(unquoted)
    if not match:
        return None
    op = match.group(0)
    return {
        "decision": "deny",
        "reason": (
            f"❌ [POWERSHELL 5.1 CHAINING GUARD]: Top-level '{op}' operator is not a valid statement "
            "separator in Windows PowerShell 5.1. Use ';' and check '$LASTEXITCODE' (or '$?'), or wrap "
            "POSIX command chains inside `wsl --cd <linux_path> bash -lc '...'`."
        ),
    }


def _find_bare_posix_command(unquoted: str) -> Optional[str]:
    for segment in _SEGMENT_SPLIT_PATTERN.split(unquoted):
        tokens = segment.strip().split()
        if not tokens:
            continue
        head = tokens[0].lower()
        if head in ("wsl", "wsl.exe"):
            continue
        if head in _BARE_POSIX_TOOLS:
            return tokens[0]
    return None


def _check_bare_posix_command(unquoted: str) -> Optional[Dict[str, Any]]:
    tool = _find_bare_posix_command(unquoted)
    if not tool:
        return None
    return {
        "decision": "deny",
        "reason": (
            f"❌ [POWERSHELL 5.1 BARE POSIX TOOL GUARD]: Bare POSIX command '{tool}' is unavailable in "
            "Windows PowerShell 5.1. Run it via `wsl --cd <linux_path> ...` or use PowerShell cmdlets "
            "(e.g. Select-String, Get-Content)."
        ),
    }


def _check_ps51_host_syntax(command_line: str) -> Optional[Dict[str, Any]]:
    unquoted = _strip_quoted_segments(command_line)
    return _check_top_level_chaining(unquoted) or _check_bare_posix_command(unquoted)


def _check_wsl_safety_denials(command_line: str) -> Optional[Dict[str, Any]]:
    return (
        _check_powershell_var_swallowing(command_line)
        or _check_powershell_subexpr_expansion(command_line)
        or _check_nested_quoting_collision(command_line)
    )


def _check_nested_quoting_collision(command_line: str) -> Optional[Dict[str, Any]]:
    if not BASH_C_PATTERN.search(command_line):
        return None
    has_nested = (
        ("'" in command_line and '"' in command_line)
        or (r'\"' in command_line or r"\'" in command_line)
        or command_line.count('"') > 2
        or command_line.count("'") > 2
    )
    if has_nested and bool(SHELL_METACHAR_PATTERN.search(command_line)):
        return {
            "decision": "deny",
            "reason": (
                "❌ [NESTED QUOTING & METACHARACTER COLLISION GUARD]: Nested quotes (' and \") combined with shell "
                "metacharacters ('(', ')', ';', '|', '&') detected in 'wsl bash -c'. Win32 argument wrapping will corrupt "
                "inner quotes and break bash command parsing. Avoid nested 'bash -c' wrappers; invoke the target executable "
                "directly using 'wsl --cd <linux_path> <executable> <args>', or write commands to a shell script file."
            ),
        }
    return None


def _normalize_cwd_to_linux(cwd: str) -> Optional[str]:
    norm = cwd.strip().replace("\\", "/")
    if not norm:
        return None
    unc_match = re.match(r"^//wsl(?:\.localhost|\$)/[^/]+(/.*)$", norm, re.IGNORECASE)
    if unc_match:
        return unc_match.group(1)
    if norm.startswith("/") or norm.startswith("~"):
        return norm
    if re.match(r"^[a-zA-Z]:/home/", norm, re.IGNORECASE):
        return norm[2:]
    drive_match = re.match(r"^([a-zA-Z]):/(.*)$", norm)
    return f"/mnt/{drive_match.group(1).lower()}/{drive_match.group(2)}" if drive_match else None


def _resolve_wsl_anchor_path(command_line: str, cwd: str = "") -> Optional[str]:
    cd_match = WSL_CD_CMD_PATTERN.search(command_line)
    if cd_match:
        return cd_match.group(2)
    return _normalize_cwd_to_linux(cwd) if cwd else None


def _transform_wsl_command_anchor(command_line: str, linux_path: str) -> str:
    strip_pattern = re.compile(r"(cd\s+[\"']?" + re.escape(linux_path) + r"[\"']?\s*(?:&&|;)\s*)", re.IGNORECASE)
    cleaned_cmd = strip_pattern.sub("", command_line)
    prefix_match = WSL_PREFIX_PATTERN.match(cleaned_cmd)
    if not prefix_match:
        return f"wsl --cd {linux_path} {cleaned_cmd.strip()}"
    wsl_head = prefix_match.group(1).rstrip()
    wsl_tail = cleaned_cmd[prefix_match.end():].lstrip()
    return f"{wsl_head} --cd {linux_path} {wsl_tail}" if wsl_tail else f"{wsl_head} --cd {linux_path}"


def evaluate_wsl_command_guard(command_line: str, cwd: str = "") -> Optional[Dict[str, Any]]:
    """Evaluate PowerShell 5.1 host syntax and auto-anchor WSL commands with --cd <linux_path>."""
    if not command_line or not isinstance(command_line, str):
        return None
    host_deny = _check_ps51_host_syntax(command_line)
    if host_deny:
        return host_deny
    if not _is_wsl_invocation(command_line):
        return None
    wsl_deny = _check_wsl_safety_denials(command_line)
    if wsl_deny:
        return wsl_deny
    tokens = command_line.split()
    if any(tok.lower() in WSL_MANAGEMENT_FLAGS for tok in tokens) or "--cd" in tokens:
        return None
    linux_path = _resolve_wsl_anchor_path(command_line, cwd=cwd)
    return {"decision": "allow", "overwrite": {"CommandLine": _transform_wsl_command_anchor(command_line, linux_path)}} if linux_path else None


def _extract_cmd_key(args: dict) -> Optional[str]:
    if "CommandLine" in args:
        return "CommandLine"
    return "command" if "command" in args else None


def _handle_run_command_wsl_guard(tool_name: str, args: dict) -> Optional[dict]:
    from tools.common import env as _edge_env

    if _edge_env.detect_os_mode() != "windows":
        return None
    cmd_key = _extract_cmd_key(args)
    if not cmd_key:
        return None
    cwd = args.get("cwd", "") or args.get("working_directory", "")
    res = evaluate_wsl_command_guard(args.get(cmd_key, ""), cwd=cwd)
    if res and res.get("decision") == "allow" and "overwrite" in res:
        new_cmd = res["overwrite"].get("CommandLine") or res["overwrite"].get("command")
        res["overwrite"] = {cmd_key: new_cmd}
    return res
