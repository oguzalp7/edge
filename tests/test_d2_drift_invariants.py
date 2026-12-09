"""RED contract and integration tests for Slice D2:
- D2.1 [PAT-DRIFT-DIFF-GATE]: cli.py check fails fast on ontology errors without calling check_drift.
- D2.2 [INV-DRIFT-NO-FAKE-CLEAN]: DriftStateStore.update_record rejects blank SHA; consolidate_domain
  aborts without updating drift state or archiving specs when git HEAD SHA is empty.
- D2.3 [PAT-DRIFT-TAPU-DEED]: consolidate_domain synthesizes canonical abstract docs/<domain>/DOMAIN.md
  with zero YAML frontmatter or tracked_paths: (stripping accidental LLM frontmatter blocks).
- D2.4 [INV-DRIFT-NO-FAKE-CLEAN]: _audit_single_contract treats empty/whitespace agy stdout as ERROR
  rather than blank DRIFT_DETECTED.
"""

import io
import sys
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any, List, Tuple

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools.drift import cli as drift_cli
from tools.drift.consolidator import consolidate_domain
from tools.drift.diff_checks import DRIFT_MODEL, _audit_single_contract
from tools.drift.models import DomainContract, DriftCheckResult, DriftStateStore


def _write_text(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _setup_ontology_repo(repo: Path, *, unknown_concept: bool) -> Path:
    _write_text(
        repo / "CONTEXT.md",
        (
            "# Project Context\n\n"
            "## Domain Map\n"
            "| Domain | Paths | Owner |\n"
            "| :--- | :--- | :--- |\n"
            "| `bookings` | `src/bookings/**` | @bookings |\n\n"
            "## Closed Concept Glossary\n"
            "- `known-concept`: Canonical booking slot invariant (`src/bookings/app.py`)\n"
        ),
    )
    _write_text(
        repo / "docs" / "bookings" / "DOMAIN.md",
        (
            "# Domain: bookings\n\n"
            "- **Owner / DRI:** @bookings\n"
            "- **Concepts:** `known-concept`\n\n"
            "## Living Invariants\n"
            "- **[INV-BOOK-SAFE]** Never double-book a slot.\n"
        ),
    )
    concept_name = "unknown-concept" if unknown_concept else "known-concept"
    _write_text(
        repo / "src" / "bookings" / "app.py",
        f'"""\n@intent Handle bookings\n@concepts {concept_name}\n"""\n',
    )
    return repo


# =============================================================================
# D2.1 [PAT-DRIFT-DIFF-GATE] — Ontology Fail-Fast Before check_drift
# =============================================================================


def test_d2_cli_check_fails_fast_on_ontology_error_without_calling_check_drift(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _setup_ontology_repo(tmp_path / "ontology-err-repo", unknown_concept=True)
    check_drift_calls: List[Tuple[Path, str]] = []

    def _forbid_check_drift(repo_path: Path, model: str = DRIFT_MODEL, **_kwargs: Any) -> List[DriftCheckResult]:
        check_drift_calls.append((Path(repo_path), model))
        return []

    monkeypatch.setattr(drift_cli, "check_drift", _forbid_check_drift)

    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = drift_cli.run_drift(["check", str(repo)])

    assert rc == 1
    assert check_drift_calls == [], (
        f"check_drift must NOT be invoked when validate_ontology has errors; got calls={check_drift_calls}"
    )
    assert not (repo / ".edge" / "drift" / "latest-drift-report.md").exists(), (
        "latest-drift-report.md must not be written when ontology fail-fast aborts before check_drift"
    )


def test_d2_cli_check_ontology_only_and_clean_check_behavior_preserved(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _setup_ontology_repo(tmp_path / "ontology-modes-repo", unknown_concept=True)
    check_drift_calls: List[Path] = []

    def _spy_check_drift(repo_path: Path, model: str = DRIFT_MODEL, **_kwargs: Any) -> List[DriftCheckResult]:
        check_drift_calls.append(Path(repo_path))
        return [DriftCheckResult(domain="bookings", status="CLEAN", summary="CLEAN (no code changes)")]

    monkeypatch.setattr(drift_cli, "check_drift", _spy_check_drift)

    # 1. --ontology-only with error returns 1 and never invokes check_drift
    with redirect_stdout(io.StringIO()):
        rc_err = drift_cli.run_drift(["check", str(repo), "--ontology-only"])
    assert rc_err == 1
    assert check_drift_calls == []

    # 2. Fix ontology error -> --ontology-only returns 0 and still invokes check_drift 0 times
    _write_text(
        repo / "src" / "bookings" / "app.py",
        '"""\n@intent Handle bookings\n@concepts known-concept\n"""\n',
    )
    with redirect_stdout(io.StringIO()):
        rc_ok_only = drift_cli.run_drift(["check", str(repo), "--ontology-only"])
    assert rc_ok_only == 0
    assert check_drift_calls == []

    # 3. Clean ontology without --ontology-only proceeds to check_drift once and exits 0
    with redirect_stdout(io.StringIO()):
        rc_full = drift_cli.run_drift(["check", str(repo)])
    assert rc_full == 0
    assert len(check_drift_calls) == 1


# =============================================================================
# D2.2 [INV-DRIFT-NO-FAKE-CLEAN] — Blank SHA Rejection & Empty-HEAD Abort
# =============================================================================


@pytest.mark.parametrize(
    "bad_sha",
    ["", "   ", "\t\n  "],
    ids=["empty-sha", "spaces-sha", "whitespace-sha"],
)
def test_d2_state_store_update_record_rejects_blank_sha(tmp_path: Path, bad_sha: str) -> None:
    repo = tmp_path / "blank-sha-repo"
    repo.mkdir(parents=True)
    store = DriftStateStore.load_from_repo(repo)

    with pytest.raises(ValueError):
        store.update_record(
            domain="orders",
            sha=bad_sha,
            doc_path="docs/orders/DOMAIN.md",
            tracked_paths=["src/orders/**"],
        )

    assert store.get_record("orders") is None
    assert not (repo / ".edge" / "drift_state.json").exists()


@pytest.mark.parametrize(
    ("git_rc", "git_stdout", "git_stderr"),
    [
        (0, "", ""),
        (128, "", "fatal: ambiguous argument 'HEAD': unknown revision"),
    ],
    ids=["git-head-empty-stdout", "git-head-nonzero-exit"],
)
def test_d2_consolidate_domain_aborts_on_empty_head_sha_without_state_or_archive(
    tmp_path: Path,
    git_rc: int,
    git_stdout: str,
    git_stderr: str,
) -> None:
    repo = tmp_path / "empty-head-consolidate"
    source_spec = _write_text(repo / ".edge" / "specs" / "slice-orders.md", "# Slice Orders\n")

    clean_deed = (
        "# Domain: orders\n\n"
        "- **Owner / DRI:** @orders\n"
        "- **Concepts:** `order-total`\n\n"
        "## Living Invariants\n"
        "- **[INV-ORD-NONNEG]** Order total cannot be negative.\n"
    )

    def _fake_runner(cmd: List[str], cwd: Any = None, timeout: Any = None) -> Tuple[int, str, str]:
        if cmd == ["git", "rev-parse", "HEAD"]:
            return git_rc, git_stdout, git_stderr
        if cmd and cmd[0] == "agy":
            return 0, clean_deed, ""
        return 1, "", "unexpected command"

    ok, target_path, msg = consolidate_domain(
        repo_path=repo,
        domain="orders",
        tracked_paths=["src/orders/**"],
        source_specs=[source_spec],
        archive_sources=True,
        runner=_fake_runner,
    )

    assert ok is False
    assert "ERROR" in msg
    assert isinstance(target_path, Path)
    assert not (repo / ".edge" / "drift_state.json").exists(), (
        "DriftStateStore must not be written when HEAD SHA is empty"
    )
    assert DriftStateStore.load_from_repo(repo).get_record("orders") is None
    assert source_spec.is_file(), "Input spec must not be archived when HEAD SHA resolution fails"
    assert not (repo / ".edge" / "archive" / "specs" / "slice-orders.md").exists()


# =============================================================================
# D2.3 [PAT-DRIFT-TAPU-DEED] — Canonical Abstract docs/<domain>/DOMAIN.md Deed
# =============================================================================


def test_d2_consolidate_domain_writes_canonical_abstract_domain_md_and_prompt_contract(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "canonical-deed-repo"
    source_spec = _write_text(repo / ".edge" / "specs" / "slice-payments.md", "# Payments Slice\n")
    captured_prompts: List[str] = []

    llm_abstract_deed = (
        "# Domain: payments\n\n"
        "- **Owner / DRI:** @payments\n"
        "- **Concepts:** `idempotency-key`, `ledger-entry`\n\n"
        "## Living Invariants\n"
        "- **[INV-PAY-IDEMPOTENT]** Duplicate charge keys never debit twice.\n\n"
        "## Adopted Patterns\n"
        "- **[PAT-PAY-OUTBOX]** Persist payment events transactionally.\n"
    )

    def _fake_runner(cmd: List[str], cwd: Any = None, timeout: Any = None) -> Tuple[int, str, str]:
        if cmd == ["git", "rev-parse", "HEAD"]:
            return 0, "abc1234567890\n", ""
        if cmd and cmd[0] == "agy":
            captured_prompts.append(cmd[-1])
            return 0, llm_abstract_deed, ""
        return 1, "", "unexpected command"

    ok, target_path, msg = consolidate_domain(
        repo_path=repo,
        domain="payments",
        tracked_paths=["src/payments/**"],
        source_specs=[source_spec],
        archive_sources=True,
        runner=_fake_runner,
    )

    assert ok is True, msg
    assert target_path.resolve() == (repo / "docs" / "payments" / "DOMAIN.md").resolve()
    assert target_path.is_file()
    assert not (repo / "docs" / "domains" / "payments.md").exists()

    written = target_path.read_text(encoding="utf-8")
    assert not written.lstrip().startswith("---"), "Canonical DOMAIN.md must not have YAML frontmatter"
    assert "tracked_paths:" not in written
    assert "# Domain: payments" in written
    assert "[INV-PAY-IDEMPOTENT]" in written

    # Verify prompt contract requests abstract DOMAIN.md format and defers paths to CONTEXT.md
    assert len(captured_prompts) == 1
    prompt = captured_prompts[0]
    for required_token in (
        "# Domain:",
        "Owner / DRI",
        "Concepts",
        "Living Invariants",
        "Adopted Patterns",
        "CONTEXT.md",
    ):
        assert required_token in prompt, f"Consolidation prompt missing '{required_token}'"
    assert "Leading YAML Frontmatter" not in prompt

    # Verify DriftStateStore records canonical docs/payments/DOMAIN.md + valid HEAD SHA
    store = DriftStateStore.load_from_repo(repo)
    rec = store.get_record("payments")
    assert rec is not None
    assert rec.doc_path == "docs/payments/DOMAIN.md"
    assert rec.last_checked_sha == "abc1234567890"
    assert not source_spec.exists()
    assert (repo / ".edge" / "archive" / "specs" / "slice-payments.md").is_file()


@pytest.mark.parametrize(
    "raw_llm_output",
    [
        (
            "---\n"
            "domain: billing\n"
            "tracked_paths:\n"
            "  - src/billing/**\n"
            "---\n\n"
            "# Domain: billing\n\n"
            "- **Owner / DRI:** @billing\n"
            "- **Concepts:** `invoice-ledger`\n\n"
            "## Living Invariants\n"
            "- **[INV-BILL-IMMUTABLE]** Finalized invoices are append-only.\n"
        ),
        (
            "```markdown\n"
            "---\n"
            "domain: billing\n"
            "tracked_paths:\n"
            "  - src/billing/**\n"
            "---\n"
            "# Domain: billing\n\n"
            "- **Owner / DRI:** @billing\n"
            "- **Concepts:** `invoice-ledger`\n\n"
            "## Living Invariants\n"
            "- **[INV-BILL-IMMUTABLE]** Finalized invoices are append-only.\n"
            "```"
        ),
    ],
    ids=["plain-yaml-frontmatter-stripped", "fenced-yaml-frontmatter-stripped"],
)
def test_d2_consolidate_domain_strips_accidental_yaml_frontmatter_from_llm_output(
    tmp_path: Path,
    raw_llm_output: str,
) -> None:
    repo = tmp_path / "strip-frontmatter-repo"
    repo.mkdir(parents=True)

    def _fake_runner(cmd: List[str], cwd: Any = None, timeout: Any = None) -> Tuple[int, str, str]:
        if cmd == ["git", "rev-parse", "HEAD"]:
            return 0, "def9876543210\n", ""
        if cmd and cmd[0] == "agy":
            return 0, raw_llm_output, ""
        return 1, "", "unexpected command"

    ok, target_path, msg = consolidate_domain(
        repo_path=repo,
        domain="billing",
        tracked_paths=["src/billing/**"],
        runner=_fake_runner,
    )

    assert ok is True, msg
    assert target_path.resolve() == (repo / "docs" / "billing" / "DOMAIN.md").resolve()
    written = target_path.read_text(encoding="utf-8")
    assert not written.lstrip().startswith("---"), f"Frontmatter was not stripped:\n{written}"
    assert "tracked_paths:" not in written
    assert written.lstrip().startswith("# Domain: billing")
    assert "[INV-BILL-IMMUTABLE]" in written


# =============================================================================
# D2.4 [INV-DRIFT-NO-FAKE-CLEAN] — Empty-Stdout Guard in _audit_single_contract
# =============================================================================


@pytest.mark.parametrize(
    "empty_stdout",
    ["", "   \n\t  "],
    ids=["empty-agy-stdout", "whitespace-agy-stdout"],
)
def test_d2_audit_single_contract_returns_error_on_empty_stdout(
    tmp_path: Path,
    empty_stdout: str,
) -> None:
    repo = tmp_path / "empty-stdout-audit"
    repo.mkdir(parents=True)
    contract = DomainContract(
        domain="orders",
        doc_path="docs/orders/DOMAIN.md",
        tracked_paths=["src/orders/**"],
        body="# Domain: orders\n",
    )
    store = DriftStateStore.load_from_repo(repo)

    def _fake_runner(cmd: List[str], cwd: Any = None, timeout: Any = None) -> Tuple[int, str, str]:
        if cmd and cmd[0] == "agy":
            return 0, empty_stdout, ""
        return 1, "", "unexpected command"

    result = _audit_single_contract(
        norm_repo=repo,
        contract=contract,
        head_sha="sha_head_empty_check",
        state_store=store,
        model=DRIFT_MODEL,
        timeout=60,
        runner=_fake_runner,
    )

    assert result.status == "ERROR", f"Expected status='ERROR' for empty agy stdout, got {result.status!r}"
    assert result.llm_invoked is True
    assert store.get_record("orders") is None
    assert not (repo / ".edge" / "drift_state.json").exists()


def test_d2_audit_single_contract_preserves_drift_detected_on_non_empty_findings(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "real-findings-audit"
    repo.mkdir(parents=True)
    contract = DomainContract(
        domain="orders",
        doc_path="docs/orders/DOMAIN.md",
        tracked_paths=["src/orders/**"],
        body="# Domain: orders\n",
    )
    store = DriftStateStore.load_from_repo(repo)
    findings = "- [BROKEN_INVARIANT] Negative order total accepted in src/orders/service.ts\n"

    def _fake_runner(cmd: List[str], cwd: Any = None, timeout: Any = None) -> Tuple[int, str, str]:
        if cmd and cmd[0] == "agy":
            return 0, findings, ""
        return 1, "", "unexpected command"

    result = _audit_single_contract(
        norm_repo=repo,
        contract=contract,
        head_sha="sha_head_findings",
        state_store=store,
        model=DRIFT_MODEL,
        timeout=60,
        runner=_fake_runner,
    )

    assert result.status == "DRIFT_DETECTED"
    assert result.llm_invoked is True
    assert "BROKEN_INVARIANT" in result.findings_markdown
    assert store.get_record("orders") is None
