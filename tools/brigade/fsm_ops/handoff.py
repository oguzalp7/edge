"""BrigadeFSM mixin: handoff."""

import json
from typing import Any, Dict, Optional

from tools.brigade.models import CycleState


class FsmHandoffMixin:
    """Mixin providing handoff operations for BrigadeFSM."""

    def get_next_station_handoff(self, target_state: Optional[CycleState] = None) -> Dict[str, Any]:
        """
        Returns the target station role, registered conversation_id, model,
        and deterministic Swarm relay instruction for the newly entered state.
        """
        state = target_state or self.state.current_state
        ticket = self.state.active_ticket
        track = getattr(ticket, "track", "core") if ticket else "core"

        target_role_str = self._resolve_handoff_target_role(state, track)
        station = self.state.stations.get(target_role_str) if target_role_str != "orchestrator" else None

        cid = station.conversation_id if station else (target_role_str if target_role_str == "orchestrator" else "")
        model = getattr(station, "model", "flash") if station else "flash"
        station_name = station.name if station else (target_role_str.title() if target_role_str == "orchestrator" else "Unknown")

        state_val = state.value if isinstance(state, CycleState) else str(state)
        slice_id = getattr(self, "slice_id", None)
        instruction = self._resolve_handoff_instruction(state, ticket, state_val, slice_id=slice_id)
        swarm_mention = self._resolve_swarm_mention(state, track)
        swarm_action = f"post_message(text={json.dumps(f'{swarm_mention} {instruction}')})"

        return {
            "target_state": state_val,
            "target_role": target_role_str,
            "station_name": station_name,
            "recipient_cid": cid,
            "model": model,
            "instruction": instruction,
            "transport": "swarm",
            "swarm_mention": swarm_mention,
            "swarm_action": swarm_action,
        }

    @staticmethod
    def _resolve_handoff_target_role(state: Any, track: str) -> str:
        worker_role = "coder" if track in ("feature", "bug") else "surgeon"
        role_map = {
            CycleState.RED_TEST: "seam_architect",
            CycleState.SURGERY: worker_role,
            CycleState.VERIFY: worker_role,
            CycleState.REVIEW: "examiner",
            CycleState.POLISH: worker_role,
            CycleState.GATE: "none",
            CycleState.QA: "qa_engineer",
            CycleState.STAGING: "orchestrator",
            CycleState.COMPLETED: "orchestrator",
            CycleState.BLOCKED: "orchestrator",
            CycleState.PAUSED: "orchestrator",
        }
        return role_map.get(state, "none")

    @staticmethod
    def _resolve_swarm_mention(state: Any, track: str) -> str:
        worker_mention = "@coder" if track in ("feature", "bug") else "@surgeon"
        mention_map = {
            CycleState.RED_TEST: "@seam_architect",
            CycleState.SURGERY: worker_mention,
            CycleState.VERIFY: worker_mention,
            CycleState.POLISH: worker_mention,
            CycleState.QA: "@qa_engineer",
            CycleState.REVIEW: "@coordinator",
            CycleState.GATE: "@coordinator",
            CycleState.STAGING: "@coordinator",
            CycleState.COMPLETED: "@coordinator",
            CycleState.BLOCKED: "@coordinator",
            CycleState.PAUSED: "@coordinator",
            CycleState.IDLE: "@coordinator",
        }
        return mention_map.get(state, "@coordinator")

    @staticmethod
    def _resolve_goldfish_review_handle() -> str:
        try:
            from tools.brigade.guard.station_store import StationStore, effective_stations_file
            from tools.brigade.guard.swarm_guard import _collect_non_terminated_handles, allocate_goldfish_handle

            stations = StationStore(effective_stations_file()).load().get_stations()
            return allocate_goldfish_handle("examiner", _collect_non_terminated_handles(stations, ""))
        except Exception:
            return "examiner"

    @staticmethod
    def _resolve_handoff_instruction(
        state: Any,
        ticket: Any,
        state_val: str,
        slice_id: Optional[str] = None,
    ) -> str:
        tid = ticket.ticket_id if ticket else "SLICE"
        slice_flag = f" --slice {slice_id}" if slice_id else ""
        ex_handle = FsmHandoffMixin._resolve_goldfish_review_handle() if state == CycleState.REVIEW else "examiner"
        instructions = {
            CycleState.RED_TEST: f"Establish Feathers seams and failing RED tests in the isolated worktree, then run 'brigade advance <repo>{slice_flag}'.",
            CycleState.SURGERY: f"Implement clean code in the isolated worktree to turn red tests green. Follow contracts strictly, then run 'brigade advance <repo>{slice_flag}'.",
            CycleState.VERIFY: f"Run characterization tests and compiler verification in worktree, then run 'brigade advance <repo>{slice_flag}' to enter GATE.",
            CycleState.GATE: f"Run tools/gate.py (and diff_image.py on ui track) and run 'brigade advance <repo>{slice_flag}' to enter QA or REVIEW.",
            CycleState.QA: f"Execute browser E2E verification, synthesize ProofVerifier receipt, and run 'brigade advance <repo>{slice_flag}' to enter REVIEW (EXAMINER).",
            CycleState.REVIEW: f"Coordinator: spawn fresh Goldfish EXAMINER (name=\"{ex_handle}\", fork=\"spec_writer\") to conduct 3-axis review (Axis 1: Standards, Axis 2: Spec Boundaries, Axis 3: Multimodal Evidence) and run 'brigade seal-review <repo>{slice_flag}' before running 'brigade advance <repo>{slice_flag}'.",
            CycleState.POLISH: f"Remediate review findings in the isolated worktree and verify compiler clean before running 'brigade advance <repo>{slice_flag}'.",
            CycleState.STAGING: f"[READY_FOR_STAGING] Ticket {tid} passed all verification gates. Run 'brigade finish-slice <repo>{slice_flag}'.",
            CycleState.BLOCKED: f"[ESCALATION] Ticket {tid} blocked at state {state_val}. Captain intervention required.",
        }
        base = instructions.get(state, f"State transitioned to {state_val}. Proceed with station duties.")
        if slice_flag and slice_flag not in base:
            return f"{base} (slice:{slice_flag})"
        return base
