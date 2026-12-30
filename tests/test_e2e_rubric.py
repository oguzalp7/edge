"""RED contract tests for Slice 3 6-Trigger E2E Rubric, brigade triage-e2e CLI, cli_guard, and Ontology ([AC-02], [AC-05])."""

import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


# =============================================================================
# [AC-02] Deterministic 6-Trigger Measurable E2E Rubric (tools/brigade/e2e_rubric.py)
# =============================================================================


def test_ac02_evaluate_e2e_rubric_all_six_triggers_independently() -> None:
    from tools.brigade.e2e_rubric import evaluate_e2e_rubric

    cases = [
        (
            "money_ledger_mutation",
            ["src/actions/checkout.ts"],
            "Process payment and mutate booking reservation ledger",
            "",
            False,
        ),
        (
            "multi_actor_handoff",
            ["src/services/workflow.ts"],
            "Multi-actor approval workflow with webhook callback handoff",
            "",
            False,
        ),
        (
            "auth_abac_boundary",
            ["src/middleware/auth.ts"],
            "Enforce tenant RBAC and ABAC permission boundary on login session",
            "",
            False,
        ),
        (
            "db_schema_migration_tx",
            ["drizzle/0004_add_orders.sql"],
            "Database schema migration executing multi-table transaction",
            "",
            False,
        ),
        (
            "client_server_state_sync",
            ["src/hooks/useSlots.ts"],
            "Fix optimistic update cache invalidation and page-reload race condition",
            "",
            False,
        ),
        (
            "live_production_rca",
            ["src/utils/format.ts"],
            "General utility adjustment",
            "",
            True,
        ),
    ]

    for expected_trigger, paths, spec_text, diff_text, is_live_rca in cases:
        res = evaluate_e2e_rubric(
            paths=paths,
            spec_text=spec_text,
            diff_text=diff_text,
            is_live_rca=is_live_rca,
        )
        assert res["e2e_required"] is True, f"Trigger '{expected_trigger}' must require E2E: {res}"
        assert expected_trigger in res["triggers"], f"Expected '{expected_trigger}' in {res['triggers']}"
        assert res["test_tier"] == "PLAYWRIGHT_E2E", f"Expected PLAYWRIGHT_E2E for {expected_trigger}, got {res}"
        assert res["golden_journey_rule"] == "append-to-existing-golden-journey"
        # Result must be cleanly JSON-serializable
        assert json.loads(json.dumps(res)) == res

    # Also verify live_production_rca fires from explicit spec_text marker even when is_live_rca=False
    rca_by_text = evaluate_e2e_rubric(
        paths=["src/utils/format.ts"],
        spec_text="Live production RCA regression fix for blank dashboard",
        is_live_rca=False,
    )
    assert rca_by_text["e2e_required"] is True
    assert "live_production_rca" in rca_by_text["triggers"]
    assert rca_by_text["test_tier"] == "PLAYWRIGHT_E2E"


def test_ac02_evaluate_e2e_rubric_zero_trigger_static_visual_and_unit_only_tiers() -> None:
    from tools.brigade.e2e_rubric import evaluate_e2e_rubric

    # 1. Pure UI/CSS change with 0 triggers -> STATIC_VISUAL_ONLY
    ui_res = evaluate_e2e_rubric(
        paths=["src/components/Badge.tsx", "src/app/globals.css"],
        spec_text="Adjust badge padding, typography, and border radius",
    )
    assert ui_res["e2e_required"] is False
    assert ui_res["triggers"] == []
    assert ui_res["test_tier"] == "STATIC_VISUAL_ONLY"

    # 2. Pure backend/utility refactor with 0 triggers -> UNIT_ONLY
    unit_res = evaluate_e2e_rubric(
        paths=["tools/common/strings.py"],
        spec_text="Extract string normalization helper function",
    )
    assert unit_res["e2e_required"] is False
    assert unit_res["triggers"] == []
    assert unit_res["test_tier"] == "UNIT_ONLY"


def test_ac02_brigade_triage_e2e_cli_json_and_spec_file(tmp_path: Path) -> None:
    from tools.brigade.cli_ops.parser import build_parser, dispatch_command

    parser = build_parser()
    spec_file = tmp_path / "slice_spec.md"
    spec_file.write_text("Enforce tenant ABAC permission boundary on login route.\n", encoding="utf-8")

    def _run_brigade(argv: list[str]) -> tuple[int, str]:
        args = parser.parse_args(argv)
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = dispatch_command(args.command, args)
        return rc, buf.getvalue().strip()

    # 1. Triggering spec file + --json -> exit 0 + valid PLAYWRIGHT_E2E payload
    rc, out = _run_brigade([
        "triage-e2e",
        str(tmp_path),
        "--files",
        "src/middleware/auth.ts,src/app/login/page.tsx",
        "--spec",
        str(spec_file),
        "--json",
    ])
    assert rc == 0
    payload = json.loads(out)
    assert payload["e2e_required"] is True
    assert "auth_abac_boundary" in payload["triggers"]
    assert payload["test_tier"] == "PLAYWRIGHT_E2E"
    assert payload["golden_journey_rule"] == "append-to-existing-golden-journey"

    # 2. --live-rca flag forces live_production_rca trigger
    rc_rca, out_rca = _run_brigade([
        "triage-e2e",
        str(tmp_path),
        "--files",
        "tools/common/helper.py",
        "--live-rca",
        "--json",
    ])
    assert rc_rca == 0
    rca_payload = json.loads(out_rca)
    assert rca_payload["e2e_required"] is True
    assert "live_production_rca" in rca_payload["triggers"]

    # 3. Non-triggering utility file -> UNIT_ONLY
    rc_unit, out_unit = _run_brigade([
        "triage-e2e",
        str(tmp_path),
        "--files",
        "tools/common/helper.py",
        "--spec",
        "Refactor pure string formatter",
        "--json",
    ])
    assert rc_unit == 0
    unit_payload = json.loads(out_unit)
    assert unit_payload["e2e_required"] is False
    assert unit_payload["test_tier"] == "UNIT_ONLY"


def test_ac02_cli_guard_allows_triage_e2e_for_planning_roles_and_qa_engineer() -> None:
    from tools.brigade.guard.cli_guard import _handle_brigade_cli_guard

    cmd_args = {"CommandLine": "brigade triage-e2e . --files src/auth.ts --json"}
    for role in ("SPEC_WRITER", "RESEARCHER", "SPEC_CRITIC", "QA_ENGINEER"):
        verdict = _handle_brigade_cli_guard("run_command", cmd_args, role)
        assert verdict is None, f"Role {role} must be allowed to invoke `brigade triage-e2e`, got: {verdict}"

    # Existing restriction preserved: SPEC_WRITER still cannot invoke start-slice
    denied = _handle_brigade_cli_guard(
        "run_command",
        {"CommandLine": "brigade start-slice --name foo ."},
        "SPEC_WRITER",
    )
    assert denied is not None and denied.get("decision") == "deny"


# =============================================================================
# [AC-05] Ontology Updates (CONTEXT.md & docs/quality-gates/DOMAIN.md)
# =============================================================================


def test_ac05_quality_gates_ontology_registers_e2e_concepts_with_zero_code_leaks() -> None:
    from tools.drift.domain_doc import parse_canonical_domain_doc
    from tools.drift.models import parse_context_v1_2
    from tools.drift.ontology_validator import validate_ontology

    context_text = (ROOT_DIR / "CONTEXT.md").read_text(encoding="utf-8-sig")
    meta = parse_context_v1_2(context_text)
    for concept in ("system-chrome-playwright", "e2e-trigger-rubric"):
        assert concept in meta.concept_ids, f"CONTEXT.md missing closed concept '{concept}'"

    qg_doc = parse_canonical_domain_doc(
        (ROOT_DIR / "docs" / "quality-gates" / "DOMAIN.md").read_text(encoding="utf-8-sig"),
        doc_path="docs/quality-gates/DOMAIN.md",
        fallback_domain="quality-gates",
    )
    for concept in ("system-chrome-playwright", "e2e-trigger-rubric"):
        assert concept in qg_doc.concepts, (
            f"docs/quality-gates/DOMAIN.md must reference closed concept '{concept}'"
        )

    report = validate_ontology(ROOT_DIR)
    assert report.skipped is False
    assert report.has_errors is False, f"Ontology errors: {report.issues}"
    assert report.issues == [], f"Expected 0 ontology issues (including CODE_LEAK_IN_DOMAIN_DOC), got: {report.issues}"


# =============================================================================
# [F1 / #80] Scoped E2E Rubric for Non-Web / Tooling / Docs Paths
# =============================================================================


def test_f1_evaluate_e2e_rubric_scopes_out_prose_triggers_for_non_web_paths() -> None:
    from tools.brigade.e2e_rubric import evaluate_e2e_rubric

    trigger_rich_prose = (
        "Enforce auth, policy, session, middleware, permission, tenant, payment, "
        "booking, webhook, schema migration, optimistic update, and cache invalidation "
        "terminology in internal tooling documentation and CLI contracts."
    )

    non_web_path_sets = [
        ["tools/brigade/fsm_ops/slice_start.py", "tests/test_e2e_rubric.py"],
        ["tools/common/strings.py", "README.md", "pyproject.toml"],
        [
            "scripts/check.sh",
            "scripts/helper.ps1",
            ".github/workflows/ci.yml",
            "config/settings.yaml",
            "notes.txt",
            "setup.cfg",
            "pytest.ini",
            "mypy.toml",
        ],
    ]
    for paths in non_web_path_sets:
        res = evaluate_e2e_rubric(paths=paths, spec_text=trigger_rich_prose)
        assert res["e2e_required"] is False, (
            f"Non-web/tooling paths {paths} must not trigger E2E from prose keywords: {res}"
        )
        assert res["triggers"] == [], f"Expected zero triggers for {paths}, got: {res}"
        assert res["test_tier"] == "UNIT_ONLY", f"Expected UNIT_ONLY for {paths}, got: {res}"
        assert res["golden_journey_rule"] == "append-to-existing-golden-journey"

    # Negative invariant: web-app backend/UI paths still trigger PLAYWRIGHT_E2E
    db_res = evaluate_e2e_rubric(
        paths=["src/db/schema/bookings.ts"],
        spec_text="Update bookings schema table",
    )
    assert db_res["e2e_required"] is True
    assert "money_ledger_mutation" in db_res["triggers"]
    assert db_res["test_tier"] == "PLAYWRIGHT_E2E"

    pay_res = evaluate_e2e_rubric(
        paths=["src/lib/payments/ledger.ts"],
        spec_text="Adjust ledger entry helper",
    )
    assert pay_res["e2e_required"] is True
    assert "money_ledger_mutation" in pay_res["triggers"]
    assert pay_res["test_tier"] == "PLAYWRIGHT_E2E"

    modal_res = evaluate_e2e_rubric(
        paths=["components/Modal.tsx"],
        spec_text="Enforce tenant auth policy permission check inside modal",
    )
    assert modal_res["e2e_required"] is True
    assert "auth_abac_boundary" in modal_res["triggers"]
    assert modal_res["test_tier"] == "PLAYWRIGHT_E2E"

    # Negative invariant: mixed tooling + web path still triggers PLAYWRIGHT_E2E
    mixed_res = evaluate_e2e_rubric(
        paths=["tools/brigade/fsm_ops/slice_start.py", "src/middleware/auth.ts"],
        spec_text="Coordinate auth middleware contract",
    )
    assert mixed_res["e2e_required"] is True
    assert "auth_abac_boundary" in mixed_res["triggers"]
    assert mixed_res["test_tier"] == "PLAYWRIGHT_E2E"

    # Negative invariant: empty paths with trigger prose still triggers PLAYWRIGHT_E2E
    empty_res = evaluate_e2e_rubric(
        paths=[],
        spec_text="Enforce tenant auth policy on login session middleware",
    )
    assert empty_res["e2e_required"] is True
    assert "auth_abac_boundary" in empty_res["triggers"]
    assert empty_res["test_tier"] == "PLAYWRIGHT_E2E"
