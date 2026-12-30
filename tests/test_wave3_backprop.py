"""RED contract tests for Wave 3 Back-Propagation Slice ([AC-01], [AC-02], [AC-03])."""

import io
import re
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path
from typing import Dict

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr}"
    return proc.stdout.strip()


def _init_git_repo(repo: Path, files: Dict[str, str], branch: str = "main") -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "checkout", "-B", branch)
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Edge Test")
    for rel, content in files.items():
        fp = repo / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "--no-gpg-sign", "-m", "chore: baseline")


def _commit_files(repo: Path, files: Dict[str, str], msg: str) -> None:
    for rel, content in files.items():
        fp = repo / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "--no-gpg-sign", "-m", msg)


# =============================================================================
# [AC-01] Auto E2E Verdict Persistence, Banner & QA Prompt Injection
# =============================================================================


def test_ac01_ticket_e2e_fields_backward_compatibility_and_roundtrip() -> None:
    from tools.brigade.models import Ticket

    # 1. Legacy Ticket JSON lacking E2E fields deserializes with safe defaults
    legacy_payload = {
        "ticket_id": "TICK-LEGACY-01",
        "track": "feature",
        "domain": "ui",
        "rule_id": "SLICE-LEGACY",
        "severity": "NORMAL",
        "target_file": "src/components/Badge.tsx",
        "line_number": 1,
        "fingerprint": "fp-legacy-01",
        "description": "Legacy slice without E2E fields",
        "suggested_fix": "Update badge styling",
    }
    legacy_ticket = Ticket.from_dict(legacy_payload)
    assert legacy_ticket.e2e_required is False
    assert legacy_ticket.e2e_triggers == []
    assert legacy_ticket.e2e_tier == "STATIC_VISUAL_ONLY"

    dumped = legacy_ticket.to_dict()
    assert dumped["e2e_required"] is False
    assert dumped["e2e_triggers"] == []
    assert dumped["e2e_tier"] == "STATIC_VISUAL_ONLY"

    # 2. Explicit E2E fields round-trip cleanly through to_dict() / from_dict()
    e2e_payload = {
        **legacy_payload,
        "ticket_id": "TICK-E2E-02",
        "e2e_required": True,
        "e2e_triggers": ["money_ledger_mutation", "auth_abac_boundary"],
        "e2e_tier": "PLAYWRIGHT_E2E",
    }
    roundtripped = Ticket.from_dict(Ticket.from_dict(e2e_payload).to_dict())
    assert roundtripped.e2e_required is True
    assert roundtripped.e2e_triggers == ["money_ledger_mutation", "auth_abac_boundary"]
    assert roundtripped.e2e_tier == "PLAYWRIGHT_E2E"


def test_ac01_start_slice_computes_and_persists_e2e_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.brigade.fsm import BrigadeFSM

    monkeypatch.setenv("EDGE_HOME", str(tmp_path / "edge_home"))
    repo = tmp_path / "e2e_start_slice_repo"
    spec_file = repo / "specs" / "billing_flow.md"
    _init_git_repo(
        repo,
        {
            "README.md": "# Repo\n",
            "specs/billing_flow.md": "Process payment checkout and mutate booking reservation ledger.\n",
        },
    )

    # 1. Triggering expected_files (auth path) -> PLAYWRIGHT_E2E persisted on disk
    fsm_auth = BrigadeFSM(repo, auto_resolve=False)
    fsm_auth.state.base_branch = "main"
    fsm_auth.save()
    ok1, tick1, msg1 = fsm_auth.start_slice(
        name="auth-boundary-check",
        track="feature",
        expected_files=["src/middleware/auth.ts"],
        auto_lease_worktree=False,
        tier="auto",
    )
    assert ok1 is True and tick1 is not None, msg1
    assert tick1.e2e_required is True
    assert "auth_abac_boundary" in tick1.e2e_triggers
    assert tick1.e2e_tier == "PLAYWRIGHT_E2E"

    reloaded = BrigadeFSM(repo, slice_id="auth-boundary-check", auto_resolve=False)
    assert reloaded.state.active_ticket is not None
    assert reloaded.state.active_ticket.e2e_required is True
    assert "auth_abac_boundary" in reloaded.state.active_ticket.e2e_triggers
    assert reloaded.state.active_ticket.e2e_tier == "PLAYWRIGHT_E2E"

    # 2. Triggering spec_path text with benign UI expected_files -> PLAYWRIGHT_E2E
    fsm_spec = BrigadeFSM(repo, auto_resolve=False)
    fsm_spec.state.base_branch = "main"
    ok2, tick2, msg2 = fsm_spec.start_slice(
        name="card-layout-update",
        track="feature",
        expected_files=["src/components/SummaryCard.tsx"],
        spec_path=str(spec_file),
        auto_lease_worktree=False,
        tier="auto",
    )
    assert ok2 is True and tick2 is not None, msg2
    assert tick2.e2e_required is True
    assert "money_ledger_mutation" in tick2.e2e_triggers
    assert tick2.e2e_tier == "PLAYWRIGHT_E2E"

    # 3. Pure non-triggering UI file -> STATIC_VISUAL_ONLY
    fsm_ui = BrigadeFSM(repo, auto_resolve=False)
    fsm_ui.state.base_branch = "main"
    ok3, tick3, msg3 = fsm_ui.start_slice(
        name="badge-padding-tweak",
        track="feature",
        expected_files=["src/components/Badge.tsx"],
        auto_lease_worktree=False,
        tier="auto",
    )
    assert ok3 is True and tick3 is not None, msg3
    assert tick3.e2e_required is False
    assert tick3.e2e_triggers == []
    assert tick3.e2e_tier == "STATIC_VISUAL_ONLY"

    # 4. Pure non-triggering backend utility file -> UNIT_ONLY
    fsm_unit = BrigadeFSM(repo, auto_resolve=False)
    fsm_unit.state.base_branch = "main"
    ok4, tick4, msg4 = fsm_unit.start_slice(
        name="string-helper-extract",
        track="feature",
        expected_files=["tools/common/strings.py"],
        auto_lease_worktree=False,
        tier="auto",
    )
    assert ok4 is True and tick4 is not None, msg4
    assert tick4.e2e_required is False
    assert tick4.e2e_triggers == []
    assert tick4.e2e_tier == "UNIT_ONLY"


def test_ac01_cmd_start_slice_banner_prints_slice_tier_and_e2e_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.brigade.cli_ops.parser import build_parser, dispatch_command
    from tools.brigade.fsm import BrigadeFSM

    monkeypatch.setenv("EDGE_WORKTREE_BACKEND", "git")
    monkeypatch.setenv("EDGE_HOME", str(tmp_path / "edge_home"))

    repo = tmp_path / "banner_repo"
    _init_git_repo(repo, {"README.md": "# Banner Test\n"})
    fsm = BrigadeFSM(repo, auto_resolve=False)
    fsm.state.base_branch = "main"
    fsm.save()

    parser = build_parser()

    def _run_start(argv: list[str]) -> tuple[int, str]:
        args = parser.parse_args(argv)
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = dispatch_command(args.command, args)
        return rc, buf.getvalue()

    # 1. Triggering slice: prints Slice Tier, E2E Verdict (PLAYWRIGHT_E2E + triggers + Golden Journey rule)
    rc1, out1 = _run_start([
        "start-slice",
        str(repo),
        "--name",
        "checkout-payment-flow",
        "--track",
        "feature",
        "--tier",
        "auto",
        "--expected-files",
        "src/actions/checkout.ts",
    ])
    assert rc1 == 0, f"cmd_start_slice failed: {out1}"
    assert "Slice Tier:" in out1, f"Initiation banner must print 'Slice Tier:':\n{out1}"
    assert "critical" in out1.lower(), f"Expected critical tier in banner:\n{out1}"
    assert "E2E Verdict:" in out1, f"Initiation banner must print 'E2E Verdict:':\n{out1}"
    assert "PLAYWRIGHT_E2E" in out1, f"Expected PLAYWRIGHT_E2E in banner:\n{out1}"
    assert "money_ledger_mutation" in out1, f"Expected matched trigger in banner:\n{out1}"
    assert (
        "append-to-existing-golden-journey" in out1.lower()
        or "golden journey" in out1.lower()
    ), f"Expected Golden Journey rule in banner when E2E is required:\n{out1}"

    # 2. Non-triggering utility slice: prints Slice Tier and UNIT_ONLY E2E Verdict
    rc2, out2 = _run_start([
        "start-slice",
        str(repo),
        "--name",
        "pure-formatter-helper",
        "--track",
        "feature",
        "--tier",
        "auto",
        "--expected-files",
        "tools/common/strings.py",
    ])
    assert rc2 == 0, f"cmd_start_slice failed: {out2}"
    assert "Slice Tier:" in out2, f"Initiation banner must print 'Slice Tier:':\n{out2}"
    assert "trivial" in out2.lower(), f"Expected trivial tier in banner:\n{out2}"
    assert "E2E Verdict:" in out2, f"Initiation banner must print 'E2E Verdict:':\n{out2}"
    assert "UNIT_ONLY" in out2, f"Expected UNIT_ONLY verdict in banner:\n{out2}"


def test_ac01_build_qa_prompt_injects_active_e2e_triggers_when_required() -> None:
    from tools.brigade.models import Ticket
    from tools.brigade.station_prompts_qa import build_qa_prompt

    e2e_ticket = Ticket(
        ticket_id="TICK-QA-E2E-1",
        track="feature",
        domain="checkout",
        rule_id="SLICE-CHECKOUT",
        severity="NORMAL",
        target_file="src/actions/checkout.ts",
        line_number=1,
        fingerprint="fp-checkout",
        description="Verify checkout payment ledger persistence",
        suggested_fix="Run Playwright E2E flow",
        branch_name="feat/checkout-e2e",
        e2e_required=True,
        e2e_triggers=["money_ledger_mutation", "auth_abac_boundary"],
        e2e_tier="PLAYWRIGHT_E2E",
    )
    prompt_e2e = build_qa_prompt(ticket=e2e_ticket, repo_path=ROOT_DIR)
    assert "money_ledger_mutation" in prompt_e2e, "QA prompt must inject active e2e_triggers"
    assert "auth_abac_boundary" in prompt_e2e, "QA prompt must inject all active e2e_triggers"
    assert "PLAYWRIGHT_E2E" in prompt_e2e, "QA prompt must surface PLAYWRIGHT_E2E tier"
    assert "@playwright/test" in prompt_e2e
    assert "CHROME_BIN" in prompt_e2e
    assert "trace: 'retain-on-failure'" in prompt_e2e

    static_ticket = Ticket(
        ticket_id="TICK-QA-STATIC-2",
        track="feature",
        domain="ui",
        rule_id="SLICE-BADGE",
        severity="NORMAL",
        target_file="src/components/Badge.tsx",
        line_number=1,
        fingerprint="fp-badge",
        description="Verify badge alignment",
        suggested_fix="Check visual spacing",
        branch_name="feat/badge-spacing",
        e2e_required=False,
        e2e_triggers=[],
        e2e_tier="STATIC_VISUAL_ONLY",
    )
    prompt_static = build_qa_prompt(ticket=static_ticket, repo_path=ROOT_DIR)
    assert "money_ledger_mutation" not in prompt_static
    assert "auth_abac_boundary" not in prompt_static


# =============================================================================
# [AC-02] Diff-Scoped Legacy Puppeteer Guard in Stage 4 (Observability Hygiene)
# =============================================================================


def test_ac02_rules_exports_legacy_puppeteer_pattern() -> None:
    from tools import rules as rules_mod

    assert hasattr(rules_mod, "LEGACY_PUPPETEER_PATTERN"), (
        "tools.rules must export LEGACY_PUPPETEER_PATTERN"
    )
    pat = rules_mod.LEGACY_PUPPETEER_PATTERN
    assert isinstance(pat, re.Pattern)

    should_match = (
        "import puppeteer from 'puppeteer-core';",
        'import puppeteer from "puppeteer-core";',
        "import { launch } from 'puppeteer';",
        'import puppeteer from "puppeteer";',
        "const puppeteer = require('puppeteer-core');",
        'const puppeteer = require("puppeteer-core");',
        "const puppeteer = require('puppeteer');",
        'const puppeteer = require("puppeteer");',
    )
    for sample in should_match:
        assert pat.search(sample) is not None, f"LEGACY_PUPPETEER_PATTERN failed to match: {sample!r}"

    should_not_match = (
        "import { test, expect } from '@playwright/test';",
        "const fs = require('node:fs');",
        "export const engine = 'playwright';",
    )
    for sample in should_not_match:
        assert pat.search(sample) is None, f"LEGACY_PUPPETEER_PATTERN falsely matched: {sample!r}"


def test_ac02_diff_scoped_legacy_puppeteer_guard_in_stage4_preserves_stage_indices(
    tmp_path: Path,
) -> None:
    from tools.gate import EdgeVerificationGate

    repo = tmp_path / "puppeteer_guard_repo"
    _init_git_repo(
        repo,
        {
            "scripts/legacy_smoke.mjs": (
                "import puppeteer from 'puppeteer-core';\n"
                "export function runLegacy() { return puppeteer ? 1 : 0; }\n"
            ),
            "scripts/legacy_check.cjs": (
                "const puppeteer = require('puppeteer');\n"
                "module.exports = { hasDriver: Boolean(puppeteer) };\n"
            ),
            "src/legacy_browser.ts": (
                'import puppeteer from "puppeteer-core";\n'
                "export function legacyInit(): boolean { return Boolean(puppeteer); }\n"
            ),
        },
    )

    gate = EdgeVerificationGate(repo)
    expected_feature_stages = [
        (0, "Ghost Root Directory Sanitizer Gate"),
        (1, "Navigation Check Gate"),
        (2, "Max CC Non-Regression Gate"),
        (3, "Mock Fallback Purity Gate"),
        (4, "Observability Hygiene Gate"),
        (5, "Python Type-Annotation Gate"),
        (6, "Type Escape Gate"),
        (7, "Shape Clone Gate"),
        (8, "Dual-Theme & A11y Heuristic Gate"),
        (9, "Next.js Force-Dynamic SSR Guard"),
    ]

    # 1. Editing non-puppeteer lines beside untouched legacy imports MUST PASS (zero false positives)
    _commit_files(
        repo,
        {
            "scripts/legacy_smoke.mjs": (
                "import puppeteer from 'puppeteer-core';\n"
                "export function runLegacy() { return puppeteer ? 1 : 0; }\n"
                "export function helperCount() { return 2; }\n"
            ),
            "scripts/legacy_check.cjs": (
                "const puppeteer = require('puppeteer');\n"
                "module.exports = { hasDriver: Boolean(puppeteer), version: 2 };\n"
            ),
            "src/legacy_browser.ts": (
                'import puppeteer from "puppeteer-core";\n'
                "export function legacyInit(): boolean { return Boolean(puppeteer); }\n"
                "export function addedClean(v: number): number { return v + 1; }\n"
            ),
            # Non-JS/TS files mentioning puppeteer-core must never trigger
            "docs/notes.md": "Migrate legacy scripts from 'puppeteer-core' to @playwright/test.\n",
            "tools/doc_note.py": (
                'def describe_migration() -> str:\n'
                '    return "replace require(\'puppeteer-core\') with playwright"\n'
            ),
        },
        "chore: clean additions beside untouched legacy puppeteer imports",
    )

    obs_clean = gate.check_observability_hygiene(base_ref="HEAD~1")
    assert obs_clean.passed is True, (
        f"Untouched legacy puppeteer imports must NOT fail Stage 4, got: {obs_clean}"
    )

    payload_clean = gate.run_all_structured(
        base_ref="HEAD~1",
        is_refactor=False,
        skip_verification=True,
        track="feature",
    )
    assert payload_clean["all_passed"] is True, f"Clean diff must pass gate: {payload_clean}"
    actual_stages = [(s["stage_num"], s["name"]) for s in payload_clean["stages"]]
    assert actual_stages == expected_feature_stages, (
        f"Existing tools/gate.py stage numbering/indices must be preserved! Got: {actual_stages}"
    )

    # 2. Newly added puppeteer / puppeteer-core imports across all 6 JS/TS/MJS/CJS extensions MUST FAIL
    _commit_files(
        repo,
        {
            "src/new_probe.ts": "import puppeteer from 'puppeteer-core';\nexport const p1 = Boolean(puppeteer);\n",
            "src/NewPanel.tsx": 'import puppeteer from "puppeteer";\nexport const Panel = (): boolean => Boolean(puppeteer);\n',
            "scripts/probe.js": "const p = require('puppeteer-core');\nmodule.exports = p;\n",
            "scripts/Widget.jsx": 'const p = require("puppeteer");\nexport default p;\n',
            "scripts/smoke.mjs": "import puppeteer from 'puppeteer-core';\nexport const run = () => Boolean(puppeteer);\n",
            "scripts/check.cjs": "const puppeteer = require('puppeteer-core');\nmodule.exports = puppeteer;\n",
        },
        "feat: introduce forbidden legacy puppeteer imports",
    )

    obs_bad = gate.check_observability_hygiene(base_ref="HEAD~1")
    assert obs_bad.passed is False, "Newly introduced puppeteer/puppeteer-core imports MUST fail Stage 4"
    bad_details = "\n".join(obs_bad.details)
    for offending in (
        "src/new_probe.ts",
        "src/NewPanel.tsx",
        "scripts/probe.js",
        "scripts/Widget.jsx",
        "scripts/smoke.mjs",
        "scripts/check.cjs",
    ):
        assert offending in bad_details, f"Missing offending file {offending} in Stage 4 details:\n{bad_details}"
    combined_bad = f"{obs_bad.message}\n{bad_details}"
    assert "@playwright/test" in combined_bad and "CHROME_BIN" in combined_bad, (
        f"Legacy puppeteer violation must include '@playwright/test' + 'CHROME_BIN' remediation hint:\n{combined_bad}"
    )

    payload_bad = gate.run_all_structured(
        base_ref="HEAD~1",
        is_refactor=False,
        skip_verification=True,
        track="feature",
    )
    assert payload_bad["all_passed"] is False
    assert [(s["stage_num"], s["name"]) for s in payload_bad["stages"]] == expected_feature_stages
    assert payload_bad["stages"][4]["passed"] is False

    # 3. Untracked new .mjs script importing puppeteer-core MUST FAIL
    _commit_files(
        repo,
        {
            "src/new_probe.ts": "export const p1: boolean = true;\n",
            "src/NewPanel.tsx": "export const Panel = (): boolean => true;\n",
            "scripts/probe.js": "module.exports = true;\n",
            "scripts/Widget.jsx": "export default true;\n",
            "scripts/smoke.mjs": "export const run = () => true;\n",
            "scripts/check.cjs": "module.exports = true;\n",
        },
        "fix: remove legacy puppeteer imports",
    )
    (repo / "scripts" / "untracked_smoke.mjs").write_text(
        "import puppeteer from 'puppeteer-core';\nexport const run = () => Boolean(puppeteer);\n",
        encoding="utf-8",
    )
    obs_untracked = gate.check_observability_hygiene(base_ref="HEAD")
    assert obs_untracked.passed is False, "Untracked .mjs file importing puppeteer-core must fail Stage 4"
    untracked_text = f"{obs_untracked.message}\n" + "\n".join(obs_untracked.details)
    assert "scripts/untracked_smoke.mjs" in untracked_text
    assert "@playwright/test" in untracked_text and "CHROME_BIN" in untracked_text


# =============================================================================
# [AC-03] Orchestrator Skill & Self-Ontology Cleanliness
# =============================================================================


def test_ac03_orchestrator_skill_and_ontology_clean() -> None:
    from tools.drift.ontology_validator import validate_ontology

    orch_skill = (ROOT_DIR / "skills" / "edge-orchestrator" / "SKILL.md").read_text(encoding="utf-8")
    orch_low = orch_skill.lower()

    assert "triage-e2e" in orch_low, (
        "skills/edge-orchestrator/SKILL.md must document `brigade triage-e2e`"
    )
    assert "/compact" in orch_low, (
        "skills/edge-orchestrator/SKILL.md must document the `/compact` Stale-Elephant Rotation rule"
    )
    assert "stale" in orch_low and "kill" in orch_low and "add" in orch_low and "agents/" in orch_low, (
        "skills/edge-orchestrator/SKILL.md must explain Stale-Elephant Rotation (`kill` + fresh `add` to reload `agents/*.md`)"
    )

    report = validate_ontology(ROOT_DIR)
    assert report.skipped is False
    assert report.has_errors is False, f"Ontology errors: {report.issues}"
    assert report.issues == [], (
        f"Expected 0 ontology errors/warnings (0 CODE_LEAK_IN_DOMAIN_DOC), got: {report.issues}"
    )
