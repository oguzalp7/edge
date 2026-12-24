"""BrigadeFSM mixin: staging_sync."""

from pathlib import Path
from typing import Tuple, Dict, Any, Optional, List, Set
import sys

from tools.brigade.flight_recorder import FlightRecorder
from tools.brigade.fsm_ops.constants import GREEN_HEAT_THRESHOLD, VERIFICATION_TIMEOUT_SECONDS, YELLOW_HEAT_THRESHOLD, call_facade
from tools.brigade.locks import acquire_merge_lock, release_merge_lock
from tools.brigade.models import BrigadeState, Checkpoint, ContextHeatZone, CycleState, ReviewFinding, StationRole, Ticket, TransitionLog
from tools.brigade.slice_store import derive_slice_id
from tools.brigade.worktree import acquire_worktree, is_treehouse_installed, return_worktree
from tools.brigade.worktree_git import is_native_worktree_path
from tools.common import normalize_target_path, run_command

_MAX_MERGE_RETRIES: int = 2


class FsmStagingSyncMixin:
    """Mixin providing staging_sync operations for BrigadeFSM."""

    def _sync_diverged_worktree(self, ticket: Ticket) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Automates in-situ git rebase inside leased worktree and validates hermetic tests.
        On syntactic conflict or semantic verification failure, aborts and escalates to PAUSED.
        """
        if not ticket.worktree_path:
            return False, (
                f"REFUSED: Branch '{ticket.branch_name}' has diverged from '{self.state.base_branch}' (not a clean fast-forward), "
                f"and no worktree is available for automated rebase. Rebase '{ticket.branch_name}' manually before merging."
            ), {}

        wt_dir = normalize_target_path(ticket.worktree_path)
        if not wt_dir.is_dir():
            return False, f"Leased worktree path does not exist on disk: {wt_dir}", {}

        # 1. Run git rebase <base_branch> inside worktree
        reb_code, reb_out, reb_err = call_facade("run_command", run_command)(["git", "rebase", self.state.base_branch], cwd=wt_dir)
        if reb_code != 0:
            diff_code, diff_out, _ = call_facade("run_command", run_command)(["git", "diff", "--name-only", "--diff-filter=U"], cwd=wt_dir)
            conflicting_files = [line.strip() for line in diff_out.splitlines() if line.strip()]

            call_facade("run_command", run_command)(["git", "rebase", "--abort"], cwd=wt_dir)

            reason = (
                f"Rebase conflict onto {self.state.base_branch}: "
                f"{', '.join(conflicting_files) if conflicting_files else reb_err or reb_out}"
            )
            self.escalate(reason)
            return False, reason, {
                "escalated": True,
                "conflicting_files": conflicting_files,
                "error": reb_err or reb_out,
            }

        # 2. Rebase clean: run hermetic verification on rebased code
        verify_ok, verify_msg = self._run_hermetic_verification(work_dir=wt_dir)
        if not verify_ok:
            reason = f"Post-rebase verification failed on {ticket.branch_name}: {verify_msg}"
            self.escalate(reason)
            return False, reason, {
                "escalated": True,
                "semantic_conflict": True,
                "verification_error": verify_msg,
            }

        return True, "Worktree cleanly rebased and verified.", {}

    def _check_primary_clean_on_base(self) -> Tuple[bool, str]:
        _, status_out, _ = call_facade("run_command", run_command)(["git", "status", "--porcelain"], cwd=self.target_repo)
        dirty_lines = [
            line for line in status_out.splitlines()
            if line.strip() and not line.lstrip().startswith("?? .edge/") and line.strip() != "?? .edge"
        ]
        if dirty_lines:
            return False, f"Primary repository {self.target_repo} has uncommitted dirty changes. Refusing to merge into dirty checkout."
        _, curr_branch, _ = call_facade("run_command", run_command)(["git", "branch", "--show-current"], cwd=self.target_repo)
        if curr_branch.strip() != self.state.base_branch:
            code, _, err = call_facade("run_command", run_command)(["git", "checkout", self.state.base_branch], cwd=self.target_repo)
            if code != 0:
                return False, f"Primary repository is on '{curr_branch.strip()}', failed to checkout base branch '{self.state.base_branch}': {err}"
        return True, ""

    def _is_base_ancestor_of_branch(self, ticket: Ticket) -> bool:
        code, _, _ = call_facade("run_command", run_command)(
            ["git", "merge-base", "--is-ancestor", self.state.base_branch, ticket.branch_name],
            cwd=self.target_repo,
        )
        return code == 0

    def _read_branch_sha(self, branch: str) -> str:
        code, out, _ = call_facade("run_command", run_command)(
            ["git", "rev-parse", "--verify", branch], cwd=self.target_repo
        )
        return out.strip() if code == 0 else ""

    def _prepare_primary_ff_merge(self, ticket: Ticket) -> Tuple[bool, str, Dict[str, Any]]:
        clean_ok, clean_msg = self._check_primary_clean_on_base()
        if not clean_ok:
            return False, clean_msg, {}
        rebased = False
        base_sha = self._read_branch_sha(self.state.base_branch)
        if not self._is_base_ancestor_of_branch(ticket):
            rebase_ok, rebase_msg, rebase_details = self._sync_diverged_worktree(ticket)
            if not rebase_ok:
                return False, rebase_msg, rebase_details
            rebased = True
        return True, "", {"rebased": rebased, "base_sha": base_sha}

    def _release_completed_worktree(self, ticket: Ticket) -> None:
        if not ticket.worktree_path:
            return
        ret_kwargs: Dict[str, Any] = {"force": False}
        if is_native_worktree_path(ticket.worktree_path):
            ret_kwargs["base_branch"] = self.state.base_branch or "development"
        ok, wt_msg = call_facade("return_worktree", return_worktree)(self.target_repo, ticket.worktree_path, **ret_kwargs)
        if not ok:
            print(f"[WARN] Failed to cleanly return worktree: {wt_msg}")

    def _run_post_merge_cleanup(self, ticket: Ticket) -> None:
        self._release_completed_worktree(ticket)
        try:
            call_facade("FlightRecorder", FlightRecorder)(self.target_repo, ticket.ticket_id).mark_status("RESOLVED")
        except Exception as e:
            print(f"[WARN] Failed to mark flight recorder RESOLVED: {e}")
        self._archive_ticket_spec(ticket)
        self._run_radar_rescan()

    def _attempt_locked_ff_merge(
        self, ticket: Ticket, slice_id: str, prep_info: Dict[str, Any]
    ) -> Tuple[str, str, Dict[str, Any]]:
        """Return (status, message, details) where status is 'merged', 'retry', or 'failed'."""
        lock_res = acquire_merge_lock(self.target_repo, slice_id)
        if not lock_res.acquired:
            return "failed", f"Failed to acquire merge lock: {lock_res.reason}", {}
        try:
            clean_ok, clean_msg = self._check_primary_clean_on_base()
            if not clean_ok:
                return "failed", clean_msg, {}
            if not self._is_base_ancestor_of_branch(ticket):
                base_after = self._read_branch_sha(self.state.base_branch)
                base_moved = base_after != prep_info.get("base_sha", "")
                if not prep_info.get("rebased") or base_moved:
                    return "retry", f"Base branch '{self.state.base_branch}' advanced during verification.", {}
            code, merge_out, merge_err = call_facade("run_command", run_command)(
                ["git", "merge", "--ff-only", ticket.branch_name], cwd=self.target_repo
            )
            if code != 0:
                return "failed", f"Failed to fast-forward merge {ticket.branch_name} into {self.state.base_branch}: {merge_err or merge_out}", {}
            finalize_cb = getattr(self, "_post_merge_finalize", None)
            if callable(finalize_cb):
                finalize_cb()
        finally:
            release_merge_lock(self.target_repo, slice_id)
        self._run_post_merge_cleanup(ticket)
        return "merged", f"Ticket {ticket.ticket_id} successfully merged into {self.state.base_branch} and worktree released to pool.", {"output": merge_out}

    def guard_staging_to_completed(self) -> Tuple[bool, str, Dict[str, Any]]:
        """Executes optimistic unlocked rebase+verify, then short merge.lock ff-only landing."""
        ticket = self.state.active_ticket
        if not ticket:
            return False, "No active ticket found.", {}
        if not (self.target_repo / ".git").exists():
            self._archive_ticket_spec(ticket)
            return True, f"Ticket {ticket.ticket_id} delivered (non-git workspace).", {}
        slice_id = getattr(self, "slice_id", None) or derive_slice_id(ticket)
        for _ in range(_MAX_MERGE_RETRIES + 1):
            ok_prep, prep_msg, prep_det = self._prepare_primary_ff_merge(ticket)
            if not ok_prep:
                return False, prep_msg, prep_det
            status, msg, details = self._attempt_locked_ff_merge(ticket, slice_id, prep_det)
            if status == "merged":
                return True, msg, details
            if status == "failed":
                return False, msg, details
        return False, f"Merge landing aborted: base branch '{self.state.base_branch}' kept advancing after {_MAX_MERGE_RETRIES} retries.", {"retry_exhausted": True}
