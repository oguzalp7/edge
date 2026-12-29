"""Deterministic 3-tier blast radius classifier for Edge Brigade slices (stdlib-only)."""

from typing import Any, Dict, List, Tuple

from tools.brigade.ship.danger_paths import _is_one_way_door_path, _is_refactor_auth_path
from tools.brigade.ship.paths import _norm_rel_path

VALID_SLICE_TIERS: Tuple[str, ...] = ("trivial", "standard", "critical")
_CRITICAL_E2E_TRIGGERS: Tuple[str, ...] = (
    "money_ledger_mutation",
    "auth_abac_boundary",
    "db_schema_migration_tx",
)
_CORE_CONTRACT_EXACT = frozenset({"context.md", "hooks.json", "tools/gate.py"})


def _is_core_contract_path(norm_path: str) -> bool:
    low = norm_path.lower()
    if low in _CORE_CONTRACT_EXACT:
        return True
    return low.startswith("docs/") and low.endswith("/domain.md")


def _evaluate_e2e_triggers(paths: List[str], spec_text: str, diff_text: str, is_live_rca: bool) -> List[str]:
    try:
        from tools.brigade.e2e_rubric import evaluate_e2e_rubric

        res = evaluate_e2e_rubric(paths=paths, spec_text=spec_text, diff_text=diff_text, is_live_rca=is_live_rca)
        return list(res.get("triggers") or [])
    except Exception:
        return []


def _collect_critical_path_reasons(norm_paths: List[str]) -> List[str]:
    reasons: List[str] = []
    for path in norm_paths:
        if _is_one_way_door_path(path):
            reasons.append(f"one_way_door_path:{path}")
        elif _is_refactor_auth_path(path):
            reasons.append(f"auth_path:{path}")
        elif _is_core_contract_path(path):
            reasons.append(f"core_contract_path:{path}")
    return reasons


def classify_slice_tier(
    paths: List[str],
    spec_text: str = "",
    diff_text: str = "",
    is_live_rca: bool = False,
) -> Dict[str, Any]:
    """Classify slice blast radius deterministically into trivial, standard, or critical."""
    norm_paths = [_norm_rel_path(p) for p in paths if str(p).strip()]
    triggers = _evaluate_e2e_triggers(norm_paths, spec_text, diff_text, is_live_rca)
    crit_reasons = _collect_critical_path_reasons(norm_paths)
    crit_triggers = [t for t in triggers if t in _CRITICAL_E2E_TRIGGERS]
    if crit_triggers:
        crit_reasons.extend(f"critical_e2e_trigger:{t}" for t in crit_triggers)
    if len(norm_paths) > 15:
        crit_reasons.append(f"large_file_count:{len(norm_paths)}")

    if crit_reasons:
        return {"tier": "critical", "reasons": crit_reasons, "triggers": triggers, "file_count": len(norm_paths)}
    if 1 <= len(norm_paths) <= 2 and not triggers:
        return {"tier": "trivial", "reasons": ["bounded_1_2_benign_files"], "triggers": [], "file_count": len(norm_paths)}
    std_reason = "empty_scope_default_standard" if not norm_paths else "standard_blast_radius"
    return {"tier": "standard", "reasons": [std_reason], "triggers": triggers, "file_count": len(norm_paths)}


def check_trivial_diff_bounds(changed_paths: List[str]) -> Tuple[bool, List[str]]:
    """Verify actual changed files stay within trivial bounds (1..2 benign files, 0 triggers)."""
    norm_paths = [_norm_rel_path(p) for p in changed_paths if str(p).strip()]
    if not norm_paths:
        return False, ["empty_diff_cannot_fast_track"]
    reasons: List[str] = []
    if len(norm_paths) > 2:
        reasons.append(f"exceeds_trivial_file_cap:{len(norm_paths)}")
    reasons.extend(_collect_critical_path_reasons(norm_paths))
    triggers = _evaluate_e2e_triggers(norm_paths, "", "", False)
    if triggers:
        reasons.extend(f"e2e_trigger:{t}" for t in triggers)
    return (len(reasons) == 0), reasons
