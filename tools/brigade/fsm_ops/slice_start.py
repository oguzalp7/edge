"""BrigadeFSM mixin: slice_start."""

from pathlib import Path
from typing import Tuple, Dict, Any, Optional, List, Set
import re

from tools.brigade.e2e_rubric import evaluate_e2e_rubric
from tools.brigade.flight_recorder import FlightRecorder
from tools.brigade.fsm_ops.constants import GREEN_HEAT_THRESHOLD, VERIFICATION_TIMEOUT_SECONDS, YELLOW_HEAT_THRESHOLD, call_facade, should_lease_worktree
from tools.brigade.fsm_ops.guards_hermetic import detect_default_test_seam
from tools.brigade.fsm_ops.spec_expected import _extract_spec_expected_files
from tools.brigade.fsm_ops.spec_files import _is_non_prod_file, _parse_porcelain_paths
from tools.brigade.models import BrigadeState, Checkpoint, ContextHeatZone, CycleState, ReviewFinding, StationRole, Ticket, TransitionLog
from tools.brigade.slice_guards import _check_identity_conflicts, admit_and_claim_slice, release_slice_claim
from tools.brigade.slice_store import load_shared_stations, normalize_slice_id
from tools.brigade.slice_tier import check_trivial_diff_bounds, classify_slice_tier
from tools.brigade.stations import StationRegistry
from tools.brigade.worktree import acquire_worktree, is_treehouse_installed, return_worktree


class FsmSliceStartMixin:
    """Mixin providing slice_start operations for BrigadeFSM."""

    def _resolve_slice_lavish(self, lavish_path: Optional[str], clean_name: str, eff_domain: str) -> Optional[str]:
        if lavish_path:
            return lavish_path
        for stem in (clean_name, eff_domain):
            if stem and (cand := self.target_repo / ".lavish" / f"{stem}.html").exists():
                return str(cand.relative_to(self.target_repo)).replace("\\", "/")
        return None

    def _lease_slice_worktree(self, ticket: Ticket, auto_lease_worktree: bool, branch_name: str) -> Tuple[bool, str, str]:
        if not (auto_lease_worktree and (self.target_repo / ".git").exists() and should_lease_worktree(self.target_repo)):
            return True, "", ""
        ok, wt_path, err = call_facade("acquire_worktree", acquire_worktree)(
            repo_path=self.target_repo,
            branch_name=branch_name,
            lease_holder=f"brigade-{ticket.ticket_id}",
            base_branch=self.state.base_branch or None,
        )
        if not ok:
            return False, "", f"Failed to acquire isolated worktree: {err}"
        ticket.worktree_path = wt_path
        self.state.active_worktree = wt_path
        return True, f" Worktree leased at {wt_path}.", ""

    def _check_slice_ready(self) -> Optional[Tuple[bool, Optional[Ticket], str]]:
        if self.slice_id is None:
            return None
        if self.state.active_ticket and self.state.current_state not in (CycleState.IDLE, CycleState.PAUSED):
            return False, self.state.active_ticket, f"Cannot start slice: Active ticket {self.state.active_ticket.ticket_id} is currently in progress (State: {self.state.current_state.value}). Finish or abort it first."
        return None

    def _create_slice_ticket(
        self, ticket_id: str, track: str, eff_domain: str, clean_name: str, name: str,
        target_file: str, branch_name: str, test_seam_command: str, allow_schema_migration: bool,
        eff_exp: List[str], eff_spec: Optional[str], lavish_path: Optional[str],
        require_qa: Optional[bool], eff_issue: Optional[int], eff_parent: Optional[int],
        offline: bool, all_c: List[str], tier: str = "standard",
    ) -> Ticket:
        return Ticket(
            ticket_id=ticket_id, track=track, domain=eff_domain, rule_id=f"SLICE-{clean_name.upper()[:12]}",
            severity="NORMAL", target_file=target_file, line_number=1, fingerprint=f"slice-{clean_name}",
            description=f"Live slice: {name}", suggested_fix=f"Implement slice {name}", branch_name=branch_name,
            test_seam_command=test_seam_command, scaffolding_allowance=50 if track == "feature" else 15,
            enforce_contraction=False, allow_schema_migration=allow_schema_migration, expected_files=eff_exp,
            spec_path=eff_spec, lavish_path=self._resolve_slice_lavish(lavish_path, clean_name, eff_domain),
            require_qa=require_qa, issue_number=eff_issue, parent_issue=eff_parent, tracker_offline=bool(offline),
            before_metrics=self._capture_before_metrics(target_file=target_file, expected_files=eff_exp),
            surgeon_cid=self._resolve_station_cid("surgeon"), negative_constraints=all_c, tier=tier,
        )

    def _build_slice_negative_constraints(
        self, track: str, allow_schema_migration: bool, prior_constraints: List[str]
    ) -> List[str]:
        base_c = [
            "Zero-Touch Primary Checkout Invariant: All mutations must be executed strictly inside the leased worktree.",
            "Test Immutability: Coder must not delete or loosen tests authored by Seam Architect.",
        ]
        if track != "feature" and not allow_schema_migration:
            from tools.brigade.nav.migrations import resolve_migration_paths

            schema_glob, mig_glob = resolve_migration_paths(self.target_repo)
            base_c.append(f"MigrationGate Invariant: NEVER touch `{schema_glob}` or `{mig_glob}` migrations.")
        return base_c + [c for c in prior_constraints if c not in base_c]

    def _activate_slice_state(self, ticket: Ticket, branch_name: str, track: str, slice_id: str) -> str:
        preserve_legacy_cp = (
            self.slice_id is None
            and self.state.current_state == CycleState.PAUSED
            and self.checkpoint_file.is_file()
        )
        legacy_cp = self.checkpoint_file
        shared_stations = load_shared_stations(self.target_repo)
        base_branch = self.state.base_branch or "development"
        self.state = BrigadeState(
            repo_path=str(self.target_repo),
            base_branch=base_branch,
            current_state=CycleState.IDLE,
            active_ticket=ticket,
            active_branch=branch_name,
            active_worktree=ticket.worktree_path,
            stations=dict(shared_stations or self.state.stations),
        )
        self.registry = StationRegistry(self.state)
        self._bind_slice(slice_id)
        if preserve_legacy_cp:
            self.checkpoint_file = legacy_cp
        if track == "feature" and getattr(ticket, "tier", "standard") != "trivial":
            self._transition(CycleState.RED_TEST, "Initialized feature slice in RED_TEST state")
            return "RED_TEST"
        self.state.current_state = CycleState.SURGERY
        self.save()
        return "SURGERY"

    @staticmethod
    def _resolve_effective_slice_tier(requested_tier: str, eff_exp: List[str]) -> Tuple[str, str]:
        tier_val = (requested_tier or "auto").strip().lower()
        if tier_val == "auto":
            return str(classify_slice_tier(eff_exp)["tier"]), ""
        if tier_val == "trivial" and eff_exp:
            ok, reasons = check_trivial_diff_bounds(eff_exp)
            if not ok:
                escalated = str(classify_slice_tier(eff_exp)["tier"])
                if escalated == "trivial":
                    escalated = "standard"
                return escalated, f"WARNING: Auto-escalated tier trivial -> {escalated} ({', '.join(reasons)})."
        return (tier_val if tier_val in ("trivial", "standard", "critical") else "standard"), ""

    def _early_identity_block(
        self, clean_name: str, branch_name: str, issue_number: Optional[int]
    ) -> Optional[Tuple[bool, Optional[Ticket], str]]:
        from tools.brigade.slice_store import list_active_slices

        early_err = _check_identity_conflicts(list_active_slices(self.target_repo), clean_name, branch_name, issue_number)
        return (False, None, early_err.reason) if early_err is not None else None

    def _derive_slice_identity(self, name: str, track: str, target_file: str, domain: str) -> Tuple[str, str, str, str]:
        clean_name = normalize_slice_id(name)
        eff_domain = domain or (Path(target_file).stem if target_file else clean_name)
        slug = clean_name.upper() if len(clean_name) <= 18 else f"{clean_name[:11].upper()}-{clean_name[-6:].upper()}"
        ticket_id = f"TICK-{track.upper()[:4]}-{slug}"
        branch_name = f"{'feat' if track == 'feature' else 'refactor'}/{clean_name}"
        return clean_name, eff_domain, ticket_id, branch_name

    def _read_spec_text(self, eff_spec: Optional[str]) -> str:
        if not eff_spec:
            return ""
        spec_fp = Path(eff_spec)
        if not spec_fp.is_absolute():
            spec_fp = self.target_repo / spec_fp
        if not spec_fp.is_file():
            return ""
        return spec_fp.read_text(encoding="utf-8", errors="replace")

    def _resolve_test_seam_command(self, test_seam_command: Optional[str]) -> str:
        if test_seam_command and test_seam_command.strip():
            return test_seam_command
        return detect_default_test_seam(self.target_repo)

    def _finish_admitted_slice(
        self, name: str, clean_name: str, eff_domain: str, ticket_id: str, branch_name: str,
        track: str, target_file: str, test_seam_command: Optional[str], allow_schema_migration: bool,
        auto_lease_worktree: bool, expected_files: Optional[List[str]], spec_path: Optional[str],
        lavish_path: Optional[str], require_qa: Optional[bool], issue_number: Optional[int],
        parent_issue: Optional[int], offline: bool, allow_overlap: bool, tier: str = "standard",
    ) -> Tuple[bool, Optional[Ticket], str]:
        recorder = call_facade("FlightRecorder", FlightRecorder)(self.target_repo, ticket_id)
        all_c = self._build_slice_negative_constraints(track, allow_schema_migration, recorder.get_negative_constraints())
        from tools.brigade.tracker_hooks import mark_issue_in_progress, resolve_slice_issue_spec
        eff_spec, eff_issue, eff_parent = resolve_slice_issue_spec(self.target_repo, issue_number=issue_number, parent_issue=parent_issue, spec_path=spec_path, offline=offline)
        eff_exp = list(expected_files or []) or _extract_spec_expected_files(repo_path=self.target_repo, spec_path=eff_spec, clean_name=clean_name)
        eff_tier, tier_warn = self._resolve_effective_slice_tier(tier, eff_exp)
        admission = admit_and_claim_slice(
            self.target_repo, clean_name, branch_name=branch_name, issue_number=eff_issue,
            expected_files=eff_exp, target_file=target_file, allow_overlap=allow_overlap,
        )
        if not admission.allowed:
            return False, None, admission.reason
        resolved_seam = self._resolve_test_seam_command(test_seam_command)
        ticket = self._create_slice_ticket(
            ticket_id, track, eff_domain, clean_name, name, target_file, branch_name,
            resolved_seam, allow_schema_migration, eff_exp, eff_spec, lavish_path,
            require_qa, eff_issue, eff_parent, offline, all_c, tier=eff_tier,
        )
        e2e_paths = eff_exp or ([target_file] if target_file else [])
        e2e_verdict = evaluate_e2e_rubric(paths=e2e_paths, spec_text=self._read_spec_text(eff_spec))
        ticket.e2e_required = bool(e2e_verdict["e2e_required"])
        ticket.e2e_triggers = list(e2e_verdict["triggers"])
        ticket.e2e_tier = str(e2e_verdict["test_tier"])
        ok_wt, wt_msg, wt_err = self._lease_slice_worktree(ticket, auto_lease_worktree, branch_name)
        if not ok_wt:
            release_slice_claim(admission.claim_path)
            return False, None, wt_err
        recorder.set_metadata(track=track, domain=eff_domain, target_file=ticket.target_file, worktree_path=ticket.worktree_path or "", expected_files=ticket.expected_files)
        mark_issue_in_progress(self.target_repo, eff_issue, offline=offline)
        state_label = self._activate_slice_state(ticket, branch_name, track, clean_name)
        warnings = list(admission.warnings) + ([tier_warn] if tier_warn else [])
        warn_suffix = f" {' '.join(warnings)}" if warnings else ""
        return True, ticket, f"Slice '{name}' initiated successfully.{wt_msg} Branch: {branch_name} --slice {clean_name} (State: {state_label}, Tier: {eff_tier}).{warn_suffix}"

    def start_slice(
        self, name: str, track: str = "feature", target_file: str = "", domain: str = "",
        test_seam_command: Optional[str] = None, allow_schema_migration: bool = True,
        auto_lease_worktree: bool = True, expected_files: Optional[List[str]] = None,
        spec_path: Optional[str] = None, lavish_path: Optional[str] = None,
        require_qa: Optional[bool] = None, issue_number: Optional[int] = None,
        parent_issue: Optional[int] = None, offline: bool = False,
        allow_overlap: bool = False, tier: str = "standard",
    ) -> Tuple[bool, Optional[Ticket], str]:
        """Deterministically initiates a live feature or refactor slice."""
        if (blocked := self._check_slice_ready()) is not None:
            return blocked
        clean_name, eff_domain, ticket_id, branch_name = self._derive_slice_identity(name, track, target_file, domain)
        if (dup := self._early_identity_block(clean_name, branch_name, issue_number)) is not None:
            return dup
        return self._finish_admitted_slice(
            name, clean_name, eff_domain, ticket_id, branch_name, track, target_file,
            test_seam_command, allow_schema_migration, auto_lease_worktree, expected_files,
            spec_path, lavish_path, require_qa, issue_number, parent_issue, offline, allow_overlap,
            tier=tier,
        )
