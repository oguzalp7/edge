"""Examiner review finding and seal commands."""

import argparse

from tools.brigade.cli_ops._facade import open_brigade_fsm, resolve_symbol
from tools.brigade.models import ExaminerReceipt, ReviewFinding


def cmd_add_finding(args: argparse.Namespace) -> int:
    """Append a review finding to BrigadeState."""
    fsm, err_rc = open_brigade_fsm(args)
    if err_rc is not None:
        return err_rc
    finding = ReviewFinding(
        axis=args.axis, severity=args.severity.upper(), file_path=args.file,
        rule=args.rule, description=args.desc,
        suggested_fix=args.fix or "Remediate finding in code.", line_number=args.line,
    )
    fsm.state.review_findings.append(finding)
    fsm.save()
    print(f"✅ Added {args.severity.upper()} finding ({args.axis}) in {args.file}")
    return 0


def cmd_clear_findings(args: argparse.Namespace) -> int:
    """Clear all review findings from BrigadeState."""
    fsm, err_rc = open_brigade_fsm(args)
    if err_rc is not None:
        return err_rc
    count = len(fsm.state.review_findings)
    fsm.state.review_findings = []
    fsm.save()
    print(f"✅ Cleared {count} review findings.")
    return 0


def _validate_seal_review_inputs(args: argparse.Namespace) -> tuple[str, str, list[str]]:
    verdict = str(getattr(args, "verdict", "") or "").strip().upper()
    summary = str(getattr(args, "summary", "") or "").strip()
    if verdict not in ("PASS", "FAIL"):
        print(f"❌ Invalid verdict '{args.verdict}'. Expected PASS or FAIL.")
        return "", "", []
    if not summary:
        print("❌ Non-empty --summary is required to seal review.")
        return "", "", []
    raw_ev = getattr(args, "evidence_reviewed", "") or ""
    evidence = [e.strip() for e in raw_ev.split(",") if e.strip()]
    return verdict, summary, evidence


def _resolve_examiner_cid(args: argparse.Namespace, fsm: object) -> object:
    ex_cid = getattr(args, "examiner_cid", None)
    if ex_cid:
        return ex_cid
    stations = getattr(getattr(fsm, "state", None), "stations", {}) or {}
    if "examiner" in stations:
        return getattr(stations["examiner"], "conversation_id", None) or None
    return None


def cmd_seal_review(args: argparse.Namespace) -> int:
    """Seal 3-axis Examiner review verdict into BrigadeState."""
    verdict, summary, evidence = _validate_seal_review_inputs(args)
    if not verdict:
        return 1
    fsm, err_rc = open_brigade_fsm(args)
    if err_rc is not None:
        return err_rc
    ticket_id = fsm.state.active_ticket.ticket_id if fsm.state.active_ticket else None
    ex_cid = _resolve_examiner_cid(args, fsm)
    fsm.state.examiner_receipt = ExaminerReceipt(
        verdict=verdict, summary=summary, ticket_id=ticket_id, evidence_reviewed=evidence, examiner_cid=ex_cid,
    )
    fsm.save()
    print(f"✅ Examiner review sealed: [{verdict}] (ticket: {ticket_id or 'N/A'})")
    return 0
