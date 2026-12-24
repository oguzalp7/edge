#!/usr/bin/env python3
"""RED Contract Tests for Issue #23: SHA-256-Pinned Allowlist & Public Auth Refutation.

Covers specification in board #38 + refinements in board #39:
1. `.edge/security/allowlist.json` (`tools/brigade/security/allowlist.py`):
   - `AllowlistEntry`, `load_allowlist` (accepts canonical `{"version":...,"entries":[...]}`
     envelope AND bare `[...]` JSON array; fail-closed on malformed JSON or invalid entries),
     `find_stale_allowlisted_files`, `apply_allowlist`, `add_allowlist_entry`.
   - Exact 5-tuple matching (`id`, `file`, `file_sha256`, `attack_class`, `sink`) downgrading
     matched findings to `verdict="rejected"`, `severity=None`,
     `rejection_reason="Allowlisted (SHA-256 verified): <reason>"`, setting `report.passed=True`
     and skipping `triage_security_findings`.
   - SHA-256 drift auto-invalidation when target source file is modified.
   - `--diff-only` carry-over invariants:
     (a) Newly added allowlist entry downgrades carried-over `confirmed` finding on untouched file.
     (b) Removing or corrupting SHA of an allowlist entry on an untouched file forces re-scan
         via `_select_active_targets(..., forced_files=...)` and re-escalates to `confirmed`.
2. CLI workflow (`tools/brigade/cli_ops/{parser_extra,ship_cmds}.py`):
   - `brigade security-audit <repo> --allowlist-add <finding_id> --reason "..." [--approved-by "..."]`
   - Happy path hashes live file and writes canonical envelope; idempotent upsert by
     `(id, file, sink)`; fail-closed exit `1` on blank `--reason`, missing `finding_id`, or
     corrupted pre-existing `.edge/security/allowlist.json`.
3. Fail-Closed Public Auth Policy Refuter (`tools/brigade/security/{policies,constants,scanners_abac}.py`):
   - `_extract_public_auth_policies(masked_lines, raw_lines)` + `_public_auth_refutation_reason(...)`.
   - Positive refutations: realistic `MS-Appointment` `registerUserAction` / `loginUserAction`
     with `AUTH_POLICIES.register` / `AUTH_POLICIES.login`, inline `{ publicAuth: true }` and
     `{ authMode: "public" }`, and rate-limit + credential verification guards
     (`checkRateLimit`/`enforceRateLimit`/`rateLimit` + `argon2.verify`/`bcrypt.compare`/`hashPassword`)
     on canonical public credential functions and `/api/auth/*` routes.
   - Fail-closed negative cases (MUST remain `confirmed`): `registerAdminAction`, bare unguarded
     `loginUserAction`/`registerUserAction`, partial guard only (rate-limit without cred check or
     vice versa), `_PRIV_BYPASS_RE` (`bypassAuth`/`skipAuth`), arbitrary non-auth mutations
     (`deleteUserAction`), and commented-out `// publicAuth: true`.
"""

import hashlib
import json
from pathlib import Path
import sys
from typing import Any, Dict, List, Tuple

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools.brigade.cli_ops.parser import build_parser, dispatch_command
from tools.brigade import security_audit
from tools.brigade.security.runner import run_security_audit
from tools.brigade.security.triage import triage_security_findings


# ---------------------------------------------------------------------------
# Hermetic Helpers
# ---------------------------------------------------------------------------


def _write_src(repo: Path, rel: str, content: str) -> Path:
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_allowlist(repo: Path, payload: Any) -> Path:
    allow_path = repo / ".edge" / "security" / "allowlist.json"
    allow_path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(payload, str):
        allow_path.write_text(payload, encoding="utf-8")
    else:
        allow_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return allow_path


def _run_cli(argv: List[str], capsys: pytest.CaptureFixture[str]) -> Tuple[int, str, str]:
    parser = build_parser()
    args = parser.parse_args(argv)
    rc = dispatch_command(args.command, args)
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


_SAMPLE_UNGUARDED_ACTION = """\
"use server";

export async function archiveOrderAction(orderId: string) {
  return orderRepository.archiveOrder(orderId);
}
"""


def _build_entry_for_finding(
    finding: Any,
    rel: str,
    file_sha256: str,
    *,
    reason: str = "Reviewed and sanctioned by security captain",
    approved_by: str = "captain",
) -> Dict[str, Any]:
    return {
        "id": finding.finding_id,
        "file": rel,
        "file_sha256": file_sha256,
        "entrypoint": str(finding.trace.get("entrypoint") or ""),
        "sink": str(finding.trace.get("sink") or ""),
        "attack_class": finding.attack_class,
        "reason": reason,
        "approved_by": approved_by,
        "approved_at": "2026-12-24T10:00:00+00:00",
    }


# ---------------------------------------------------------------------------
# 1. SHA-256-Pinned Allowlist Matching, Envelope/Array Formats & Triage Skip
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("root_format", ["envelope", "bare_array"])
def test_allowlist_valid_sha256_downgrades_finding_and_skips_triage(
    root_format: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Valid SHA-256 allowlist (canonical envelope OR bare array) downgrades confirmed -> rejected and skips triage."""
    from tools.brigade.security import allowlist as allowlist_mod

    repo = tmp_path / "repo"
    rel = "src/actions/orders.ts"
    src_path = _write_src(repo, rel, _SAMPLE_UNGUARDED_ACTION)

    first = run_security_audit(repo)
    assert first.confirmed_count == 1
    assert first.passed is False
    finding = next(f for f in first.findings if f.verdict == "confirmed")

    entry_dict = _build_entry_for_finding(
        finding, rel, _sha256_file(src_path), reason="Approved internal job trigger"
    )
    if root_format == "envelope":
        _write_allowlist(
            repo,
            {"version": "1.0.0", "updated_at": "2026-12-24T10:00:00+00:00", "entries": [entry_dict]},
        )
    else:
        _write_allowlist(repo, [entry_dict])

    loaded = allowlist_mod.load_allowlist(repo / ".edge" / "security")
    assert len(loaded) == 1
    assert loaded[0].id == finding.finding_id

    second = run_security_audit(repo)
    assert second.confirmed_count == 0
    assert second.rejected_count == 1
    assert second.passed is True
    downgraded = next(f for f in second.findings if f.finding_id == finding.finding_id)
    assert downgraded.verdict == "rejected"
    assert downgraded.severity is None
    assert downgraded.rejection_reason == "Allowlisted (SHA-256 verified): Approved internal job trigger"

    # Triage must be skipped when all confirmed findings are allowlisted
    created_tickets = triage_security_findings(repo, second)
    assert created_tickets == []
    assert not (repo / ".edge" / "ledger" / "core.json").exists()

    # CLI security-audit exits 0 and does not auto-triage
    rc, _, _ = _run_cli(["security-audit", str(repo), "--format", "json"], capsys)
    assert rc == 0
    assert not (repo / ".edge" / "ledger" / "core.json").exists()


@pytest.mark.parametrize("mismatch_field", ["sink", "attack_class", "id"])
def test_allowlist_requires_exact_5_tuple_match(mismatch_field: str, tmp_path: Path) -> None:
    """Negative test (ABAC / Precision): mismatching sink, attack_class, or id MUST NOT suppress finding."""
    from tools.brigade.security import allowlist as allowlist_mod

    repo = tmp_path / "repo"
    rel = "src/actions/orders.ts"
    src_path = _write_src(repo, rel, _SAMPLE_UNGUARDED_ACTION)

    first = run_security_audit(repo)
    finding = next(f for f in first.findings if f.verdict == "confirmed")

    entry_dict = _build_entry_for_finding(finding, rel, _sha256_file(src_path))
    if mismatch_field == "sink":
        entry_dict["sink"] = "orderRepository.otherMethod"
    elif mismatch_field == "attack_class":
        entry_dict["attack_class"] = "DATA_ISOLATION"
    else:
        entry_dict["id"] = "SEC-00000000"

    _write_allowlist(repo, {"version": "1.0.0", "updated_at": "2026-12-24T10:00:00+00:00", "entries": [entry_dict]})
    assert len(allowlist_mod.load_allowlist(repo / ".edge" / "security")) == 1

    res = run_security_audit(repo)
    assert res.confirmed_count == 1
    assert res.passed is False


# ---------------------------------------------------------------------------
# 2. SHA-256 Drift Auto-Invalidation & --diff-only Carry-Over Invariants
# ---------------------------------------------------------------------------


def test_file_modification_sha256_drift_auto_invalidates_allowlist_entry(tmp_path: Path) -> None:
    """Any source modification shifts file_sha256 and automatically re-escalates the finding to confirmed."""
    repo = tmp_path / "repo"
    rel = "src/actions/orders.ts"
    src_path = _write_src(repo, rel, _SAMPLE_UNGUARDED_ACTION)

    first = run_security_audit(repo)
    finding = next(f for f in first.findings if f.verdict == "confirmed")
    _write_allowlist(
        repo,
        {
            "version": "1.0.0",
            "updated_at": "2026-12-24T10:00:00+00:00",
            "entries": [_build_entry_for_finding(finding, rel, _sha256_file(src_path))],
        },
    )

    pinned = run_security_audit(repo)
    assert pinned.passed is True
    assert pinned.confirmed_count == 0

    # Edit source file -> shifts SHA-256
    _write_src(repo, rel, _SAMPLE_UNGUARDED_ACTION + "\n// edited after allowlist approval\n")

    drifted = run_security_audit(repo, diff_only=True, changed_files=[])
    assert drifted.passed is False
    assert drifted.confirmed_count == 1
    still_confirmed = next(f for f in drifted.findings if f.verdict == "confirmed")
    assert still_confirmed.severity is not None


def test_diff_only_newly_added_allowlist_entry_downgrades_carried_over_untouched_file(tmp_path: Path) -> None:
    """--diff-only carry-over: adding a valid SHA-256 allowlist entry downgrades carried-over confirmed finding."""
    repo = tmp_path / "repo"
    rel = "src/actions/orders.ts"
    src_path = _write_src(repo, rel, _SAMPLE_UNGUARDED_ACTION)

    # Initial scan writes confirmed finding into .edge/security/findings.json & coverage-ledger.json
    initial = run_security_audit(repo)
    assert initial.confirmed_count == 1
    assert initial.passed is False
    finding = next(f for f in initial.findings if f.verdict == "confirmed")

    # Add allowlist entry WITHOUT modifying src/actions/orders.ts
    _write_allowlist(
        repo,
        {
            "version": "1.0.0",
            "updated_at": "2026-12-24T10:00:00+00:00",
            "entries": [_build_entry_for_finding(finding, rel, _sha256_file(src_path), reason="Sanctioned carry-over")],
        },
    )

    # --diff-only with empty changed_files carries over untouched file -> post-merge apply_allowlist downgrades
    carried = run_security_audit(repo, diff_only=True, changed_files=[])
    assert carried.confirmed_count == 0
    assert carried.rejected_count == 1
    assert carried.passed is True
    downgraded = next(f for f in carried.findings if f.finding_id == finding.finding_id)
    assert downgraded.verdict == "rejected"
    assert downgraded.severity is None
    assert downgraded.rejection_reason == "Allowlisted (SHA-256 verified): Sanctioned carry-over"

    # Persisted findings.json reflects downgraded verdict
    persisted = json.loads((repo / ".edge" / "security" / "findings.json").read_text(encoding="utf-8"))
    assert persisted["findings"][0]["verdict"] == "rejected"
    assert persisted["findings"][0]["severity"] is None


@pytest.mark.parametrize("invalidation_kind", ["removed_entry", "corrupted_sha"])
def test_diff_only_allowlist_removal_or_sha_corruption_forces_rescan_and_reescalates(
    invalidation_kind: str,
    tmp_path: Path,
) -> None:
    """--diff-only carry-over: removing/drifting allowlist entry on untouched file forces re-scan -> confirmed."""
    repo = tmp_path / "repo"
    rel = "src/actions/orders.ts"
    src_path = _write_src(repo, rel, _SAMPLE_UNGUARDED_ACTION)

    initial = run_security_audit(repo)
    finding = next(f for f in initial.findings if f.verdict == "confirmed")
    entry_dict = _build_entry_for_finding(finding, rel, _sha256_file(src_path), reason="Temp exception")
    _write_allowlist(repo, {"version": "1.0.0", "updated_at": "2026-12-24T10:00:00+00:00", "entries": [entry_dict]})

    # Run audit so findings.json stores the allowlisted-rejected finding while file SHA matches ledger
    allowed_run = run_security_audit(repo)
    assert allowed_run.passed is True
    assert allowed_run.confirmed_count == 0
    assert allowed_run.rejected_count == 1

    # Remove entry OR corrupt its SHA WITHOUT touching src/actions/orders.ts
    if invalidation_kind == "removed_entry":
        _write_allowlist(repo, {"version": "1.0.0", "updated_at": "2026-12-24T10:05:00+00:00", "entries": []})
    else:
        bad_entry = dict(entry_dict, file_sha256="0" * 64)
        _write_allowlist(repo, {"version": "1.0.0", "updated_at": "2026-12-24T10:05:00+00:00", "entries": [bad_entry]})

    # --diff-only on untouched file MUST detect stale allowlisted finding, force re-scan, and re-escalate!
    rescanned = run_security_audit(repo, diff_only=True, changed_files=[])
    assert rescanned.passed is False
    assert rescanned.confirmed_count == 1
    re_confirmed = next(f for f in rescanned.findings if f.finding_id == finding.finding_id)
    assert re_confirmed.verdict == "confirmed"
    assert re_confirmed.severity is not None
    assert re_confirmed.rejection_reason is None


# ---------------------------------------------------------------------------
# 3. Fail-Closed Malformed Allowlist & CLI --allowlist-add Workflow
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_payload",
    [
        "{not valid json!!!",
        '"just a string root"',
        {"version": "1.0.0", "entries": "not-a-list"},
        {"version": "1.0.0", "entries": [{"id": "SEC-1", "file": "src/actions/orders.ts"}]},
        {
            "version": "1.0.0",
            "entries": [
                {
                    "id": "REPLACE_ID",
                    "file": "src/actions/orders.ts",
                    "file_sha256": "not-a-64-hex-sha",
                    "entrypoint": "ep",
                    "sink": "orderRepository.archiveOrder",
                    "attack_class": "ACCESS_CONTROL_ABAC",
                    "reason": "bad sha",
                    "approved_by": "captain",
                    "approved_at": "2026-12-24T10:00:00+00:00",
                }
            ],
        },
        {
            "version": "1.0.0",
            "entries": [
                {
                    "id": "REPLACE_ID",
                    "file": "src/actions/orders.ts",
                    "file_sha256": "REPLACE_SHA",
                    "entrypoint": "ep",
                    "sink": "orderRepository.archiveOrder",
                    "attack_class": "ACCESS_CONTROL_ABAC",
                    "reason": "   ",
                    "approved_by": "captain",
                    "approved_at": "2026-12-24T10:00:00+00:00",
                }
            ],
        },
    ],
)
def test_malformed_allowlist_and_invalid_entries_fail_closed_without_suppressing(
    bad_payload: Any,
    tmp_path: Path,
) -> None:
    """Negative test (Fail-Closed Validation): malformed JSON or invalid allowlist entries never suppress findings."""
    from tools.brigade.security import allowlist as allowlist_mod

    repo = tmp_path / "repo"
    rel = "src/actions/orders.ts"
    src_path = _write_src(repo, rel, _SAMPLE_UNGUARDED_ACTION)

    first = run_security_audit(repo)
    finding = next(f for f in first.findings if f.verdict == "confirmed")
    live_sha = _sha256_file(src_path)

    materialized = bad_payload
    if isinstance(bad_payload, dict) and isinstance(bad_payload.get("entries"), list):
        fixed_entries: List[Any] = []
        for item in bad_payload["entries"]:
            if isinstance(item, dict):
                copy_item = dict(item)
                if copy_item.get("id") == "REPLACE_ID":
                    copy_item["id"] = finding.finding_id
                if copy_item.get("file_sha256") == "REPLACE_SHA":
                    copy_item["file_sha256"] = live_sha
                fixed_entries.append(copy_item)
            else:
                fixed_entries.append(item)
        materialized = dict(bad_payload, entries=fixed_entries)

    _write_allowlist(repo, materialized)
    assert allowlist_mod.load_allowlist(repo / ".edge" / "security") == []

    res = run_security_audit(repo)
    assert res.confirmed_count == 1
    assert res.passed is False


def test_cli_allowlist_add_happy_path_idempotent_upsert_and_unblocks_diff_only(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CLI --allowlist-add pins live SHA-256, upserts idempotently by (id, file, sink), and unblocks audit."""
    repo = tmp_path / "repo"
    rel = "src/actions/orders.ts"
    src_path = _write_src(repo, rel, _SAMPLE_UNGUARDED_ACTION)
    live_sha = _sha256_file(src_path)

    # 1. Run initial CLI security-audit -> fails (exit 1) and persists findings.json
    rc_init, _, _ = _run_cli(["security-audit", str(repo), "--no-triage", "--format", "json"], capsys)
    assert rc_init == 1
    findings_data = json.loads((repo / ".edge" / "security" / "findings.json").read_text(encoding="utf-8"))
    fid = findings_data["findings"][0]["finding_id"]

    # 2. Add via CLI --allowlist-add with explicit --approved-by
    rc_add, out_add, _ = _run_cli(
        [
            "security-audit", str(repo),
            "--allowlist-add", fid,
            "--reason", "Sanctioned archival webhook",
            "--approved-by", "alice",
        ],
        capsys,
    )
    assert rc_add == 0
    assert fid in out_add

    allow_file = repo / ".edge" / "security" / "allowlist.json"
    assert allow_file.is_file()
    raw = json.loads(allow_file.read_text(encoding="utf-8"))
    assert raw["version"] == "1.0.0"
    assert isinstance(raw.get("updated_at"), str) and raw["updated_at"]
    assert len(raw["entries"]) == 1
    e0 = raw["entries"][0]
    assert e0["id"] == fid
    assert e0["file"] == rel
    assert e0["file_sha256"] == live_sha
    assert e0["sink"] == "orderRepository.archiveOrder"
    assert e0["attack_class"] == "ACCESS_CONTROL_ABAC"
    assert e0["reason"] == "Sanctioned archival webhook"
    assert e0["approved_by"] == "alice"

    # 3. Negative test (Idempotency): repeat --allowlist-add upserts in place with default approved_by="captain"
    rc_upsert, _, _ = _run_cli(
        [
            "security-audit", str(repo),
            "--allowlist-add", fid,
            "--reason", "Updated sanction rationale",
        ],
        capsys,
    )
    assert rc_upsert == 0
    raw2 = json.loads(allow_file.read_text(encoding="utf-8"))
    assert len(raw2["entries"]) == 1
    assert raw2["entries"][0]["reason"] == "Updated sanction rationale"
    assert raw2["entries"][0]["approved_by"] == "captain"

    # 4. Subsequent --diff-only security-audit exits 0!
    rc_pass, _, _ = _run_cli(["security-audit", str(repo), "--diff-only", "--format", "json"], capsys)
    assert rc_pass == 0


def test_cli_allowlist_add_fails_closed_on_blank_reason_missing_finding_and_corrupted_allowlist(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Negative test (Failure Rollback & Validation Fail-Fast): --allowlist-add exits 1 and preserves corrupt file."""
    repo = tmp_path / "repo"
    _write_src(repo, "src/actions/orders.ts", _SAMPLE_UNGUARDED_ACTION)

    first = run_security_audit(repo)
    fid = first.findings[0].finding_id
    allow_file = repo / ".edge" / "security" / "allowlist.json"

    # 1. Blank reason -> exit 1, file not created
    rc_blank, _, _ = _run_cli(
        ["security-audit", str(repo), "--allowlist-add", fid, "--reason", "   "],
        capsys,
    )
    assert rc_blank == 1
    assert not allow_file.exists()

    # 2. Missing/unknown finding_id -> exit 1, file not created
    rc_missing, _, _ = _run_cli(
        ["security-audit", str(repo), "--allowlist-add", "SEC-DEADBEEF", "--reason", "Valid reason"],
        capsys,
    )
    assert rc_missing == 1
    assert not allow_file.exists()

    # 3. Corrupted existing allowlist.json -> exit 1 and original bytes NOT overwritten
    corrupt_bytes = b"{broken json do not overwrite\n"
    allow_file.parent.mkdir(parents=True, exist_ok=True)
    allow_file.write_bytes(corrupt_bytes)
    rc_corrupt, _, _ = _run_cli(
        ["security-audit", str(repo), "--allowlist-add", fid, "--reason", "Valid reason"],
        capsys,
    )
    assert rc_corrupt == 1
    assert allow_file.read_bytes() == corrupt_bytes


# ---------------------------------------------------------------------------
# 4. Fail-Closed Public Auth Policy Refuter (policies.py + scanners_abac.py)
# ---------------------------------------------------------------------------


def test_public_auth_ms_appointment_fixture_refutes_register_and_login_user_actions(tmp_path: Path) -> None:
    """Realistic MS-Appointment fixture: registerUserAction & loginUserAction with AUTH_POLICIES are refuted."""
    repo = tmp_path / "repo"
    _write_src(
        repo,
        "src/actions/auth.ts",
        """\
"use server";

const AUTH_POLICIES = {
  register: {
    publicAuth: true,
    rateLimit: "register",
  },
  login: {
    authMode: "public",
    rateLimit: "login",
  },
};

export async function registerUserAction(input: { email: string; password: string }) {
  return runAction(AUTH_POLICIES.register, async () => {
    return authRepository.registerUserWithHistory(input);
  });
}

export async function loginUserAction(input: { identifier: string; password: string }) {
  return runAction(AUTH_POLICIES.login, async () => {
    const user = await authRepository.findUserAndProfileByIdentifier(input.identifier);
    return authRepository.recordLoginSession(user.id);
  });
}
""",
    )

    report = run_security_audit(repo)
    assert report.confirmed_count == 0, f"Expected 0 confirmed findings, got: {[f.to_dict() for f in report.findings if f.verdict == 'confirmed']}"
    assert report.passed is True
    assert report.rejected_count >= 2
    assert any(
        f.trace.get("sink") == "authRepository.registerUserWithHistory" and f.verdict == "rejected"
        for f in report.findings
    )
    assert any(
        f.trace.get("sink") == "authRepository.recordLoginSession" and f.verdict == "rejected"
        for f in report.findings
    )


def test_public_auth_imported_policies_and_inline_public_options_refuted(tmp_path: Path) -> None:
    """Imported AUTH_POLICIES.<key> and inline { publicAuth: true } / { authMode: "public" } refute public auth."""
    repo = tmp_path / "repo"
    _write_src(
        repo,
        "src/actions/auth_inline.ts",
        """\
"use server";
import { AUTH_POLICIES } from "@/lib/auth-policies";

export async function signupAccountAction(input: { email: string }) {
  return runAction(AUTH_POLICIES.register, async () => {
    return authRepository.createAccount(input);
  });
}

export async function resetPasswordAction(input: { token: string; pw: string }) {
  return runAction({ publicAuth: true, actionName: "resetPassword" }, async () => {
    return authRepository.updatePasswordHash(input);
  });
}

export async function verifyEmailAction(input: { code: string }) {
  return executeAction({ authMode: "public", actionName: "verifyEmail" }, async () => {
    return authRepository.markEmailVerified(input);
  });
}
""",
    )

    report = run_security_audit(repo)
    assert report.confirmed_count == 0, f"Unexpected confirmed findings: {[f.to_dict() for f in report.findings if f.verdict == 'confirmed']}"
    assert report.passed is True
    assert report.rejected_count == 3


@pytest.mark.parametrize(
    ("rel_path", "code_body"),
    [
        (
            "src/actions/auth_ratelimit.ts",
            """\
"use server";

export async function loginUserAction(email: string, password: string, storedHash: string) {
  await checkRateLimit("login", email);
  const valid = await argon2.verify(storedHash, password);
  if (!valid) throw new Error("Invalid credentials");
  return authRepository.recordLoginSession(email);
}
""",
        ),
        (
            "src/app/api/auth/login/route.ts",
            """\
export async function POST(req: Request) {
  const body = await req.json();
  await enforceRateLimit(req);
  const ok = await bcrypt.compare(body.password, body.storedHash);
  if (!ok) return new Response("Unauthorized", { status: 401 });
  return authRepository.createSession(body.userId);
}
""",
        ),
        (
            "src/actions/register_account.ts",
            """\
"use server";

export async function registerAccountAction(email: string, password: string) {
  await rateLimit("register", email);
  const hashed = await hashPassword(password);
  return authRepository.registerUserWithHistory({ email, hashed });
}
""",
        ),
    ],
)
def test_public_auth_rate_limit_plus_credential_verification_refuted(
    rel_path: str,
    code_body: str,
    tmp_path: Path,
) -> None:
    """Public auth entrypoints (actions & /api/auth/* routes) guarded by rate-limit + credential check are refuted."""
    repo = tmp_path / "repo"
    _write_src(repo, rel_path, code_body)

    report = run_security_audit(repo)
    assert report.confirmed_count == 0, f"Unexpected confirmed findings in {rel_path}: {[f.to_dict() for f in report.findings if f.verdict == 'confirmed']}"
    assert report.passed is True
    assert report.rejected_count >= 1


@pytest.mark.parametrize(
    ("case_name", "rel_path", "code_body"),
    [
        (
            "registerAdminAction_with_policy_and_ratelimit",
            "src/actions/admin_auth.ts",
            """\
"use server";

const AUTH_POLICIES = { register: { publicAuth: true } };

export async function registerAdminAction(email: string, password: string) {
  await checkRateLimit("register", email);
  const hashed = await hashPassword(password);
  return runAction(AUTH_POLICIES.register, async () => {
    return authRepository.createAdminUser({ email, hashed });
  });
}
""",
        ),
        (
            "bare_unguarded_loginUserAction",
            "src/actions/bare_login.ts",
            """\
"use server";

export async function loginUserAction(email: string) {
  return authRepository.recordLoginSession(email);
}
""",
        ),
        (
            "bare_unguarded_registerUserAction",
            "src/actions/bare_register.ts",
            """\
"use server";

export async function registerUserAction(email: string) {
  return db.insert(users).values({ email });
}
""",
        ),
        (
            "partial_guard_rate_limit_only",
            "src/actions/partial_rl.ts",
            """\
"use server";

export async function loginUserAction(email: string) {
  await checkRateLimit("login", email);
  return authRepository.recordLoginSession(email);
}
""",
        ),
        (
            "partial_guard_cred_only_no_rate_limit",
            "src/actions/partial_cred.ts",
            """\
"use server";

export async function loginUserAction(email: string, pw: string) {
  await argon2.verify("hash", pw);
  return authRepository.recordLoginSession(email);
}
""",
        ),
        (
            "priv_bypass_inside_loginUserAction",
            "src/actions/bypass_login.ts",
            """\
"use server";

const AUTH_POLICIES = { login: { publicAuth: true } };

export async function loginUserAction(email: string) {
  return runAction(AUTH_POLICIES.login, async () => {
    return db.insert(sessions).values({ email, bypassAuth: true });
  });
}
""",
        ),
        (
            "arbitrary_non_auth_deleteUserAction",
            "src/actions/users.ts",
            """\
"use server";

export async function deleteUserAction(userId: string) {
  return runAction({ publicAuth: true }, async () => {
    return userRepository.deleteUser(userId);
  });
}
""",
        ),
        (
            "commented_out_publicAuth_never_refutes",
            "src/actions/comment_trick.ts",
            """\
"use server";

export async function loginUserAction(email: string) {
  // publicAuth: true
  // authMode: "public"
  return authRepository.recordLoginSession(email);
}
""",
        ),
    ],
)
def test_public_auth_fail_closed_negative_cases_remain_confirmed(
    case_name: str,
    rel_path: str,
    code_body: str,
    tmp_path: Path,
) -> None:
    """Negative test (ABAC Fail-Closed): admin actions, unguarded/partial auth, bypassAuth & non-auth stay confirmed."""
    from tools.brigade.security.policies import _public_auth_refutation_reason

    assert callable(_public_auth_refutation_reason)

    repo = tmp_path / "repo"
    _write_src(repo, rel_path, code_body)

    report = run_security_audit(repo)
    assert report.confirmed_count >= 1, f"Fail-closed violation in '{case_name}': expected confirmed finding, got {report.findings}"
    assert report.passed is False


# ---------------------------------------------------------------------------
# 5. Facade Re-Exports & Parser CLI Argument Contract
# ---------------------------------------------------------------------------


def test_security_audit_facade_exports_allowlist_helpers_and_parser_args(tmp_path: Path) -> None:
    """tools.brigade.security_audit re-exports allowlist helpers and parser exposes --allowlist-add/--reason/--approved-by."""
    for sym in (
        "AllowlistEntry",
        "load_allowlist",
        "find_stale_allowlisted_files",
        "apply_allowlist",
        "add_allowlist_entry",
    ):
        assert hasattr(security_audit, sym), f"tools.brigade.security_audit missing export '{sym}'"

    parser = build_parser()
    parsed = parser.parse_args(
        [
            "security-audit",
            str(tmp_path),
            "--allowlist-add",
            "SEC-6F0D1A1F",
            "--reason",
            "Verified public auth",
            "--approved-by",
            "secops",
        ]
    )
    assert parsed.allowlist_add == "SEC-6F0D1A1F"
    assert parsed.reason == "Verified public auth"
    assert parsed.approved_by == "secops"
