"""Ship-prep submodule: realization."""

from typing import List, Dict, Any, Optional, Tuple
import re

from tools.brigade.ship.models import RealizationAudit, SpecDigest, SpecShipPlan
from tools.brigade.ship.paths import _is_evidence_artifact_path, _normalize_display_path
from tools.brigade.ship.realization_intent import _build_file_tree_diff, _classify_audit_files


def _proof_path(proof: Dict[str, Any]) -> str:
    raw = str(proof.get("path") or "").strip()
    if raw:
        return raw.replace("\\", "/")
    slug = str(proof.get("slug") or "proof").strip()
    return f".edge/qa/proofs/{slug}.json"


def _proof_checklist_haystack(proof: Dict[str, Any]) -> str:
    dc = proof.get("directives_checklist")
    if isinstance(dc, dict):
        return "\n".join(f"{k}: {v}" for k, v in dc.items()).lower()
    if isinstance(dc, list):
        return "\n".join(str(item) for item in dc).lower()
    return ""


def _proof_action_haystack(proof: Dict[str, Any]) -> str:
    parts: List[str] = []
    parts.extend(str(a) for a in proof.get("user_actions_executed", []) or [])
    parts.extend(str(u) for u in proof.get("visited_urls", []) or [])
    db_cc = proof.get("db_crosscheck")
    if isinstance(db_cc, dict):
        parts.extend(str(k) for k in db_cc.keys())
    return "\n".join(parts).lower()


def _tokens_overlap(crit_id: str, exp_text: str, haystack: str) -> bool:
    if crit_id.lower() in haystack:
        return True
    words = [w for w in re.findall(r"[a-z0-9]{4,}", exp_text.lower())]
    if not words:
        return False
    hits = sum(1 for w in words if w in haystack)
    return hits >= min(2, len(words))


def _matching_proof_paths(
    crit_id: str, exp: str, verified_proofs: List[Dict[str, Any]], use_actions: bool = False
) -> List[str]:
    paths: List[str] = []
    for proof in verified_proofs:
        hay = _proof_action_haystack(proof) if use_actions else _proof_checklist_haystack(proof)
        if hay and _tokens_overlap(crit_id, exp, hay):
            p_path = _proof_path(proof)
            if p_path not in paths:
                paths.append(p_path)
        if len(paths) >= 2:
            break
    return paths


def _matching_code_paths(crit_id: str, exp: str, candidate_paths: List[str]) -> List[str]:
    words = [w for w in re.findall(r"[a-z0-9]{4,}", exp.lower())]
    scored: List[Tuple[int, str]] = []
    for path in candidate_paths:
        low = path.lower()
        score = (2 if crit_id.lower() in low else 0) + sum(1 for w in words if w in low)
        if score > 0:
            scored.append((score, path))
    scored.sort(key=lambda item: (-item[0], item[1]))
    chosen = [path for _, path in scored[:2]]
    if chosen:
        return chosen
    return candidate_paths[:2]


def _format_cited_paths(paths: List[str]) -> str:
    return ", ".join(f"`{p}`" for p in paths[:2])


def _match_proof_row(
    cid: str, exp: str, verified_proofs: List[Dict[str, Any]]
) -> Optional[Dict[str, str]]:
    for use_actions in (False, True):
        paths = _matching_proof_paths(cid, exp, verified_proofs, use_actions=use_actions)
        if paths:
            return {"id": cid, "expectation": exp, "status": "✅ Verified", "evidence": _format_cited_paths(paths)}
    return None


def _evaluate_single_criterion(
    crit: Dict[str, str],
    verified_proofs: List[Dict[str, Any]],
    candidate_paths: List[str],
    code_haystack: str,
    has_pass_seal: bool,
    examiner_paths: List[str],
) -> Dict[str, str]:
    cid = crit["id"]
    exp = crit.get("expectation") or crit.get("title") or cid
    proof_row = _match_proof_row(cid, exp, verified_proofs)
    if proof_row is not None:
        return proof_row
    seal_paths = examiner_paths or candidate_paths
    if has_pass_seal and seal_paths:
        cited = _matching_code_paths(cid, exp, seal_paths)
        return {"id": cid, "expectation": exp, "status": "✅ Verified", "evidence": _format_cited_paths(cited)}
    if _tokens_overlap(cid, exp, code_haystack) and candidate_paths:
        cited = _matching_code_paths(cid, exp, candidate_paths)
        return {"id": cid, "expectation": exp, "status": "☑️ Implemented", "evidence": _format_cited_paths(cited)}
    return {"id": cid, "expectation": exp, "status": "⚠️ Unverified", "evidence": "Unverified — check diff"}


def _build_criteria_rows(
    digest: Optional[SpecDigest],
    plan: SpecShipPlan,
    examiner_receipt: Optional[Dict[str, Any]],
    actual_code_files: List[str],
    realized_files: List[str],
) -> List[Dict[str, str]]:
    if not digest or not digest.acceptance_criteria:
        return []
    has_pass = bool(examiner_receipt and str(examiner_receipt.get("verdict") or "").upper() == "PASS")
    candidate_paths = realized_files or actual_code_files
    examiner_paths = [
        _normalize_display_path(str(p)).lstrip("/")
        for p in (examiner_receipt.get("evidence_reviewed") or [])
        if str(p).strip()
    ] if examiner_receipt else []
    code_parts = [*candidate_paths, *(f"{c.kind} {c.symbol}" for c in plan.index_changes)]
    if examiner_receipt:
        code_parts.append(str(examiner_receipt.get("summary") or ""))
    code_haystack = "\n".join(code_parts).lower()
    return [
        _evaluate_single_criterion(
            c, plan.verified_proofs, candidate_paths, code_haystack, has_pass, examiner_paths
        )
        for c in digest.acceptance_criteria
    ]


def _extract_actual_code_files(matched_files: List[str]) -> List[str]:
    actual: List[str] = []
    for raw_path in matched_files:
        if _is_evidence_artifact_path(raw_path):
            continue
        norm = _normalize_display_path(raw_path).lstrip("/")
        if norm and norm not in actual:
            actual.append(norm)
    return actual


def compute_realization_audit(
    plan: SpecShipPlan,
    digest: Optional[SpecDigest],
    examiner_receipt: Optional[Dict[str, Any]],
) -> RealizationAudit:
    """Computes code-only file counts, expected vs. actual file diff, and AC/IC criteria matrix."""
    actual_code_files = _extract_actual_code_files(plan.matched_files)
    realized, untouched, unplanned = _classify_audit_files(plan, actual_code_files)
    file_tree_diff = _build_file_tree_diff(realized, unplanned, untouched)
    criteria_rows = _build_criteria_rows(digest, plan, examiner_receipt, actual_code_files, realized)
    return RealizationAudit(
        actual_code_files=actual_code_files,
        realized_files=realized,
        untouched_expected_files=untouched,
        unplanned_extra_files=unplanned,
        file_tree_diff=file_tree_diff,
        criteria_rows=criteria_rows,
    )
