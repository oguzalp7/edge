"""BrigadeFSM mixin: advance_dispatch."""

from datetime import datetime, timezone
from typing import Tuple, Dict, Any, Optional, List, Set

from tools.brigade.flight_recorder import FlightRecorder
from tools.brigade.fsm_ops.constants import GREEN_HEAT_THRESHOLD, VERIFICATION_TIMEOUT_SECONDS, YELLOW_HEAT_THRESHOLD, call_facade
from tools.brigade.models import BrigadeState, Checkpoint, ContextHeatZone, CycleState, ReviewFinding, StationRole, Ticket, TransitionLog


class FsmAdvanceDispatchMixin:
    """Mixin providing advance_dispatch operations for BrigadeFSM."""

    def _record_guard_failure(
        self,
        state: CycleState,
        message: str,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Records guard failure in transition history and synchronizes to FlightRecorder."""
        state_str = state.value if isinstance(state, CycleState) else str(state)
        log = TransitionLog(
            from_state=state_str,
            to_state=state_str,
            timestamp=datetime.now(timezone.utc).isoformat(),
            success=False,
            message=message,
            details=details or {},
        )
        self.state.history.append(log)
        self.save()

        if not self.state.active_ticket:
            return
        try:
            recorder = call_facade("FlightRecorder", FlightRecorder)(self.target_repo, self.state.active_ticket.ticket_id)
            recorder.record_guard_failure(state=state_str, message=message, details=details or {})
        except Exception as e:
            print(f"[WARN] Failed to record guard failure in flight recorder: {e}")

    def _try_acquire_qa_slot(self, allow_parallel_qa: bool) -> Tuple[bool, str]:
        if allow_parallel_qa or not getattr(self, "slice_id", None):
            return True, ""
        from tools.brigade.locks import acquire_qa_lock

        lock_res = acquire_qa_lock(self.target_repo, self.slice_id)
        if not lock_res.acquired:
            return False, lock_res.reason
        return True, ""

    @staticmethod
    def _record_non_edge_paths(raw_paths: List[str], seen: Dict[str, None]) -> None:
        for raw in raw_paths:
            norm = raw.strip().replace("\\", "/")
            if norm.startswith("./"):
                norm = norm[2:]
            if norm and not norm.startswith(".edge/"):
                seen[norm] = None

    def _collect_gate_changed_files(self, ticket: Ticket) -> List[str]:
        from pathlib import Path
        from tools.gate_git import get_changed_rel_paths

        eff_repo = Path(ticket.worktree_path) if ticket.worktree_path else self.target_repo
        base_ref = (self.state.base_branch or "").strip() or "HEAD~1"
        seen: Dict[str, None] = {}
        rel_paths, _, _ = get_changed_rel_paths(eff_repo, self._run_cmd, base_ref=base_ref)
        self._record_non_edge_paths(rel_paths or [], seen)
        c_code, c_out, _ = self._run_cmd(["git", "diff", "--name-only", f"{base_ref}...HEAD"], cwd=eff_repo)
        if c_code == 0:
            self._record_non_edge_paths(c_out.splitlines(), seen)
        return list(seen.keys())

    def _try_trivial_gate_fast_track(
        self, ticket: Optional[Ticket], details: Dict[str, Any]
    ) -> Optional[Tuple[bool, CycleState, str]]:
        if not ticket or getattr(ticket, "tier", "standard") != "trivial":
            return None
        if getattr(ticket, "track", "feature") in ("core", "ui"):
            return None
        from tools.brigade.slice_tier import check_trivial_diff_bounds, classify_slice_tier

        changed_files = self._collect_gate_changed_files(ticket)
        ok_bounds, reasons = check_trivial_diff_bounds(changed_files)
        if ok_bounds and not getattr(ticket, "require_qa", False):
            adv_msg = "Trivial tier verified within bounds -> fast-tracking GATE to STAGING."
            self._transition(CycleState.STAGING, adv_msg, {**details, "fast_track": True, "changed_files": changed_files})
            return True, self.state.current_state, adv_msg
        if not ok_bounds:
            new_tier = str(classify_slice_tier(changed_files)["tier"])
            if new_tier == "trivial":
                new_tier = "standard"
            ticket.tier = new_tier
            details["auto_escalated_tier"] = new_tier
            details["escalation_reasons"] = reasons
            self.save()
        return None

    def _advance_from_gate(self, force: bool = False, allow_parallel_qa: bool = False) -> Tuple[bool, CycleState, str]:
        """Handles advance logic from GATE to STAGING (trivial fast-track), QA, or REVIEW."""
        curr = CycleState.GATE
        passed, msg, details = self.guard_gate_to_next()
        if not passed and not force:
            self._record_guard_failure(curr, msg, details)
            return False, curr, f"Edge Gate blocked advancement: {msg}"

        ticket = self.state.active_ticket
        if ticket and getattr(ticket, "track", "core") in ("core", "ui"):
            self._synthesize_refactor_receipt(ticket)

        fast_res = self._try_trivial_gate_fast_track(ticket, details)
        if fast_res is not None:
            return fast_res

        if self.should_run_qa(self.state.active_ticket):
            drift_ok, drift_msg = self._run_qa_db_drift_preflight()
            if not drift_ok and not force:
                self._record_guard_failure(curr, drift_msg, {"db_drift": True})
                return False, curr, f"QA Preflight blocked advancement: {drift_msg}"
            qa_ok, qa_err = self._try_acquire_qa_slot(allow_parallel_qa)
            if not qa_ok:
                self._record_guard_failure(curr, qa_err, {"qa_lock_busy": True})
                return False, curr, f"QA slot busy: {qa_err}"

            adv_msg = "Gate passed; Lavish prototype detected -> advancing to QA."
            self._transition(CycleState.QA, adv_msg, details)
            return True, self.state.current_state, adv_msg

        adv_msg = "Gate passed; no QA required -> advancing to REVIEW."
        self._transition(CycleState.REVIEW, adv_msg, details)
        return True, self.state.current_state, adv_msg

    def _advance_from_qa(self, force: bool = False) -> Tuple[bool, CycleState, str]:
        curr = CycleState.QA
        passed, msg, details = self.guard_qa_to_review()
        if not passed and not force:
            self._record_guard_failure(curr, msg, details)
            if details.get("critical_count", 0) > 0:
                self._transition(CycleState.POLISH, f"QA failed with critical defects -> routing to POLISH: {msg}", details)
                return False, CycleState.POLISH, f"Critical QA defects detected. Routed to POLISH: {msg}"
            return False, curr, f"QA guard blocked advancement: {msg}"
        self._transition(CycleState.REVIEW, msg, details)
        return True, self.state.current_state, msg

    def _advance_from_review(self, force: bool = False) -> Tuple[bool, CycleState, str]:
        curr = CycleState.REVIEW
        next_state, msg, details = self.guard_review_to_next()
        if next_state == CycleState.REVIEW:
            if force:
                self._transition(CycleState.STAGING, f"Forced advance from REVIEW: {msg}", details)
                return True, self.state.current_state, msg
            self._record_guard_failure(curr, msg, details)
            return False, curr, msg
        if next_state == CycleState.STAGING:
            ticket = self.state.active_ticket
            if ticket and getattr(ticket, "track", "core") in ("core", "ui"):
                self._refresh_refactor_seal_4(ticket)
        self._transition(next_state, msg, details)
        return True, self.state.current_state, msg

    def _advance_from_polish(self, force: bool = False) -> Tuple[bool, CycleState, str]:
        curr = CycleState.POLISH
        passed, msg, details = self.guard_polish_to_review()
        if not passed and not force:
            self._record_guard_failure(curr, msg, details)
            return False, curr, f"Polish guard blocked advancement: {msg}"
        if force:
            self.state.review_findings = []
            self.state.examiner_receipt = None
        self._transition(CycleState.GATE, msg, details)
        return True, self.state.current_state, msg

    def _advance_from_completed(self) -> Tuple[bool, CycleState, str]:
        self._seal_findings_to_recorder()
        self._finalize_active_slice("Cycle completed. Reset to IDLE.", outcome="COMPLETED")
        return True, self.state.current_state, "Reset to IDLE for next ticket."
