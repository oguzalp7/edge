"""Ship-prep submodule: brigade_snapshot."""

from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple
import json

from tools.brigade.models import BrigadeState, Ticket
from tools.brigade.slice_store import list_active_slices
from tools.brigade.tasks_bridge import resolve_target_repo_root
from tools.brigade.ship.constants import _TICKET_RE

def _resolve_entry_ticket_id(entry: Any, rec_raw: Dict[str, Any]) -> Optional[str]:
    tid = rec_raw.get("ticket_id") or entry.details.get("ticket_id")
    if tid:
        return str(tid).strip()
    m = _TICKET_RE.search(entry.message or "")
    return m.group(1) if m else None


def _extract_examiner_receipts_by_ticket(state: BrigadeState) -> Dict[str, Dict[str, Any]]:
    """Recovers per-ticket ExaminerReceipt dicts from history entries and active examiner_receipt."""
    receipts: Dict[str, Dict[str, Any]] = {}
    for entry in state.history:
        details = entry.details if isinstance(entry.details, dict) else {}
        rec_raw = details.get("examiner_receipt")
        if not isinstance(rec_raw, dict):
            continue
        tid = _resolve_entry_ticket_id(entry, rec_raw)
        if tid:
            receipts[tid] = dict(rec_raw)
    if state.examiner_receipt:
        rec_dict = state.examiner_receipt.to_dict()
        fallback_tid = state.active_ticket.ticket_id if state.active_ticket else None
        tid = rec_dict.get("ticket_id") or fallback_tid
        if tid:
            receipts[str(tid)] = rec_dict
    return receipts


def _extract_gate_status(state: BrigadeState) -> str:
    for entry in reversed(state.history):
        if entry.from_state == "GATE" or entry.to_state == "GATE":
            status_word = "PASSED" if entry.success else "FAILED"
            return f"{status_word} ({entry.message})"
    return "No GATE transition logged"


def _load_slice_states_readonly(root: Path) -> List[BrigadeState]:
    states: List[BrigadeState] = []
    for rec in list_active_slices(root):
        try:
            states.append(BrigadeState.from_dict(rec))
        except Exception:
            continue
    return states


def _fold_slice_state(
    st: BrigadeState,
    ticket: Optional[Ticket],
    receipt_dict: Optional[Dict[str, Any]],
    gate_status: str,
    receipts_by_ticket: Dict[str, Dict[str, Any]],
) -> Tuple[Optional[Ticket], Optional[Dict[str, Any]], str]:
    receipts_by_ticket.update(_extract_examiner_receipts_by_ticket(st))
    if ticket is None and st.active_ticket is not None:
        ticket = st.active_ticket
    if receipt_dict is None and st.examiner_receipt is not None:
        receipt_dict = st.examiner_receipt.to_dict()
    if gate_status == "No GATE transition logged":
        candidate_gate = _extract_gate_status(st)
        if candidate_gate != "No GATE transition logged":
            gate_status = candidate_gate
    return ticket, receipt_dict, gate_status


def _merge_slice_snapshots(
    base_state: BrigadeState,
    slice_states: List[BrigadeState],
) -> Tuple[Optional[Ticket], Optional[Dict[str, Any]], str, Dict[str, Dict[str, Any]]]:
    receipts_by_ticket = _extract_examiner_receipts_by_ticket(base_state)
    ticket: Optional[Ticket] = base_state.active_ticket
    receipt_dict: Optional[Dict[str, Any]] = (
        base_state.examiner_receipt.to_dict() if base_state.examiner_receipt else None
    )
    gate_status = _extract_gate_status(base_state)
    for st in slice_states:
        ticket, receipt_dict, gate_status = _fold_slice_state(st, ticket, receipt_dict, gate_status, receipts_by_ticket)
    if not receipt_dict and receipts_by_ticket:
        receipt_dict = list(receipts_by_ticket.values())[-1]
    return ticket, receipt_dict, gate_status, receipts_by_ticket


def _load_brigade_history_snapshot(
    repo: Path,
) -> Tuple[Optional[Ticket], Optional[Dict[str, Any]], str, Dict[str, Dict[str, Any]]]:
    state_file = repo / ".edge" / "brigade.json"
    if not state_file.is_file():
        common_root = resolve_target_repo_root(repo)
        alt_file = common_root / ".edge" / "brigade.json"
        if alt_file.is_file():
            state_file = alt_file
        else:
            root = common_root
            slice_states = _load_slice_states_readonly(root)
            if not slice_states:
                return None, None, "Not recorded", {}
            return _merge_slice_snapshots(BrigadeState(repo_path=str(root)), slice_states)
    root = state_file.parent.parent
    try:
        raw = json.loads(state_file.read_text(encoding="utf-8"))
        state = BrigadeState.from_dict(raw)
    except Exception:
        return None, None, "Unreadable .edge/brigade.json", {}
    slice_states = _load_slice_states_readonly(root)
    return _merge_slice_snapshots(state, slice_states)


def _load_brigade_snapshot(repo: Path) -> Tuple[Optional[Ticket], Optional[Dict[str, Any]], str]:
    ticket, receipt_dict, gate_status, _ = _load_brigade_history_snapshot(repo)
    return ticket, receipt_dict, gate_status
