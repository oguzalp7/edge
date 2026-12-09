"""RED contract and integration tests for Slice F4:
- F4a: Eliminate residual hardcoded `drizzle/` paths across 5 locations via `resolve_migration_paths`.
- F4b: Profile-gated Next.js App Router `force-dynamic` SSR guard.
"""

import inspect
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict
from unittest.mock import MagicMock

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools import gate_checks, gate_static, gate_ui_checks, rules as rules_mod
from tools.brigade import tasks_bridge
from tools.brigade.fsm import BrigadeFSM
from tools.brigade.models import Ticket
from tools.common import profiles as profiles_mod
from tools.gate import EdgeVerificationGate


def _write_text(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _write_drizzle_config(
    repo: Path,
    schema: str = "./src/db/schema/*",
    out: str = "./src/db/migrations",
) -> Path:
    return _write_text(
        repo / "drizzle.config.ts",
        (
            "export default {\n"
            f'  schema: "{schema}",\n'
            f'  out: "{out}",\n'
            "};\n"
        ),
    )


def _git(repo: Path, *args: str) -> None:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr}"


def _init_git_repo(repo: Path, files: Dict[str, str]) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "f4-test@example.com")
    _git(repo, "config", "user.name", "F4 Test")
    for rel, content in files.items():
        _write_text(repo / rel, content)
    _git(repo, "add", "-A")
    _git(repo, "commit", "--no-gpg-sign", "-m", "chore: initial commit")


def _commit_files(repo: Path, files: Dict[str, str], message: str) -> None:
    for rel, content in files.items():
        _write_text(repo / rel, content)
    _git(repo, "add", "-A")
    _git(repo, "commit", "--no-gpg-sign", "-m", message)


def _make_ticket(allow_schema_migration: bool = False, track: str = "core") -> Ticket:
    return Ticket(
        ticket_id="TICK-CORE-F4",
        track=track,
        domain="bookings",
        rule_id="RULE-DB-LEAK",
        severity="CRITICAL",
        target_file="src/actions/bookings.ts",
        line_number=10,
        fingerprint="fp-f4-migration",
        description="Extract booking repository queries",
        suggested_fix="Move DB queries to repository",
        branch_name="refactor/core-bookings",
        test_seam_command="npm run test:unit",
        allow_schema_migration=allow_schema_migration,
    )


def _stage_map(payload: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {str(stage["name"]): stage for stage in payload.get("stages", [])}


# =============================================================================
# F4a: Residual Hardcoded `drizzle/` Path Cleanup (5 locations)
# =============================================================================


def test_f4a_slice_start_interpolates_resolved_migration_paths(tmp_path: Path) -> None:
    custom_repo = tmp_path / "custom-slice-repo"
    _write_drizzle_config(custom_repo)

    fsm = BrigadeFSM(custom_repo)
    ok, ticket, msg = fsm.start_slice(
        name="bookings-cleanup",
        track="core",
        target_file="src/actions/bookings.ts",
        allow_schema_migration=False,
        auto_lease_worktree=False,
        offline=True,
    )
    assert ok is True, msg
    assert ticket is not None

    mig_constraints = [c for c in ticket.negative_constraints if "MigrationGate Invariant" in c]
    assert mig_constraints, f"Expected MigrationGate Invariant constraint in {ticket.negative_constraints}"
    constraint = mig_constraints[0]
    assert "src/db/schema/*" in constraint
    assert "src/db/migrations/*" in constraint
    assert "drizzle/" not in constraint
    assert "drizzle/*" not in constraint

    default_repo = tmp_path / "default-slice-repo"
    default_repo.mkdir(parents=True)
    default_fsm = BrigadeFSM(default_repo)
    ok_def, default_ticket, msg_def = default_fsm.start_slice(
        name="default-cleanup",
        track="core",
        target_file="src/actions/bookings.ts",
        allow_schema_migration=False,
        auto_lease_worktree=False,
        offline=True,
    )
    assert ok_def is True, msg_def
    assert default_ticket is not None
    default_mig = [c for c in default_ticket.negative_constraints if "MigrationGate Invariant" in c]
    assert default_mig
    assert "src/db/schema/*" in default_mig[0]
    assert "drizzle/" in default_mig[0] or "drizzle/*" in default_mig[0]


def test_f4a_triage_constraints_interpolate_resolved_migration_paths(tmp_path: Path) -> None:
    custom_repo = tmp_path / "custom-triage-repo"
    _write_drizzle_config(custom_repo)
    _write_text(
        custom_repo / ".edge" / "profile.json",
        json.dumps({"profile": "nextjs-drizzle-tailwind"}),
    )

    fsm = BrigadeFSM(custom_repo)
    constraints = fsm._build_triage_constraints([])

    mig_constraints = [c for c in constraints if "MigrationGate Invariant" in c]
    assert mig_constraints, f"Expected MigrationGate Invariant constraint in {constraints}"
    constraint = mig_constraints[0]
    assert "src/db/schema/*" in constraint
    assert "src/db/migrations/*" in constraint
    assert "drizzle/" not in constraint
    assert "drizzle/*" not in constraint

    default_repo = tmp_path / "default-triage-repo"
    default_repo.mkdir(parents=True)
    default_constraints = BrigadeFSM(default_repo)._build_triage_constraints([])
    default_mig = [c for c in default_constraints if "MigrationGate Invariant" in c]
    assert default_mig
    assert "src/db/schema/*" in default_mig[0]
    assert "drizzle/" in default_mig[0] or "drizzle/*" in default_mig[0]


def test_f4a_guards_entry_blocks_custom_migrations_and_preserves_default_drizzle(tmp_path: Path) -> None:
    custom_repo = tmp_path / "custom-guard-repo"
    _write_drizzle_config(custom_repo)

    fsm_custom = BrigadeFSM(custom_repo)
    locked_ticket = _make_ticket(allow_schema_migration=False, track="core")

    violated, msg, details = fsm_custom._check_migration_gate_violation(
        locked_ticket,
        ["src/actions/bookings.ts", "src/db/migrations/0009_init.sql"],
    )
    assert violated is True, "Custom drizzle.config.ts migration path must trigger MigrationGate violation"
    assert "MigrationGate" in msg
    assert "src/db/migrations/0009_init.sql" in details.get("schema_violations", [])

    clean_violated, _, _ = fsm_custom._check_migration_gate_violation(
        locked_ticket,
        ["src/actions/bookings.ts", "src/lib/bookings/repository.ts"],
    )
    assert clean_violated is False

    allowed_ticket = _make_ticket(allow_schema_migration=True, track="core")
    allowed_violated, _, _ = fsm_custom._check_migration_gate_violation(
        allowed_ticket,
        ["src/db/migrations/0009_init.sql"],
    )
    assert allowed_violated is False

    default_repo = tmp_path / "default-guard-repo"
    default_repo.mkdir(parents=True)
    fsm_default = BrigadeFSM(default_repo)
    default_violated, default_msg, default_details = fsm_default._check_migration_gate_violation(
        locked_ticket,
        ["drizzle/0001.sql"],
    )
    assert default_violated is True
    assert "MigrationGate" in default_msg
    assert "drizzle/0001.sql" in default_details.get("schema_violations", [])


def test_f4a_tasks_bridge_renders_dynamic_migration_paths_and_fallback(tmp_path: Path) -> None:
    render_sig = inspect.signature(tasks_bridge._render_refactor_ticket_md)
    assert "target_repo" in render_sig.parameters, (
        "_render_refactor_ticket_md must accept optional target_repo parameter"
    )

    custom_repo = tmp_path / "custom-ticket-repo"
    _write_drizzle_config(custom_repo)

    ok_custom, custom_path, _ = tasks_bridge.create_refactor_ticket(
        repo_path=custom_repo,
        slug="bookings-repo-split",
        track="core",
        target_rules=["RULE-DB-LEAK"],
        target_files=["src/actions/bookings.ts"],
        metric_targets={"db_leaks": 0},
        sync_tracker=False,
    )
    assert ok_custom is True
    custom_md = custom_path.read_text(encoding="utf-8")
    assert "src/db/schema/*" in custom_md
    assert "src/db/migrations/*" in custom_md
    assert "drizzle/*" not in custom_md
    assert "drizzle/" not in custom_md

    unconfigured_repo = tmp_path / "unconfigured-ticket-repo"
    unconfigured_repo.mkdir(parents=True)
    ok_default, default_path, _ = tasks_bridge.create_refactor_ticket(
        repo_path=unconfigured_repo,
        slug="default-repo-split",
        track="core",
        target_rules=["RULE-DB-LEAK"],
        target_files=["src/actions/bookings.ts"],
        metric_targets={"db_leaks": 0},
        sync_tracker=False,
    )
    assert ok_default is True
    default_md = default_path.read_text(encoding="utf-8")
    assert "src/db/schema/*" in default_md
    assert "drizzle/*" in default_md

    direct_custom_md = tasks_bridge._render_refactor_ticket_md(
        clean_slug="direct-custom",
        clean_track="core",
        ticket_id="TICK-CORE-DIRECT",
        rules=["RULE-DB-LEAK"],
        files=["src/actions/bookings.ts"],
        targets={"db_leaks": 0},
        door_type="two-way",
        issue_number=None,
        parent_issue=None,
        target_repo=custom_repo,
    )
    assert "src/db/migrations/*" in direct_custom_md
    assert "drizzle/*" not in direct_custom_md

    direct_none_md = tasks_bridge._render_refactor_ticket_md(
        clean_slug="direct-none",
        clean_track="core",
        ticket_id="TICK-CORE-NONE",
        rules=["RULE-DB-LEAK"],
        files=["src/actions/bookings.ts"],
        targets={"db_leaks": 0},
        door_type="two-way",
        issue_number=None,
        parent_issue=None,
        target_repo=None,
    )
    assert "src/db/schema/*" in direct_none_md
    assert "drizzle/*" in direct_none_md


def test_f4a_gate_checks_check_migration_gate_dynamic_and_backward_compat(tmp_path: Path) -> None:
    sig = inspect.signature(gate_checks.check_migration_gate)
    assert "target_repo" in sig.parameters, (
        "check_migration_gate must accept optional target_repo: Optional[Path] = None"
    )

    custom_repo = tmp_path / "custom-gate-checks-repo"
    _write_drizzle_config(custom_repo)

    res_custom = gate_checks.check_migration_gate(
        lambda _cmd: (0, "src/actions/bookings.ts\nsrc/db/migrations/0009_init.sql\n", ""),
        base_ref="HEAD~1",
        target_repo=custom_repo,
    )
    assert res_custom.passed is False
    assert "MigrationGate VIOLATION" in res_custom.message
    assert any("src/db/migrations/0009_init.sql" in d for d in res_custom.details)

    res_win_sep = gate_checks.check_migration_gate(
        lambda _cmd: (0, "src\\db\\migrations\\0010_idx.sql\n", ""),
        base_ref="HEAD~1",
        target_repo=custom_repo,
    )
    assert res_win_sep.passed is False
    assert any("src/db/migrations/0010_idx.sql" in d for d in res_win_sep.details)

    res_clean = gate_checks.check_migration_gate(
        lambda _cmd: (0, "src/actions/bookings.ts\nsrc/lib/bookings/repository.ts\n", ""),
        base_ref="HEAD~1",
        target_repo=custom_repo,
    )
    assert res_clean.passed is True

    # Backward-compatible calls without target_repo still block drizzle/* and src/db/schema/*
    res_compat_drizzle = gate_checks.check_migration_gate(
        lambda _cmd: (0, "drizzle/0001.sql\n", ""),
    )
    assert res_compat_drizzle.passed is False
    assert any("drizzle/0001.sql" in d for d in res_compat_drizzle.details)

    res_compat_schema = gate_checks.check_migration_gate(
        lambda _cmd: (0, "src/db/schema/users.ts\n", ""),
    )
    assert res_compat_schema.passed is False
    assert any("src/db/schema/users.ts" in d for d in res_compat_schema.details)


def test_f4a_gate_mixin_forwards_target_repo_to_check_migration_gate(tmp_path: Path) -> None:
    custom_repo = tmp_path / "custom-gate-mixin-repo"
    _write_drizzle_config(custom_repo)

    gate = EdgeVerificationGate(custom_repo)
    gate._run_cmd = MagicMock(return_value=(0, "src/db/migrations/0009_init.sql\n", ""))

    res = gate.check_migration_gate(base_ref="HEAD~1")
    assert res.passed is False, "EdgeVerificationGate.check_migration_gate must forward self.target_repo"
    assert "MigrationGate VIOLATION" in res.message
    assert any("src/db/migrations/0009_init.sql" in d for d in res.details)


def test_f4a_migration_matcher_avoids_dot_prefix_false_positives_and_normalizes_globs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticket = _make_ticket(allow_schema_migration=False, track="core")

    # 1. Default ("src/db/schema/*", "drizzle/*"): drizzle.config.ts MUST NOT be flagged,
    #    while drizzle/0001.sql, src/db/schema/users.ts, and single-file src/db/schema.ts ARE flagged.
    default_repo = tmp_path / "matcher-default-repo"
    default_repo.mkdir(parents=True)
    fsm_default = BrigadeFSM(default_repo)

    res_cfg = gate_checks.check_migration_gate(
        lambda _cmd: (0, "drizzle.config.ts\n", ""),
        target_repo=default_repo,
    )
    assert res_cfg.passed is True, f"drizzle.config.ts must not be flagged: {res_cfg.details}"
    cfg_violated, _, cfg_details = fsm_default._check_migration_gate_violation(
        ticket, ["drizzle.config.ts"]
    )
    assert cfg_violated is False, f"drizzle.config.ts must not be flagged: {cfg_details}"

    for expected_hit in ("drizzle/0001.sql", "src/db/schema/users.ts", "src/db/schema.ts"):
        res_hit = gate_checks.check_migration_gate(
            lambda _cmd, path=expected_hit: (0, f"{path}\n", ""),
            target_repo=default_repo,
        )
        assert res_hit.passed is False, f"Expected MigrationGate violation for {expected_hit}"
        hit_violated, _, hit_details = fsm_default._check_migration_gate_violation(
            ticket, [expected_hit]
        )
        assert hit_violated is True, f"Expected FSM violation for {expected_hit}"
        assert expected_hit in hit_details.get("schema_violations", [])

    # 2. Custom ("src/db/schema/*", "src/db/migrations/*"): sibling dot-prefix files MUST NOT be flagged,
    #    while src/db/migrations/0009_init.sql IS flagged.
    custom_repo = tmp_path / "matcher-custom-repo"
    _write_drizzle_config(custom_repo)
    fsm_custom = BrigadeFSM(custom_repo)

    for benign_file in ("src/db/migrations.md", "src/db/migrations.test.ts"):
        res_benign = gate_checks.check_migration_gate(
            lambda _cmd, path=benign_file: (0, f"{path}\n", ""),
            target_repo=custom_repo,
        )
        assert res_benign.passed is True, f"{benign_file} must not be flagged: {res_benign.details}"
        benign_violated, _, benign_details = fsm_custom._check_migration_gate_violation(
            ticket, [benign_file]
        )
        assert benign_violated is False, f"{benign_file} must not be flagged: {benign_details}"

    res_mig = gate_checks.check_migration_gate(
        lambda _cmd: (0, "src/db/migrations/0009_init.sql\n", ""),
        target_repo=custom_repo,
    )
    assert res_mig.passed is False
    mig_violated, _, mig_details = fsm_custom._check_migration_gate_violation(
        ticket, ["src/db/migrations/0009_init.sql"]
    )
    assert mig_violated is True
    assert "src/db/migrations/0009_init.sql" in mig_details.get("schema_violations", [])

    # 3. Globs containing "./" or Windows "\" normalize cleanly before matching.
    monkeypatch.setattr(
        "tools.brigade.nav.migrations.resolve_migration_paths",
        lambda _repo=None: ("./src/db/schema/*.ts", "src\\db\\migrations\\*.sql"),
    )
    for norm_hit in ("src/db/schema/users.ts", "src/db/migrations/0009.sql"):
        res_norm = gate_checks.check_migration_gate(
            lambda _cmd, path=norm_hit: (0, f"{path}\n", ""),
            target_repo=custom_repo,
        )
        assert res_norm.passed is False, f"Normalized glob must flag {norm_hit}"
        norm_violated, _, norm_details = fsm_custom._check_migration_gate_violation(
            ticket, [norm_hit]
        )
        assert norm_violated is True, f"Normalized FSM glob must flag {norm_hit}"
        assert norm_hit in norm_details.get("schema_violations", [])

    # 4. Empty string in glob tuple must not mispair or drop trailing globs in _check_migration_gate_violation.
    monkeypatch.setattr(
        "tools.brigade.nav.migrations.resolve_migration_paths",
        lambda _repo=None: ("", "src/db/migrations/*"),
    )
    empty_violated, _, empty_details = fsm_custom._check_migration_gate_violation(
        ticket, ["src/db/migrations/0009_init.sql"]
    )
    assert empty_violated is True
    assert "src/db/migrations/0009_init.sql" in empty_details.get("schema_violations", [])
    empty_benign_violated, _, _ = fsm_custom._check_migration_gate_violation(
        ticket, ["src/db/migrations.md"]
    )
    assert empty_benign_violated is False

    monkeypatch.setattr(
        "tools.brigade.nav.migrations.resolve_migration_paths",
        lambda _repo=None: ("", "src/db/migrations/*.sql"),
    )
    trailing_violated, _, trailing_details = fsm_custom._check_migration_gate_violation(
        ticket, ["src/db/migrations/0009.sql"]
    )
    assert trailing_violated is True, "Empty leading glob must not mispair or drop trailing glob"
    assert "src/db/migrations/0009.sql" in trailing_details.get("schema_violations", [])


# =============================================================================
# F4b: Profile-Gated Next.js App Router `force-dynamic` SSR Guard
# =============================================================================


def test_f4b_rules_defines_force_dynamic_patterns_and_registers_pack() -> None:
    assert hasattr(rules_mod, "NEXT_FORCE_DYNAMIC_EXPORT_PATTERN"), (
        "tools.rules must define NEXT_FORCE_DYNAMIC_EXPORT_PATTERN"
    )
    assert hasattr(rules_mod, "NEXT_SERVER_DB_IMPORT_PATTERN"), (
        "tools.rules must define NEXT_SERVER_DB_IMPORT_PATTERN"
    )

    export_pat = rules_mod.NEXT_FORCE_DYNAMIC_EXPORT_PATTERN
    db_pat = rules_mod.NEXT_SERVER_DB_IMPORT_PATTERN
    assert isinstance(export_pat, re.Pattern)
    assert isinstance(db_pat, re.Pattern)

    assert export_pat.search('export const dynamic = "force-dynamic";') is not None
    assert export_pat.search("export const dynamic = 'force-dynamic'") is not None
    assert export_pat.search('export const dynamic = "force-static";') is None

    assert db_pat.search('import { db } from "@/db";') is not None
    assert db_pat.search('import { repo } from "@/lib/bookings/repository";') is not None
    assert db_pat.search('import { eq } from "drizzle-orm";') is not None
    assert db_pat.search("const rows = await db.select().from(bookings);") is not None

    assert "NEXT_FORCE_DYNAMIC_EXPORT_PATTERN" in rules_mod.RULE_PACKS["nextjs-drizzle-tailwind"]
    assert "NEXT_FORCE_DYNAMIC_EXPORT_PATTERN" not in rules_mod.RULE_PACKS["core"]
    assert "NEXT_FORCE_DYNAMIC_EXPORT_PATTERN" not in rules_mod.RULE_PACKS["typescript"]


def test_f4b_nextjs_profile_json_enables_force_dynamic_pattern() -> None:
    nextjs_cfg = json.loads(
        (ROOT_DIR / "profiles" / "nextjs-drizzle-tailwind" / "profile.json").read_text(encoding="utf-8")
    )
    assert "NEXT_FORCE_DYNAMIC_EXPORT_PATTERN" in nextjs_cfg["rules"]["enabled_patterns"]

    ts_cfg = json.loads(
        (ROOT_DIR / "profiles" / "typescript" / "profile.json").read_text(encoding="utf-8")
    )
    assert "NEXT_FORCE_DYNAMIC_EXPORT_PATTERN" not in ts_cfg["rules"]["enabled_patterns"]


def test_f4b_profiles_capability_map_gates_force_dynamic(tmp_path: Path) -> None:
    assert profiles_mod._GATE_CAPABILITY_MAP.get("force_dynamic") == ("nextjs_app_router",), (
        "_GATE_CAPABILITY_MAP must map 'force_dynamic' to ('nextjs_app_router',)"
    )

    next_repo = tmp_path / "next-profile-repo"
    _write_text(next_repo / "next.config.ts", "export default {};\n")
    next_profiles = profiles_mod.resolve_active_profiles(next_repo)
    assert profiles_mod.is_stack_gate_enabled(next_profiles, "force_dynamic") is True

    ts_repo = tmp_path / "ts-profile-repo"
    _write_text(ts_repo / "tsconfig.json", "{}\n")
    ts_profiles = profiles_mod.resolve_active_profiles(ts_repo)
    assert profiles_mod.is_stack_gate_enabled(ts_profiles, "force_dynamic") is False

    pure_repo = tmp_path / "pure-profile-repo"
    pure_repo.mkdir(parents=True)
    pure_profiles = profiles_mod.resolve_active_profiles(pure_repo)
    assert profiles_mod.is_stack_gate_enabled(pure_profiles, "force_dynamic") is False

    none_repo = tmp_path / "explicit-none-repo"
    _write_text(none_repo / "next.config.ts", "export default {};\n")
    _write_text(none_repo / ".edge" / "profile.json", json.dumps({"profile": "none"}))
    none_profiles = profiles_mod.resolve_active_profiles(none_repo)
    assert profiles_mod.is_stack_gate_enabled(none_profiles, "force_dynamic") is False


@pytest.mark.parametrize(
    ("file_path", "content"),
    [
        (
            "src/app/(dashboard)/bookings/page.tsx",
            'import { db } from "@/db";\nexport default async function BookingsPage() { return <main>{String(!!db)}</main>; }\n',
        ),
        (
            "src/app/(dashboard)/bookings/page.tsx",
            'import { listBookings } from "@/lib/bookings/repository";\nexport default async function Page() { await listBookings(); return <div />; }\n',
        ),
        (
            "app/admin/layout.tsx",
            'import { eq } from "drizzle-orm";\nexport default async function AdminLayout({ children }: { children: React.ReactNode }) { return <section data-op={String(!!eq)}>{children}</section>; }\n',
        ),
        (
            "src/app/page.tsx",
            "export default async function HomePage() {\n  const rows = await db.select().from(bookings);\n  return <div>{rows.length}</div>;\n}\n",
        ),
        (
            "app/settings/page.tsx",
            "export default async function SettingsPage() {\n  const rows = await db.query.users.findMany();\n  return <div>{rows.length}</div>;\n}\n",
        ),
        (
            "src/app/reports/layout.tsx",
            "export default async function ReportsLayout({ children }: { children: React.ReactNode }) {\n  await db.execute(query);\n  return <main>{children}</main>;\n}\n",
        ),
        (
            "src\\app\\bookings\\page.tsx",
            'import { db } from "@/db";\nexport default async function Page() { return <div>{String(!!db)}</div>; }\n',
        ),
        (
            "src/app/bookings/page.tsx",
            'export const dynamic = "force-static";\nimport { db } from "@/db";\nexport default async function Page() { return <div>{String(!!db)}</div>; }\n',
        ),
    ],
    ids=[
        "src-app-route-group-page-imports-db",
        "src-app-route-group-page-imports-repository",
        "root-app-admin-layout-imports-drizzle-orm",
        "src-app-root-page-calls-db-select",
        "root-app-page-calls-db-query",
        "src-app-layout-calls-db-execute",
        "windows-backslash-page-imports-db",
        "force-static-does-not-satisfy-force-dynamic",
    ],
)
def test_f4b_find_missing_force_dynamic_flags_db_server_pages_and_layouts(
    file_path: str, content: str
) -> None:
    assert hasattr(gate_static, "find_missing_force_dynamic_violations"), (
        "tools.gate_static must define find_missing_force_dynamic_violations(file_path, content)"
    )

    violations = gate_static.find_missing_force_dynamic_violations(file_path, content)
    assert len(violations) >= 1, f"Expected force-dynamic violation for {file_path}"
    joined = "\n".join(violations)
    assert "force-dynamic" in joined


@pytest.mark.parametrize(
    ("file_path", "content"),
    [
        (
            "src/app/(dashboard)/bookings/page.tsx",
            'export const dynamic = "force-dynamic";\nimport { db } from "@/db";\nexport default async function Page() { return <div>{String(!!db)}</div>; }\n',
        ),
        (
            "app/admin/layout.tsx",
            "export const dynamic = 'force-dynamic';\nimport { listAdmin } from '@/lib/admin/repository';\nexport default async function Layout({ children }: { children: React.ReactNode }) { await listAdmin(); return <div>{children}</div>; }\n",
        ),
        (
            "src/app/(dashboard)/bookings/page.tsx",
            '"use client";\nimport type { BookingRow } from "@/lib/bookings/repository";\nexport default function ClientBookingsPage() { const rows: BookingRow[] = []; return <div>{rows.length}</div>; }\n',
        ),
        (
            "app/admin/layout.tsx",
            "'use client';\nimport type { SQL } from 'drizzle-orm';\nexport default function ClientAdminLayout({ children }: { children: React.ReactNode }) { const q: SQL | null = null; return <div data-q={String(q)}>{children}</div>; }\n",
        ),
        (
            "src/components/BookingCard.tsx",
            'import { listBookings } from "@/lib/bookings/repository";\nexport function BookingCard() { return <div data-fn={String(!!listBookings)} />; }\n',
        ),
        (
            "src/app/api/health/route.ts",
            'import { db } from "@/db";\nexport async function GET() { await db.select(); return Response.json({ ok: true }); }\n',
        ),
        (
            "src/app/about/page.tsx",
            "export default function AboutPage() {\n  return <main><h1>About Us</h1></main>;\n}\n",
        ),
        (
            "src/pages/page.tsx",
            'import { db } from "@/db";\nexport default function LegacyPage() { return <div>{String(!!db)}</div>; }\n',
        ),
    ],
    ids=[
        "double-quoted-force-dynamic-passes",
        "single-quoted-force-dynamic-layout-passes",
        "double-quoted-use-client-skipped",
        "single-quoted-use-client-layout-skipped",
        "non-page-component-skipped",
        "api-route-handler-skipped",
        "static-server-page-without-db-skipped",
        "non-app-router-pages-dir-skipped",
    ],
)
def test_f4b_find_missing_force_dynamic_passes_compliant_and_skips_non_targets(
    file_path: str, content: str
) -> None:
    assert hasattr(gate_static, "find_missing_force_dynamic_violations"), (
        "tools.gate_static must define find_missing_force_dynamic_violations(file_path, content)"
    )

    violations = gate_static.find_missing_force_dynamic_violations(file_path, content)
    assert violations == [], f"Expected no violations for {file_path}, got: {violations}"


def test_f4b_gate_ui_checks_check_force_dynamic_flags_and_passes(tmp_path: Path) -> None:
    assert hasattr(gate_ui_checks, "check_force_dynamic"), (
        "tools.gate_ui_checks must define check_force_dynamic(target_repo, run_cmd, base_ref=...)"
    )

    repo = tmp_path / "next-ui-check-repo"
    _init_git_repo(repo, {"next.config.ts": "export default {};\n", "README.md": "# Next App\n"})
    _commit_files(
        repo,
        {
            "src/app/page.tsx": (
                'import { db } from "@/db";\n'
                "export default async function HomePage() {\n"
                "  const rows = await db.select().from(bookings);\n"
                "  return <div>{rows.length}</div>;\n"
                "}\n"
            ),
            "app/admin/layout.tsx": (
                'import { getSummary } from "@/lib/admin/repository";\n'
                "export default async function AdminLayout({ children }: { children: React.ReactNode }) {\n"
                "  await getSummary();\n"
                "  return <section>{children}</section>;\n"
                "}\n"
            ),
        },
        "feat: add db-reading page and layout without force-dynamic",
    )

    gate = EdgeVerificationGate(repo)
    res_fail = gate_ui_checks.check_force_dynamic(repo, gate._run_cmd, base_ref="HEAD~1")
    assert res_fail.passed is False
    joined_fail = "\n".join(res_fail.details)
    assert "src/app/page.tsx" in joined_fail
    assert "app/admin/layout.tsx" in joined_fail

    _commit_files(
        repo,
        {
            "src/app/page.tsx": (
                'export const dynamic = "force-dynamic";\n'
                'import { db } from "@/db";\n'
                "export default async function HomePage() {\n"
                "  const rows = await db.select().from(bookings);\n"
                "  return <div>{rows.length}</div>;\n"
                "}\n"
            ),
            "app/admin/layout.tsx": (
                "export const dynamic = 'force-dynamic';\n"
                'import { getSummary } from "@/lib/admin/repository";\n'
                "export default async function AdminLayout({ children }: { children: React.ReactNode }) {\n"
                "  await getSummary();\n"
                "  return <section>{children}</section>;\n"
                "}\n"
            ),
        },
        "fix: export force-dynamic on db-reading page and layout",
    )
    res_pass = gate_ui_checks.check_force_dynamic(repo, gate._run_cmd, base_ref="HEAD~1")
    assert res_pass.passed is True


def test_f4b_edge_verification_gate_enforces_force_dynamic_on_nextjs_and_skips_non_nextjs(
    tmp_path: Path,
) -> None:
    assert hasattr(EdgeVerificationGate, "check_force_dynamic"), (
        "EdgeVerificationGate (via GateCheckMethodsMixin) must define check_force_dynamic"
    )

    db_page_missing_dynamic = (
        'import { listBookings } from "@/lib/bookings/repository";\n'
        "export default async function HomePage() {\n"
        "  const items = await listBookings();\n"
        "  return <main>{items.length}</main>;\n"
        "}\n"
    )
    db_page_with_dynamic = (
        'export const dynamic = "force-dynamic";\n'
        + db_page_missing_dynamic
    )

    # 1. Next.js repo: fails when missing force-dynamic, passes once added
    next_repo = tmp_path / "gate-next-repo"
    _init_git_repo(next_repo, {"next.config.ts": "export default {};\n", "README.md": "# Next\n"})
    _commit_files(next_repo, {"src/app/page.tsx": db_page_missing_dynamic}, "feat: add db page")

    next_gate = EdgeVerificationGate(next_repo)
    assert next_gate.run_all(base_ref="HEAD~1", is_refactor=False, skip_verification=True, track="all") is False

    payload_next = next_gate.run_all_structured(
        base_ref="HEAD~1", is_refactor=False, skip_verification=True, track="feature"
    )
    stages_next = _stage_map(payload_next)
    assert "Next.js Force-Dynamic SSR Guard" in stages_next
    assert stages_next["Next.js Force-Dynamic SSR Guard"]["passed"] is False
    assert payload_next["all_passed"] is False

    _commit_files(next_repo, {"src/app/page.tsx": db_page_with_dynamic}, "fix: add force-dynamic")
    assert next_gate.run_all(base_ref="HEAD~1", is_refactor=False, skip_verification=True, track="all") is True

    # 2. TypeScript-only repo (no Next.js capability): skips force-dynamic gate
    ts_repo = tmp_path / "gate-ts-repo"
    _init_git_repo(ts_repo, {"tsconfig.json": "{}\n", "README.md": "# TS\n"})
    _commit_files(ts_repo, {"src/app/page.tsx": db_page_missing_dynamic}, "feat: add ts page")

    ts_gate = EdgeVerificationGate(ts_repo)
    payload_ts = ts_gate.run_all_structured(
        base_ref="HEAD~1", is_refactor=False, skip_verification=True, track="all"
    )
    stages_ts = _stage_map(payload_ts)
    assert "Next.js Force-Dynamic SSR Guard" in stages_ts
    assert stages_ts["Next.js Force-Dynamic SSR Guard"]["passed"] is True
    assert stages_ts["Next.js Force-Dynamic SSR Guard"]["message"] == "Skipped (inactive profile)"
    assert ts_gate.run_all(base_ref="HEAD~1", is_refactor=False, skip_verification=True, track="all") is True

    # 3. Pure-core repo (no profiles): skips force-dynamic gate
    core_repo = tmp_path / "gate-core-repo"
    _init_git_repo(core_repo, {"README.md": "# Core\n"})
    _commit_files(core_repo, {"src/app/page.tsx": db_page_missing_dynamic}, "feat: add core page")

    core_gate = EdgeVerificationGate(core_repo)
    payload_core = core_gate.run_all_structured(
        base_ref="HEAD~1", is_refactor=False, skip_verification=True, track="all"
    )
    stages_core = _stage_map(payload_core)
    assert "Next.js Force-Dynamic SSR Guard" in stages_core
    assert stages_core["Next.js Force-Dynamic SSR Guard"]["passed"] is True
    assert stages_core["Next.js Force-Dynamic SSR Guard"]["message"] == "Skipped (inactive profile)"
    assert core_gate.run_all(base_ref="HEAD~1", is_refactor=False, skip_verification=True, track="all") is True

