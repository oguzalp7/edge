"""BrigadeFSM mixin: core_mixin."""

from datetime import datetime, timezone
from pathlib import Path
from typing import Tuple, Dict, Any, Optional, List, Set
import json

from tools.brigade.fsm_ops.constants import GREEN_HEAT_THRESHOLD, VERIFICATION_TIMEOUT_SECONDS, YELLOW_HEAT_THRESHOLD, call_facade
from tools.brigade.models import BrigadeState, Checkpoint, ContextHeatZone, CycleState, ReviewFinding, StationRole, Ticket, TransitionLog
from tools.brigade.slice_store import (
    brigade_state_path,
    finalize_slice_record,
    legacy_checkpoint_path,
    load_shared_stations,
    locked_update_brigade_json,
    migrate_legacy_brigade_if_needed,
    resolve_slice_ref,
    slice_checkpoint_path,
    slice_state_path,
)
from tools.brigade.stations import StationRegistry
from tools.common import normalize_target_path, run_command
from tools.common.fs import atomic_write_json, resolve_target_repo_root


class FsmCoreMixin:
    """Mixin providing core_mixin operations for BrigadeFSM."""

    def __init__(
        self,
        target_repo_path: Optional[Path] = None,
        target_repo: Optional[Path] = None,
        *,
        slice_id: Optional[str] = None,
        auto_resolve: bool = True,
    ):
        raw_repo_arg = target_repo_path or target_repo
        eff_path = raw_repo_arg or Path.cwd()
        self.target_repo = resolve_target_repo_root(eff_path)
        migrate_legacy_brigade_if_needed(self.target_repo)
        bound_slice_id = self._resolve_init_slice_id(slice_id, auto_resolve, raw_repo_arg)
        self._bind_slice(bound_slice_id)
        self.state = self._load_or_init()
        if self.slice_id:
            shared = load_shared_stations(self.target_repo)
            if shared:
                self.state.stations.update(shared)
        self.registry = StationRegistry(self.state)

    def _resolve_init_slice_id(
        self,
        slice_id: Optional[str],
        auto_resolve: bool,
        raw_repo_arg: Optional[Path],
    ) -> Optional[str]:
        if slice_id is not None:
            return resolve_slice_ref(self.target_repo, slice_ref=slice_id)
        if auto_resolve:
            return resolve_slice_ref(
                self.target_repo,
                slice_ref=None,
                cwd=Path.cwd(),
                raw_repo_arg=raw_repo_arg,
            )
        return None

    def _bind_slice(self, slice_id: Optional[str]) -> None:
        self.slice_id: Optional[str] = slice_id
        if slice_id:
            self.state_file = slice_state_path(self.target_repo, slice_id)
            self.checkpoint_file = slice_checkpoint_path(self.target_repo, slice_id)
        else:
            self.state_file = brigade_state_path(self.target_repo)
            self.checkpoint_file = legacy_checkpoint_path(self.target_repo)

    def _load_or_init(self) -> BrigadeState:
        if self.state_file.exists():
            try:
                return BrigadeState.from_dict(json.loads(self.state_file.read_text(encoding="utf-8")))
            except Exception as e:
                print(f"[WARN] Failed to load existing brigade state: {e}. Reinitializing.")
        
        # New default state
        state = BrigadeState(
            repo_path=str(self.target_repo),
            base_branch="development",
            current_state=CycleState.IDLE,
        )
        return state

    def save(self) -> None:
        """Atomically saves active slice state or locked-updates .edge/brigade.json."""
        self.state.updated_at = datetime.now(timezone.utc).isoformat()
        payload = self.state.to_dict()
        if self.slice_id:
            payload["slice_id"] = self.slice_id
            atomic_write_json(self.state_file, payload)
            return
        if self.state_file.resolve() == brigade_state_path(self.target_repo).resolve():
            def _merge(raw: Dict[str, Any]) -> Dict[str, Any]:
                raw.update(payload)
                return raw

            locked_update_brigade_json(self.target_repo, _merge)
            return
        atomic_write_json(self.state_file, payload)

    def _finalize_active_slice(
        self,
        message: str,
        *,
        from_state: Optional[str] = None,
        outcome: Optional[str] = None,
    ) -> None:
        """Finalize active slice via finalize_slice_record or reset unbound legacy state."""
        if self.slice_id:
            prev_st = from_state or (
                self.state.current_state.value if isinstance(self.state.current_state, CycleState) else str(self.state.current_state)
            )
            finalize_slice_record(
                self.target_repo,
                self.slice_id,
                self.state,
                message,
                from_state=from_state,
                to_state=CycleState.IDLE.value,
                outcome=outcome,
            )
            if prev_st == CycleState.QA.value or any(
                getattr(log, "from_state", None) == CycleState.QA.value for log in self.state.history[-1:]
            ):
                from tools.brigade.locks import release_qa_lock

                release_qa_lock(self.target_repo, self.slice_id)
            self._clear_active_state_fields()
            self.state.current_state = CycleState.IDLE
            self._bind_slice(None)
            return
        self._clear_active_state_fields()
        self._transition(CycleState.IDLE, message)

    def _clear_active_state_fields(self) -> None:
        self.state.active_ticket = None
        self.state.active_branch = None
        self.state.active_worktree = None
        self.state.review_findings = []
        self.state.examiner_receipt = None
        self.state.blocked_reason = None

    def _get_work_dir(self) -> Path:
        """
        Resolves effective working directory for hermetic operations.
        Priority:
        1. active_ticket.worktree_path (if present and exists)
        2. state.active_worktree (if present and exists)
        3. self.target_repo
        """
        if self.state.active_ticket and self.state.active_ticket.worktree_path:
            wt_path = normalize_target_path(self.state.active_ticket.worktree_path)
            if wt_path.exists():
                return wt_path
        if self.state.active_worktree:
            wt_path = normalize_target_path(self.state.active_worktree)
            if wt_path.exists():
                return wt_path
        return self.target_repo

    def _run_cmd(
        self,
        cmd: List[str],
        cwd: Optional[Path] = None,
        timeout: Optional[int] = None,
    ) -> Tuple[int, str, str]:
        """Runs a subprocess command with transparent WSL / Windows path handling."""
        if cwd:
            work_dir = cwd
        elif self.state.active_ticket and self.state.active_ticket.worktree_path:
            work_dir = normalize_target_path(self.state.active_ticket.worktree_path)
        else:
            work_dir = self.target_repo
        if timeout is None:
            return call_facade("run_command", run_command)(cmd, cwd=work_dir)
        return call_facade("run_command", run_command)(cmd, cwd=work_dir, timeout=timeout)

    def _safe_rel_path(self, file_path: Path) -> str:
        try:
            return str(file_path.relative_to(self.target_repo)).replace("\\", "/")
        except ValueError:
            return str(file_path).replace("\\", "/")

    def calculate_file_metrics(self, file_path: Path) -> Tuple[int, float]:
        """Calculates SLOC and Health Score for a target file. Returns (sloc, health_score)."""
        if not file_path.exists():
            return 0, 0.0
        try:
            from tools.audit.scanner import FileScanner
            from tools.audit.scorer import HealthScorer
            scanner = FileScanner(workspace_root=self.target_repo)
            ext = file_path.suffix.lower()
            adapter = scanner.ext_map.get(ext)
            if not adapter:
                lines = [l for l in file_path.read_text(encoding="utf-8", errors="ignore").splitlines() if l.strip()]
                return len(lines), 0.0
            
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
            rel = self._safe_rel_path(file_path)
            metric = adapter.analyze(path=file_path, rel_path=rel, content=content, workspace_root=self.target_repo, test_index={})
            scored = HealthScorer.score_file(metric)
            health = round(max(0.0, 100.0 - scored.risk_score), 2)
            return scored.sloc, health
        except Exception:
            return 0, 0.0

    def rollback_stagnated(self, reason: str) -> None:
        """Rolls back the active ticket branch if health score failed to improve after N attempts."""
        ticket = self.state.active_ticket
        base_ref = self.state.base_branch
        self._run_cmd(["git", "checkout", base_ref])
        if ticket and ticket.branch_name:
            self._run_cmd(["git", "branch", "-D", ticket.branch_name])
        
        if ticket:
            ticket.status = "STAGNATED"
        
        self.state.blocked_reason = f"Stagnated after {ticket.attempt_count if ticket else 0} attempts: {reason}"
        if self.slice_id:
            prev_state = self.state.current_state.value if isinstance(self.state.current_state, CycleState) else str(self.state.current_state)
            self.state.history.append(
                TransitionLog(
                    from_state=prev_state,
                    to_state=CycleState.STAGNATED.value,
                    timestamp=datetime.now(timezone.utc).isoformat(),
                    success=True,
                    message=f"Stagnation rollback: {reason}",
                    details={},
                )
            )
            self._finalize_active_slice(
                f"Reset to IDLE after rollback: {reason}",
                from_state=CycleState.STAGNATED.value,
                outcome="STAGNATED",
            )
            return
        self._transition(CycleState.STAGNATED, f"Stagnation rollback: {reason}")
        self._transition(CycleState.IDLE, "Reset to IDLE after rollback.")
