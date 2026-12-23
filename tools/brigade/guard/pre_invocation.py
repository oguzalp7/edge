"""Pre-invocation official systemMessage prompt injection and live self-heat sentinel (stdlib-only)."""

from pathlib import Path
import sys
from typing import Any, Dict, List, Optional, Tuple

from tools.brigade.guard.afk_guard import is_afk_session
from tools.brigade.guard.heat_policy import HeatThresholds, classify_heat_zone, resolve_heat_thresholds
from tools.brigade.guard.hook_state import resolve_hook_state_path, update_conversation_heat_debounce
from tools.brigade.guard.no_mistakes import is_no_mistakes_invocation
from tools.brigade.guard.post_tool import _resolve_repo_candidate
from tools.brigade.guard.role_detection import CANONICAL_ROLES, detect_session_role
from tools.brigade.guard.station_store import StationStore, effective_stations_file
from tools.brigade.guard.transcript_scanner import read_transcript_live_heat


def _system_message_step(text: str) -> Dict[str, Any]:
    return {"systemMessage": {"systemMessage": text}}


def _is_initial_invocation(payload: Dict[str, Any]) -> bool:
    inv = payload.get("invocationNum")
    if inv is None:
        return True
    if isinstance(inv, bool):
        return False
    return inv == 0


def _resolve_active_tier_for_payload(payload: dict) -> str:
    repo = _resolve_repo_candidate(payload) or Path.cwd()
    try:
        from tools.brigade.tier import get_tier_status

        tier_name = str(get_tier_status(repo, allow_git_fallback=False).tier).strip().lower()
        return tier_name if tier_name in ("pro", "ultra") else "pro"
    except Exception:
        return "pro"


def _build_orchestrator_system_message(payload: dict) -> str:
    tier_name = _resolve_active_tier_for_payload(payload)
    tier_upper = tier_name.upper()
    model_summary = (
        "thinking `gemini-4-neon-high` (`seam_architect`: `gemini-4-neon-xhigh`), "
        "`spec_critic`: `claude-opus-5-5-high`, execution `gemini-4-hydrogen-high` (`qa_engineer`: `gemini-4-hydrogen-medium`), `examiner`: `fork=\"spec_writer\"`"
        if tier_name == "ultra"
        else "thinking `gemini-4-neon-medium` (`seam_architect` & `spec_critic`: `gemini-4-neon-high`), "
        "execution `gemini-4-hydrogen-medium`, `examiner`: `fork=\"spec_writer\"`"
    )
    return (
        f"🚨 [EDGE ORCHESTRATOR ENFORCED — {tier_upper} SWARM MODE]: You are the Sovereign Commander (Orchestrator) in the Green Zone.\n"
        "- You do NOT write production source code (only Antigravity brain artifacts and `.edge/**` checkpoints are permitted).\n"
        "- UI Visual Gate (`lavish-axi`): When SPEC_WRITER produces `.lavish/*.html`, present the active session URL to the human and run `lavish-axi poll <file>` in the background (WaitMsBeforeAsync: 1000, IsDaemon: false). Await user approval before advancing to SEAM_ARCHITECT.\n"
        "- Canonical Brigade Stations: SPEC_WRITER, RESEARCHER, SEAM_ARCHITECT, CODER, SURGEON, EXAMINER, QA_ENGINEER, SPEC_CRITIC.\n"
        "- Unified Swarm-Native Station Dispatch Protocol: Use `swarm(action=\"add\", name=\"<role>\", model=\"<ssot_model>\", brief=\"...\")` "
        f"governed by `tools/brigade/station_models.json` ({tier_upper} SSOT: {model_summary}).\n"
        "- Swarm Anti-Graveyard Reuse: Always reuse active GREEN persistent elephant stations via `post_message(text=\"@<worker> ...\")` and read results via `read_board`. "
        "Goldfish reviewers (`EXAMINER`, `SPEC_CRITIC`) spawn fresh; spawning `narrator` or `monitor` daemons is strictly forbidden."
    )


def _build_role_instruction_step(payload: Dict[str, Any], role: str) -> Optional[Dict[str, Any]]:
    if role == "ORCHESTRATOR":
        return _system_message_step(_build_orchestrator_system_message(payload))
    if role == "QA_ENGINEER":
        return _system_message_step(
            "🚨 [BRIGADE STATION ENFORCED - QA_ENGINEER]: You are the persistent Sommelier & E2E QA Engineer in Edge Brigade.\n"
            "- Multi-Agent Delegation: Delegate all browser actions to the built-in `browser` subagent (`invoke_subagent(TypeName='browser', Model='flash')`).\n"
            "- Lavish Parity & Staging: Stage `.lavish/*.html` to `<Artifact Directory>/browser_sandbox/references/` so the browser subagent can inspect DOM parity.\n"
            "- State Persistence: Verify DOM state retention after physical page reload, and execute DB/state cross-checks via shell (`run_command`).\n"
            "- Proof Receipt Gate: Write verified results to `.edge/qa/proofs/<slug>.json` before calling `brigade advance`.\n"
            "- Negative Invariant: You CANNOT edit production code (`src/**`, `app/**`). Report code defects to CODER via POLISH."
        )
    if role in CANONICAL_ROLES:
        return _system_message_step(
            f"🚨 [BRIGADE STATION ENFORCED - {role}]: You are operating as the persistent {role} station worker.\n"
            "Operate strictly within your station boundaries. When your task package is complete, report back cleanly."
        )
    return None


def _format_self_heat_notice(role: str, zone: str, tokens: int, thresholds: HeatThresholds) -> str:
    if role == "ORCHESTRATOR":
        if zone == "YELLOW":
            return (
                f"⚠️ [EDGE CONTEXT HEAT — YELLOW]: Orchestrator context is at {tokens:,} tokens "
                f"(threshold: {thresholds.yellow:,}). Keep orchestration lean and delegate code analysis to station workers."
            )
        return (
            f"🔴 [EDGE CONTEXT HEAT — RED]: Orchestrator context is at {tokens:,} tokens "
            f"(threshold: {thresholds.red:,}). Advisory only (non-blocking): run `/compact` at a clean milestone "
            "to preserve prompt-cache efficiency."
        )
    if zone == "YELLOW":
        return (
            f"⚠️ [EDGE CONTEXT HEAT — YELLOW]: Station '{role}' context is at {tokens:,} tokens "
            f"(threshold: {thresholds.yellow:,}). Wrap up your active task cleanly and prepare for cold rotation."
        )
    return (
        f"🔴 [EDGE CONTEXT HEAT — RED]: Station '{role}' context is at {tokens:,} tokens "
        f"(threshold: {thresholds.red:,}) and has been marked EXHAUSTED. Finish your current micro-step, "
        "save/commit cleanly, and hand off to @coordinator for rotation."
    )


def _bind_worker_if_applicable(
    payload: Dict[str, Any],
    role: str,
    tokens: int,
    zone: str,
    has_token_data: bool,
) -> None:
    if role not in CANONICAL_ROLES:
        return
    cid = str(payload.get("conversationId") or "").strip()
    raw_tp = str(payload.get("transcriptPath") or "").strip()
    if not cid or not raw_tp:
        return
    cwd = payload.get("cwd") or payload.get("workspace")
    StationStore(effective_stations_file()).bind_and_refresh_station(
        cid,
        role,
        raw_tp,
        tokens=tokens,
        heat_zone=zone,
        has_token_data=has_token_data,
        cwd=cwd,
    )


def evaluate_self_heat_sentinel(
    payload: Dict[str, Any],
    role: str,
    *,
    scanned_heat: Optional[Tuple[int, bool]] = None,
) -> Optional[Dict[str, Any]]:
    """Evaluate live self-heat from transcriptPath and emit debounced YELLOW/RED systemMessage."""
    raw_tp = str(payload.get("transcriptPath") or "").strip()
    if not raw_tp:
        return None
    tokens, found = scanned_heat if scanned_heat is not None else read_transcript_live_heat(raw_tp)
    has_data = found or tokens > 0
    thresholds = resolve_heat_thresholds(role)
    zone = classify_heat_zone(tokens, role=role, thresholds=thresholds) if has_data else "GREEN"
    _bind_worker_if_applicable(payload, role, tokens, zone, has_data)
    if not has_data:
        return None
    cid = str(payload.get("conversationId") or "").strip()
    state_path = resolve_hook_state_path(payload, cid)
    should_notify = update_conversation_heat_debounce(state_path, cid, zone, tokens)
    if not should_notify:
        return None
    return _system_message_step(_format_self_heat_notice(role, zone, tokens, thresholds))


def handle_pre_invocation(payload: dict) -> dict:
    """Inject gated station role reminders and run live self-heat sentinel on every invocation."""
    if is_no_mistakes_invocation(payload)[0]:
        return {"injectSteps": []}
    if is_afk_session(payload)[0]:
        return {}
    facade = sys.modules.get("tools.brigade.orchestrator_guard")
    role_fn = getattr(facade, "detect_session_role", detect_session_role) if facade else detect_session_role
    role, _ = role_fn(payload)

    steps: List[Dict[str, Any]] = []
    if _is_initial_invocation(payload):
        role_step = _build_role_instruction_step(payload, role)
        if role_step is not None:
            steps.append(role_step)

    heat_step = evaluate_self_heat_sentinel(payload, role)
    if heat_step is not None:
        steps.append(heat_step)
    return {"injectSteps": steps}
