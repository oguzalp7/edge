"""Ship-prep submodule: render_sections."""

import re
from typing import List, Dict, Any, Optional, Tuple

from tools.brigade.ship.models import IndexChange, RealizationAudit, SpecDigest, SpecShipPlan
from tools.brigade.ship.numstat import NumstatSummary
from tools.brigade.ship.render_refactor import _format_refactor_summary_block


def _sanitize_table_cell(text: str, max_len: Optional[int] = None) -> str:
    collapsed = re.sub(r"\s+", " ", str(text).replace("\r\n", " ").replace("\n", " ").replace("\r", " ")).strip()
    escaped = collapsed.replace("|", "\\|")
    if max_len is not None and len(escaped) > max_len:
        trimmed = escaped[: max_len - 3].rstrip("\\")
        return f"{trimmed}..."
    return escaped

def _format_realization_subsection(audit: Optional[RealizationAudit]) -> List[str]:
    if not audit:
        return []
    lines = [
        "",
        "### Spec Expectations vs. Realization",
        (
            f"- **Files:** `{len(audit.realized_files)}` realized · "
            f"`{len(audit.untouched_expected_files)}` untouched expected · "
            f"`{len(audit.unplanned_extra_files)}` unplanned scope delta"
        ),
    ]
    if audit.file_tree_diff:
        lines.append(audit.file_tree_diff)
    if audit.criteria_rows:
        lines.extend([
            "| ID | Spec Expectation | Status | Realized Evidence / Notes |",
            "| :--- | :--- | :--- | :--- |",
        ])
        for row in audit.criteria_rows:
            exp_clean = _sanitize_table_cell(row["expectation"], max_len=120)
            ev_clean = _sanitize_table_cell(row["evidence"])
            lines.append(f"| `{row['id']}` | {exp_clean} | {row['status']} | {ev_clean} |")
    return lines


def _format_architecture_subsection(spec_digests: List[SpecDigest]) -> List[str]:
    mermaids: List[str] = []
    callstacks: List[str] = []
    for digest in spec_digests:
        mermaids.extend(digest.mermaid_blocks[:2])
        callstacks.extend(digest.callstack_blocks[:3])
    if not mermaids and not callstacks:
        return []
    lines = ["", "### Architecture & Call-Stack Flow"]
    for m_block in mermaids[:2]:
        lines.extend(["```mermaid", m_block, "```"])
    for c_block in callstacks[:3]:
        lines.extend(["```text", c_block, "```"])
    return lines


def _format_included_specs_subsection(included_plans: List[SpecShipPlan]) -> List[str]:
    if not included_plans:
        return []
    lines = ["", "### Included Specs & Realization"]
    for plan in included_plans:
        title = plan.spec_digest.title if plan.spec_digest and plan.spec_digest.title else plan.spec_slug
        audit = plan.realization_audit
        if audit is not None:
            stats = (
                f"{len(audit.actual_code_files)} code file(s), "
                f"{len(audit.realized_files)} realized / "
                f"{len(audit.untouched_expected_files)} untouched / "
                f"{len(audit.unplanned_extra_files)} unplanned"
            )
        else:
            stats = f"{len(plan.matched_files)} matched file(s)"
        proof_badge = f"✅ {len(plan.verified_proofs)} proof(s)" if plan.verified_proofs else "—"
        lines.append(f"- **{title}** (`{plan.spec_slug}`, branch `{plan.pr_branch}`): {stats} · QA: {proof_badge}")
    return lines


def _format_briefing_subsection(
    head_branch: str,
    base_branch: str,
    code_count: int,
    spec_digests: List[SpecDigest],
    gate_status: str = "",
    numstat: Optional[NumstatSummary] = None,
    door_type: str = "",
    included_plans: Optional[List[SpecShipPlan]] = None,
    audit: Optional[RealizationAudit] = None,
) -> List[str]:
    eff_numstat = numstat or NumstatSummary()
    if audit is not None and spec_digests:
        what = spec_digests[0].summary or spec_digests[0].title
    elif included_plans:
        what = f"{len(included_plans)} spec(s), {code_count} code file(s) (`{head_branch}` -> `{base_branch}`)"
    else:
        what = f"{code_count} code file(s) (`{head_branch}` -> `{base_branch}`)"
    lines = [
        "### 1-Minute Briefing",
        f"- **What changes:** {what}",
        f"- **Diff Split:** {eff_numstat.format_split_line()}",
    ]
    if gate_status:
        lines.append(f"- **Verification:** Gate `{gate_status}`")
    return lines


def _format_spec_digest_lines(
    spec_digests: List[SpecDigest],
    audit: Optional[RealizationAudit],
    included_plans: Optional[List[SpecShipPlan]],
) -> List[str]:
    if audit is None and included_plans:
        return []
    items = spec_digests[:1] if audit is not None else spec_digests
    return [
        f"- **Spec (`{d.path}`):** {d.title}" + (f" — {d.summary}" if d.summary else "")
        for d in items
    ]


def _format_summary_section(
    head_branch: str,
    base_branch: str,
    code_count: int,
    index_changes: List[IndexChange],
    context_terms: List[str],
    spec_digests: List[SpecDigest],
    audit: Optional[RealizationAudit] = None,
    included_plans: Optional[List[SpecShipPlan]] = None,
    refactor_receipts: Optional[List[Dict[str, Any]]] = None,
    door_type: str = "",
    blast_radius: Optional[Dict[str, Any]] = None,
    gate_status: str = "",
    numstat: Optional[NumstatSummary] = None,
) -> List[str]:
    lines = ["## Summary"]
    lines.extend(
        _format_briefing_subsection(
            head_branch, base_branch, code_count, spec_digests,
            gate_status=gate_status, numstat=numstat, door_type=door_type,
            included_plans=included_plans, audit=audit,
        )
    )
    lines.append(f"- **Branch:** `{head_branch}` -> `{base_branch}` ({code_count} code file(s) changed)")
    if index_changes:
        idx_summary = ", ".join(f"`{c.kind} {c.symbol}`" for c in index_changes[:8])
        lines.append(f"- **Navigation Index (`specs/INDEX.md`):** {idx_summary}")
    if context_terms:
        lines.append(f"- **Domain Vocabulary (`CONTEXT.md`):** {', '.join(context_terms)}")
    lines.extend(_format_spec_digest_lines(spec_digests, audit, included_plans))
    if refactor_receipts:
        lines.extend(_format_refactor_summary_block(refactor_receipts, door_type=door_type, blast_radius=blast_radius))
    lines.extend(_format_realization_subsection(audit))
    if audit is None and included_plans:
        lines.extend(_format_included_specs_subsection(included_plans))
    lines.extend(_format_architecture_subsection(spec_digests))
    return lines
