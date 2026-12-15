#!/usr/bin/env python3
"""
Hermetic RED Contract Tests for Issue #22 S3 (Ecosystem Prompts, Docs, Agent Line
Budgets & Ontology Lock for Auto-Managed Cloudflare Quick Tunnel).
"""

import importlib
from pathlib import Path
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.brigade.models import Ticket  # noqa: E402
from tools.distill.state import check_line_budget  # noqa: E402
from tools.drift.models import (  # noqa: E402
    matches_tracked_paths,
    parse_canonical_domain_doc,
    parse_context_glossary,
)
from tools.drift.scanner import validate_ontology  # noqa: E402

TUNNEL_MODULES = (
    "tools/brigade/tunnel.py",
    "tools/brigade/tunnel_registry.py",
    "tools/brigade/tunnel_proxy.py",
    "tools/brigade/tunnel_proxy_guard.py",
    "tools/brigade/prototype_tunnel.py",
)


def _read_repo(rel_path: str) -> str:
    path = REPO_ROOT / rel_path
    assert path.is_file(), f"Missing expected file: {path}"
    return path.read_text(encoding="utf-8-sig")


# ---------------------------------------------------------------------------
# 1. Station Prompt Builders Surface Dual URLs + [PUBLIC PREVIEW]
# ---------------------------------------------------------------------------


def test_station_prompts_surface_local_url_and_public_preview_url() -> None:
    plan_mod = importlib.import_module("tools.brigade.station_prompts_plan")
    qa_mod = importlib.import_module("tools.brigade.station_prompts_qa")

    ticket = Ticket(
        ticket_id="TICK-FEAT-DEMO-UI",
        track="feature",
        domain="brigade",
        rule_id="DEMO",
        severity="NORMAL",
        target_file="tools/brigade/prototype.py",
        line_number=1,
        fingerprint="demo-ui",
        description="Demo UI feature",
        suggested_fix="Implement demo UI",
        lavish_path=".lavish/demo.html",
    )

    spec_prompt = plan_mod.build_spec_writer_prompt(ticket, "Add interactive demo panel", repo_path=REPO_ROOT)
    assert "local_url" in spec_prompt
    assert "public_url" in spec_prompt
    assert "[PUBLIC PREVIEW]" in spec_prompt

    qa_prompt = qa_mod.build_qa_prompt(
        user_scenario_en="Verify interactive demo panel",
        target_route="http://localhost:3000/demo",
        scenario_slug="demo_ui",
        repo_path=REPO_ROOT,
        ticket=ticket,
        lavish_path=".lavish/demo.html",
    )
    assert "local_url" in qa_prompt
    assert "public_url" in qa_prompt
    assert "[PUBLIC PREVIEW]" in qa_prompt


# ---------------------------------------------------------------------------
# 2. Agent Personas (<= 60 Lines Strict Budget) + Skills & Rules
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("rel_path", ["agents/spec-writer.md", "agents/qa-engineer.md"])
def test_agent_personas_document_public_preview_within_60_line_budget(rel_path: str) -> None:
    target = REPO_ROOT / rel_path
    text = _read_repo(rel_path)

    assert "[PUBLIC PREVIEW]" in text, f"{rel_path} must explicitly mention [PUBLIC PREVIEW]"
    assert "local_url" in text and "public_url" in text, (
        f"{rel_path} must surface both local_url and public_url dual-URL guidance"
    )

    ok, line_count, limit = check_line_budget(target, max_lines=60)
    assert ok is True, f"{rel_path} exceeded {limit}-line ceiling ({line_count} lines)"
    assert line_count <= 60


@pytest.mark.parametrize(
    "rel_path",
    [
        "skills/edge-orchestrator/SKILL.md",
        "skills/edge-brigade/SKILL.md",
        "rules/feature.md",
    ],
)
def test_skills_and_feature_rule_document_public_preview_and_no_tunnel(rel_path: str) -> None:
    text = _read_repo(rel_path)
    assert "[PUBLIC PREVIEW]" in text, f"{rel_path} must document [PUBLIC PREVIEW] dual-URL guidance"
    assert "--no-tunnel" in text, f"{rel_path} must document --no-tunnel opt-out flag"
    assert "local_url" in text and "public_url" in text, (
        f"{rel_path} must surface both local_url and public_url"
    )


# ---------------------------------------------------------------------------
# 3. Ontology Lock: CONTEXT.md, docs/brigade/DOMAIN.md & validate_ontology
# ---------------------------------------------------------------------------


def test_ontology_lock_for_managed_lavish_tunnel_and_zero_code_leaks() -> None:
    context_text = _read_repo("CONTEXT.md")
    context_globs, context_concepts = parse_context_glossary(context_text)

    assert "managed-lavish-tunnel" in context_concepts, (
        "CONTEXT.md Closed Concept Glossary must define 'managed-lavish-tunnel'"
    )
    matched = matches_tracked_paths(list(TUNNEL_MODULES), context_globs["brigade"])
    assert set(matched) == set(TUNNEL_MODULES), (
        f"CONTEXT.md brigade domain must map all tunnel modules; matched={matched}"
    )

    domain_doc = parse_canonical_domain_doc(
        _read_repo("docs/brigade/DOMAIN.md"),
        doc_path="docs/brigade/DOMAIN.md",
        fallback_domain="brigade",
    )
    assert "managed-lavish-tunnel" in domain_doc.concepts, (
        "docs/brigade/DOMAIN.md must list 'managed-lavish-tunnel' in Concepts"
    )
    assert "INV-BRIGADE-MANAGED-TUNNEL" in domain_doc.invariant_ids, (
        "docs/brigade/DOMAIN.md must define [INV-BRIGADE-MANAGED-TUNNEL] in Living Invariants"
    )

    report = validate_ontology(REPO_ROOT)
    assert not report.skipped
    assert not report.has_errors, f"validate_ontology reported errors: {report.issues}"
    assert report.issues == [], f"validate_ontology reported warnings/leaks: {report.issues}"

    indexed = set(report.invariant_index.get("INV-BRIGADE-MANAGED-TUNNEL", []))
    assert set(TUNNEL_MODULES).issubset(indexed), (
        f"report.invariant_index['INV-BRIGADE-MANAGED-TUNNEL'] missing tunnel modules: "
        f"expected {set(TUNNEL_MODULES)}, got {indexed}"
    )
