"""Submodule: policies (auth policy literal extraction and upstream refutation)."""

import re
from typing import List, Optional, Set, Tuple

from tools.brigade.security.call_args import (
    _extract_action_policy_args,
    _read_first_call_arg,
    _skip_balanced_generics,
)
from tools.brigade.security.constants import (
    _ABAC_GUARD_RE,
    _AUTH_MODE_FIELD_RE,
    _AUTH_MODE_PUBLIC_VAL_RE,
    _CRED_VERIFY_RE,
    _IMPORT_BINDING_RE,
    _POLICY_AUTH_FIELD_RE,
    _POLICY_KEY_START_RE,
    _POLICY_OBJ_START_RE,
    _PRIV_BYPASS_RE,
    _PUBLIC_AUTH_FN_RE,
    _PUBLIC_AUTH_ROUTE_RE,
    _PUBLIC_POLICY_INTENT_RE,
    _PUBLIC_POLICY_KEY_RE,
    _RATE_LIMIT_RE,
    _READ_ONLY_REPO_METHOD_RE,
    _RUN_ACTION_CALL_RE,
    _TOKEN_GUARD_RE,
)
from tools.brigade.security.js_masker import _mask_js_comments_and_strings


def _close_policy_key_if_done(
    active_obj: Optional[str], active_key: Optional[str], key_depth: Optional[int],
    brace_depth: int, prev_depth: int, key_buf: List[str], auth_policies: Set[str],
) -> Tuple[Optional[str], Optional[int], List[str]]:
    if not (active_obj and active_key and key_depth is not None):
        return active_key, key_depth, key_buf
    if brace_depth <= key_depth and prev_depth >= key_depth:
        if _POLICY_AUTH_FIELD_RE.search("\n".join(key_buf)):
            auth_policies.add(f"{active_obj}.{active_key}")
        return None, None, []
    return active_key, key_depth, key_buf


def _extract_auth_policies(masked_lines: List[str]) -> Set[str]:
    """Extracts `<OBJ>.<key>` entries from top-level policy objects declaring minAuthLevel/authLevel/requireAuth."""
    auth_policies: Set[str] = set()
    brace_depth, active_obj, active_key, key_depth, key_buf = 0, None, None, None, []
    for mline in masked_lines:
        if active_obj is None and brace_depth == 0 and (m_obj := _POLICY_OBJ_START_RE.match(mline.strip())):
            active_obj = m_obj.group(1)
        if active_obj is not None and active_key is None and brace_depth == 1 and (m_key := _POLICY_KEY_START_RE.match(mline)):
            active_key, key_depth, key_buf = m_key.group(1), 1, [mline]
        elif active_obj is not None and active_key is not None:
            key_buf.append(mline)
        prev_depth = brace_depth
        brace_depth = max(0, brace_depth + mline.count("{") - mline.count("}"))
        active_key, key_depth, key_buf = _close_policy_key_if_done(
            active_obj, active_key, key_depth, brace_depth, prev_depth, key_buf, auth_policies
        )
        if active_obj is not None and brace_depth == 0:
            active_obj, active_key, key_depth, key_buf = None, None, None, []
    return auth_policies


def _upstream_refutation_reason(
    upstream: str,
    sink_name: str,
    sink_window: str,
    auth_policies: Set[str],
    guard_helpers: Set[str],
    allow_read_only_run_action: bool = True,
) -> Optional[str]:
    if _ABAC_GUARD_RE.search(upstream):
        return "Refuted: auth/ABAC guard verified upstream before sink"
    if _TOKEN_GUARD_RE.search(upstream):
        return "Refuted: cryptographic token guard verified upstream before sink"
    for helper in guard_helpers:
        if re.search(rf"\b{re.escape(helper)}\s*\(", upstream):
            return f"Refuted: intra-file guard helper '{helper}' verified upstream before sink"
    for action_fn, policy_arg in _extract_action_policy_args(upstream):
        if policy_arg in auth_policies or _POLICY_AUTH_FIELD_RE.search(policy_arg):
            desc = "inline options enforce" if policy_arg.startswith("{") else f"policy '{policy_arg}' enforces"
            return f"Refuted: {action_fn} {desc} auth level"
        if allow_read_only_run_action and _READ_ONLY_REPO_METHOD_RE.match(sink_name):
            return f"Refuted: non-mutating repository read wrapped in {action_fn}"
    if allow_read_only_run_action and _READ_ONLY_REPO_METHOD_RE.match(sink_name) and "publicOnly" in sink_window:
        return "Refuted: publicOnly read-only repository query"
    return None


def _line_declares_public_auth(masked_text: str, raw_text: str) -> bool:
    if _PUBLIC_POLICY_INTENT_RE.search(masked_text):
        return True
    for match in _AUTH_MODE_FIELD_RE.finditer(masked_text):
        if _AUTH_MODE_PUBLIC_VAL_RE.match(raw_text[match.end():]):
            return True
    return False


def _close_public_key_if_done(
    active_obj: Optional[str],
    active_key: Optional[str],
    key_depth: Optional[int],
    brace_depth: int,
    prev_depth: int,
    key_buf: List[Tuple[str, str]],
    public_policies: Set[str],
) -> Tuple[Optional[str], Optional[int], List[Tuple[str, str]]]:
    if not (active_obj and active_key and key_depth is not None):
        return active_key, key_depth, key_buf
    if brace_depth <= key_depth and prev_depth >= key_depth:
        if any(_line_declares_public_auth(ml, rl) for ml, rl in key_buf):
            public_policies.add(f"{active_obj}.{active_key}")
        return None, None, []
    return active_key, key_depth, key_buf


def _update_public_policy_state(
    mline: str,
    rline: str,
    state: Tuple[int, Optional[str], Optional[str], Optional[int], List[Tuple[str, str]]],
    public_policies: Set[str],
    local_objs: Set[str],
) -> Tuple[int, Optional[str], Optional[str], Optional[int], List[Tuple[str, str]]]:
    brace_depth, active_obj, active_key, key_depth, key_buf = state
    if active_obj is None and brace_depth == 0:
        m_obj = _POLICY_OBJ_START_RE.match(mline.strip())
        if m_obj:
            active_obj = m_obj.group(1)
            local_objs.add(active_obj)
    if active_obj is not None and active_key is None and brace_depth == 1:
        m_key = _POLICY_KEY_START_RE.match(mline)
        if m_key:
            active_key, key_depth, key_buf = m_key.group(1), 1, [(mline, rline)]
    elif active_obj is not None and active_key is not None:
        key_buf.append((mline, rline))
    prev_depth = brace_depth
    brace_depth = max(0, brace_depth + mline.count("{") - mline.count("}"))
    active_key, key_depth, key_buf = _close_public_key_if_done(
        active_obj, active_key, key_depth, brace_depth, prev_depth, key_buf, public_policies
    )
    if active_obj is not None and brace_depth == 0:
        active_obj, active_key, key_depth, key_buf = None, None, None, []
    return brace_depth, active_obj, active_key, key_depth, key_buf


def _extract_public_auth_policies(
    masked_lines: List[str],
    raw_lines: List[str],
) -> Set[str]:
    """Extracts `<OBJ>.<key>` entries declaring `publicAuth: true` or `authMode: "public"`."""
    public_policies: Set[str] = set()
    local_objs: Set[str] = set()
    state: Tuple[int, Optional[str], Optional[str], Optional[int], List[Tuple[str, str]]] = (
        0, None, None, None, [],
    )
    for mline, rline in zip(masked_lines, raw_lines):
        state = _update_public_policy_state(mline, rline, state, public_policies, local_objs)
    return public_policies


def _extract_imported_public_policy_objs(masked_lines: List[str], raw_lines: List[str]) -> Set[str]:
    """Returns imported `*AUTH_POLICIES*` identifiers that are not declared locally."""
    local_objs: Set[str] = set()
    state: Tuple[int, Optional[str], Optional[str], Optional[int], List[Tuple[str, str]]] = (
        0, None, None, None, [],
    )
    for mline, rline in zip(masked_lines, raw_lines):
        state = _update_public_policy_state(mline, rline, state, set(), local_objs)
    imported: Set[str] = set()
    for mline in masked_lines:
        m_imp = _IMPORT_BINDING_RE.search(mline)
        if not m_imp:
            continue
        for ident in re.findall(r"\b[A-Za-z0-9_$]*AUTH_POLICIES[A-Za-z0-9_$]*\b", m_imp.group(1)):
            if ident not in local_objs:
                imported.add(ident)
    return imported


def _extract_action_policy_spans(upstream: str) -> List[Tuple[str, str, str]]:
    """Extracts `(fn_name, masked_first_arg, raw_first_arg)` triples for runAction/executeAction calls."""
    masked = _mask_js_comments_and_strings(upstream)
    results: List[Tuple[str, str, str]] = []
    n = len(masked)
    for match in _RUN_ACTION_CALL_RE.finditer(masked):
        pos = match.end()
        while pos < n and masked[pos].isspace():
            pos += 1
        if pos < n and masked[pos] == "<":
            pos = _skip_balanced_generics(masked, pos)
            while pos < n and masked[pos].isspace():
                pos += 1
        if pos >= n or masked[pos] != "(":
            continue
        arg_start = pos + 1
        while arg_start < n and masked[arg_start].isspace():
            arg_start += 1
        masked_arg = _read_first_call_arg(masked, arg_start)
        raw_arg = upstream[arg_start : arg_start + len(masked_arg)]
        results.append((match.group(1), masked_arg, raw_arg))
    return results


def _is_public_auth_entrypoint(fn_name: str, rel: str) -> bool:
    if fn_name and _PUBLIC_AUTH_FN_RE.match(fn_name):
        return True
    norm_rel = rel.replace("\\", "/")
    return fn_name.upper() in ("POST", "PUT") and bool(_PUBLIC_AUTH_ROUTE_RE.search(norm_rel))


def _has_explicit_public_policy(
    upstream: str,
    public_auth_policies: Set[str],
    imported_policy_objs: Set[str],
) -> Optional[str]:
    for action_fn, masked_arg, raw_arg in _extract_action_policy_spans(upstream):
        if masked_arg in public_auth_policies:
            return f"Refuted: {action_fn} uses explicit public auth policy '{masked_arg}'"
        if masked_arg.startswith("{") and _line_declares_public_auth(masked_arg, raw_arg):
            return f"Refuted: {action_fn} declares explicit public auth options"
        if _PUBLIC_POLICY_KEY_RE.match(masked_arg) and masked_arg.split(".", 1)[0] in imported_policy_objs:
            return f"Refuted: {action_fn} uses imported public auth policy '{masked_arg}'"
    return None


def _public_auth_refutation_reason(
    upstream: str,
    sink_window: str,
    fn_name: str,
    rel: str,
    public_auth_policies: Set[str],
    imported_policy_objs: Optional[Set[str]] = None,
) -> Optional[str]:
    """Fail-closed refuter for canonical public auth entrypoints with explicit policy or rate-limit+cred check."""
    if not _is_public_auth_entrypoint(fn_name, rel):
        return None
    if _PRIV_BYPASS_RE.search(upstream) or _PRIV_BYPASS_RE.search(sink_window):
        return None
    policy_reason = _has_explicit_public_policy(upstream, public_auth_policies, imported_policy_objs or set())
    if policy_reason is not None:
        return policy_reason
    masked_upstream = _mask_js_comments_and_strings(upstream)
    if _RATE_LIMIT_RE.search(masked_upstream) and _CRED_VERIFY_RE.search(masked_upstream):
        return "Refuted: public auth entrypoint enforces rate-limit and credential verification"
    return None
