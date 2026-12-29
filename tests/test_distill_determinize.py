"""RED contract tests for Slice 2 edge-distill Determinize-First & Prose Demotion ([AC-01]..[AC-05])."""

import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


# =============================================================================
# [AC-01] Deterministic classify_determinizability Classifier
# =============================================================================


def test_ac01_classify_determinizability_routes_channels_and_prose_only() -> None:
    from tools.distill import lexical_gate

    assert hasattr(lexical_gate, "classify_determinizability"), (
        "tools.distill.lexical_gate must export classify_determinizability"
    )
    classify = lexical_gate.classify_determinizability

    # 1. gate_rule: banned syntax/APIs/type annotations/empty catch/bare except
    mode_gate, chan_gate, reason_gate = classify(
        "Never use bare except or empty catch blocks; require explicit return type and type annotation on public functions."
    )
    assert mode_gate == "DETERMINIZE_FIRST"
    assert chan_gate == "gate_rule"
    assert isinstance(reason_gate, str) and reason_gate.strip()

    # 2. linter: formatting / lint / AST style tools
    mode_lint, chan_lint, reason_lint = classify(
        "Enforce eslint no-explicit-any and prettier formatting, plus ruff unused import checks."
    )
    assert mode_lint == "DETERMINIZE_FIRST"
    assert chan_lint == "linter"
    assert isinstance(reason_lint, str) and reason_lint.strip()

    # 3. hook: lifecycle / tool / git guardrails
    mode_hook, chan_hook, reason_hook = classify(
        "Add a pre-commit hook to block git push to main and enforce worktree only edits."
    )
    assert mode_hook == "DETERMINIZE_FIRST"
    assert chan_hook == "hook"
    assert isinstance(reason_hook, str) and reason_hook.strip()

    # 4. test: repeatable behavioral / regression assertions
    mode_test, chan_test, reason_test = classify(
        "Always verify route rendering with a Playwright e2e test and regression test."
    )
    assert mode_test == "DETERMINIZE_FIRST"
    assert chan_test == "test"
    assert isinstance(reason_test, str) and reason_test.strip()

    # 5. PROSE_ONLY: purely judgmental / architectural guidance
    mode_prose, chan_prose, reason_prose = classify(
        "Prefer decomposing complex requirements into clear vertical slices before coding."
    )
    assert mode_prose == "PROSE_ONLY"
    assert chan_prose is None
    assert isinstance(reason_prose, str) and reason_prose.strip()

    # 6. Optional target_path parameter works cleanly
    mode_tp, chan_tp, _ = classify("Enforce strict file size and complexity ceiling", target_path="tools/gate.py")
    assert mode_tp == "DETERMINIZE_FIRST"
    assert chan_tp == "gate_rule"


# =============================================================================
# [AC-02] Backward-Compatible CandidateRule Schema & CandidatePool Wiring
# =============================================================================


def test_ac02_candidate_rule_backward_compat_from_dict_to_dict_and_to_toon() -> None:
    from tools.distill.models_candidates import CandidateRule

    # 1. Legacy JSON dict lacking new Slice 2 fields loads safely with defaults
    legacy_payload = {
        "candidate_id": "CAND-legacy01",
        "fingerprint": "0123456789abcdef",
        "rule_text": "Prefer cohesive vertical slices",
        "target_role": "coder",
        "scope_class": "PLUGIN_CANDIDATE",
        "stack_tokens_matched": [],
        "first_seen_at": "2026-01-01T00:00:00Z",
        "last_seen_at": "2026-01-01T00:00:00Z",
        "source_projects": ["/proj/a"],
        "occurrence_count": 1,
        "status": "INCUBATING",
        "evidence": [],
    }
    loaded = CandidateRule.from_dict(legacy_payload)
    assert loaded.enforcement_mode == "PROSE_ONLY"
    assert loaded.target_channel is None
    assert loaded.determinize_reason == ""

    prose_toon = loaded.to_toon()
    assert "mode=PROSE_ONLY" in prose_toon
    assert "channel=" not in prose_toon

    # 2. Determinizable candidate serializes cleanly via to_dict / from_dict / to_toon
    det_cand = CandidateRule(
        candidate_id="CAND-det00001",
        fingerprint="fedcba9876543210",
        rule_text="Forbid empty catch blocks in production code",
        target_role="coder",
        scope_class="PLUGIN_CANDIDATE",
        enforcement_mode="DETERMINIZE_FIRST",
        target_channel="gate_rule",
        determinize_reason="Matches banned syntax/empty-catch static gate heuristic",
    )
    as_dict = det_cand.to_dict()
    assert as_dict["enforcement_mode"] == "DETERMINIZE_FIRST"
    assert as_dict["target_channel"] == "gate_rule"
    assert as_dict["determinize_reason"]

    roundtrip = CandidateRule.from_dict(as_dict)
    assert roundtrip == det_cand

    det_toon = det_cand.to_toon()
    assert "mode=DETERMINIZE_FIRST" in det_toon
    assert "channel=gate_rule" in det_toon


def test_ac02_candidate_pool_record_populates_and_updates_determinize_fields(tmp_path: Path) -> None:
    from tools.distill.candidate_pool import CandidatePool

    cands_file = tmp_path / "candidates.json"
    pool = CandidatePool(candidates_file_override=cands_file)

    # 1. Brand-new determinizable candidate
    c_gate = pool.record_candidate(
        rule_text="Forbid empty catch and bare except handlers in production files",
        target_role="coder",
        project_path=str(tmp_path / "proj_a"),
    )
    assert c_gate.enforcement_mode == "DETERMINIZE_FIRST"
    assert c_gate.target_channel == "gate_rule"
    assert c_gate.determinize_reason.strip()

    # 2. Brand-new prose-only candidate
    c_prose = pool.record_candidate(
        rule_text="Prefer decomposing complex requirements into clear vertical slices before coding",
        target_role="spec_writer",
        project_path=str(tmp_path / "proj_a"),
    )
    assert c_prose.enforcement_mode == "PROSE_ONLY"
    assert c_prose.target_channel is None

    # 3. Persisted to disk and reloadable
    reloaded = {c.candidate_id: c for c in pool.load_candidates()}
    assert reloaded[c_gate.candidate_id].enforcement_mode == "DETERMINIZE_FIRST"
    assert reloaded[c_gate.candidate_id].target_channel == "gate_rule"
    assert reloaded[c_prose.candidate_id].enforcement_mode == "PROSE_ONLY"

    # 4. Updating a legacy persisted candidate (missing Slice 2 fields) populates determinize fields
    raw = json.loads(cands_file.read_text(encoding="utf-8"))
    for entry in raw["candidates"]:
        entry.pop("enforcement_mode", None)
        entry.pop("target_channel", None)
        entry.pop("determinize_reason", None)
    cands_file.write_text(json.dumps(raw, indent=2), encoding="utf-8")

    updated = pool.record_candidate(
        rule_text="Forbid empty catch and bare except handlers in production files",
        target_role="coder",
        project_path=str(tmp_path / "proj_b"),
    )
    assert updated.occurrence_count == 2
    assert updated.enforcement_mode == "DETERMINIZE_FIRST"
    assert updated.target_channel == "gate_rule"
    assert updated.determinize_reason.strip()


# =============================================================================
# [AC-03] CLI Surfacing (--determinize-only, --format json, toon, record output)
# =============================================================================


def test_ac03_cli_candidates_record_and_list_with_determinize_only_and_json(tmp_path: Path) -> None:
    from tools.distill import cli as distill_cli
    from tools.distill import state as distill_state

    cands_file = tmp_path / "cli_candidates.json"
    proj_dir = tmp_path / "demo_proj"
    proj_dir.mkdir()

    def _run_cli(argv: list[str]) -> tuple[int, str]:
        buf = io.StringIO()
        with (
            patch.object(distill_state, "_default_candidates_path", return_value=cands_file),
            redirect_stdout(buf),
        ):
            rc = distill_cli.main(argv)
        return rc, buf.getvalue()

    # 1. Record a determinizable candidate -> stdout reports mode & channel
    rc1, out1 = _run_cli([
        "candidates", "record",
        "--rule", "Forbid empty catch blocks and bare except in production code",
        "--role", "coder",
        "--project", str(proj_dir),
    ])
    assert rc1 == 0
    assert "DETERMINIZE_FIRST" in out1, f"record output missing enforcement_mode: {out1!r}"
    assert "gate_rule" in out1, f"record output missing target_channel: {out1!r}"

    # 2. Record a prose-only candidate
    rc2, out2 = _run_cli([
        "candidates", "record",
        "--rule", "Prefer decomposing complex requirements into clear vertical slices before coding",
        "--role", "spec_writer",
        "--project", str(proj_dir),
    ])
    assert rc2 == 0
    assert "PROSE_ONLY" in out2, f"record output missing PROSE_ONLY mode: {out2!r}"

    # 3. `candidates list --format json` includes enforcement_mode, target_channel, determinize_reason
    rc_all, out_all = _run_cli(["candidates", "list", "--format", "json"])
    assert rc_all == 0
    all_items = json.loads(out_all)
    assert len(all_items) == 2
    for item in all_items:
        assert "enforcement_mode" in item
        assert "target_channel" in item
        assert "determinize_reason" in item

    # 4. `candidates list --determinize-only --format json` filters strictly to DETERMINIZE_FIRST
    rc_det_json, out_det_json = _run_cli(["candidates", "list", "--determinize-only", "--format", "json"])
    assert rc_det_json == 0
    det_items = json.loads(out_det_json)
    assert len(det_items) == 1
    assert det_items[0]["enforcement_mode"] == "DETERMINIZE_FIRST"
    assert det_items[0]["target_channel"] == "gate_rule"

    # 5. `candidates list --determinize-only` (default TOON format) shows mode & channel and omits PROSE_ONLY
    rc_det_toon, out_det_toon = _run_cli(["candidates", "list", "--determinize-only"])
    assert rc_det_toon == 0
    assert "mode=DETERMINIZE_FIRST" in out_det_toon
    assert "channel=gate_rule" in out_det_toon
    assert "PROSE_ONLY" not in out_det_toon


# =============================================================================
# [AC-04] Skill & Reference Lenses Integration + Line Budget Compliance
# =============================================================================


def test_ac04_skill_and_reference_lenses_embed_determinize_first_and_prose_demotion_within_budget() -> None:
    from tools.distill.budget import check_line_budget
    from tools.distill import cli as distill_cli

    skill_text = (ROOT_DIR / "skills" / "edge-distill" / "SKILL.md").read_text(encoding="utf-8")
    assert "determinize-first" in skill_text.lower() or "determinize_first" in skill_text.lower(), (
        "skills/edge-distill/SKILL.md must embed Determinize-First check"
    )
    assert "prose demotion" in skill_text.lower(), (
        "skills/edge-distill/SKILL.md must document Prose Demotion"
    )

    refs_dir = ROOT_DIR / "skills" / "edge-distill" / "references"
    synth_text = (refs_dir / "synthesizer.md").read_text(encoding="utf-8")
    assert "determinize" in synth_text.lower() and "prose" in synth_text.lower(), (
        "references/synthesizer.md must embed Determinize-First / Prose Demotion"
    )

    div_text = (refs_dir / "divergent-lens.md").read_text(encoding="utf-8")
    assert "demot" in div_text.lower() and ("determinize" in div_text.lower() or "prose demotion" in div_text.lower()), (
        "references/divergent-lens.md must hunt for prose rules that can be demoted into deterministic checks"
    )

    judg_text = (refs_dir / "judgment-lens.md").read_text(encoding="utf-8")
    assert "PROSE_SMELL" in judg_text and "DETERMINIZE_FIRST" in judg_text, (
        "references/judgment-lens.md must flag mechanical rules as PROSE_SMELL -> DETERMINIZE_FIRST"
    )

    # All reference lenses <= 80L ([INV-DISTILL-LINE-BUDGET])
    for ref_file in sorted(refs_dir.glob("*.md")):
        line_count = len(ref_file.read_text(encoding="utf-8").splitlines())
        assert line_count <= 80, f"{ref_file.name} exceeded 80-line reference budget ({line_count}L)"

    # All core agents <= 60L & overlays <= 40L via check_line_budget and CLI check-budget
    ok, max_lines, limit = check_line_budget(ROOT_DIR)
    assert ok is True, f"Line budget failed: max={max_lines} > limit={limit}"
    with redirect_stdout(io.StringIO()):
        assert distill_cli.main(["check-budget", str(ROOT_DIR)]) == 0


# =============================================================================
# [AC-05] Ontology Updates (docs/distill/DOMAIN.md & CONTEXT.md)
# =============================================================================


def test_ac05_distill_ontology_registers_concepts_and_passes_zero_code_leaks() -> None:
    from tools.drift.domain_doc import parse_canonical_domain_doc
    from tools.drift.models import parse_context_v1_2
    from tools.drift.ontology_validator import validate_ontology

    context_text = (ROOT_DIR / "CONTEXT.md").read_text(encoding="utf-8-sig")
    meta = parse_context_v1_2(context_text)
    for concept in ("determinize-first-classifier", "prose-demotion"):
        assert concept in meta.concept_ids, f"CONTEXT.md missing closed concept '{concept}'"

    distill_doc = parse_canonical_domain_doc(
        (ROOT_DIR / "docs" / "distill" / "DOMAIN.md").read_text(encoding="utf-8-sig"),
        doc_path="docs/distill/DOMAIN.md",
        fallback_domain="distill",
    )
    for concept in ("determinize-first-classifier", "prose-demotion"):
        assert concept in distill_doc.concepts, (
            f"docs/distill/DOMAIN.md must reference closed concept '{concept}'"
        )

    report = validate_ontology(ROOT_DIR)
    assert report.skipped is False
    assert report.has_errors is False, f"Ontology errors: {report.issues}"
    assert report.issues == [], f"Expected 0 ontology issues (including CODE_LEAK_IN_DOMAIN_DOC), got: {report.issues}"
