"""RED contract tests for Slice 1 Context System v1.2, Navigation Injection, and Self-Ontology ([AC-01]..[AC-03], [AC-06])."""

import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


LEGACY_3COL_CONTEXT_MD = """# Legacy Project Context

## Domain Map

| Domain | Paths | Owner |
| :--- | :--- | :--- |
| `bookings` | `src/lib/bookings/**`, `src/actions/bookings.ts` | @bookings |
| `billing` | `src/lib/billing/**` | @billing |

## Closed Concept Glossary

| Concept | Code Symbol / File | Meaning |
| :--- | :--- | :--- |
| `booking-slot` | `reserveSlot` (`src/lib/bookings/slot.ts`) | Atomic reservation slot |
| `billing-invoice` | `issueInvoice` (`src/lib/billing/invoice.ts`) | Immutable invoice record |
"""


V12_4COL_CONTEXT_MD = """# Modern Project Context

## Domain Map

| Domain | Paths | Owner | Contracts |
| :--- | :--- | :--- | :--- |
| `bookings` | `src/lib/bookings/**`, `src/actions/bookings.ts` | @bookings | `schemas/booking.json`, `openapi/bookings.yaml` |
| `billing` | `src/lib/billing/**` | @billing | - |
| `auth` | `src/lib/auth/**` | @auth |  |

## Observability Surface

| Surface | Location / Command | Notes |
| :--- | :--- | :--- |
| `Logger` | `src/lib/logger.ts` | Structured JSON logger |
| `Error Tracker` | `src/lib/sentry.ts` | Unhandled exception capture |
| `Health Check` | `GET /api/health` | Liveness and DB probe |
| `Runtime Logs` | `docker compose logs -f web` | Local tail command |
| `Metrics` | `GET /api/metrics` | Prometheus scrape endpoint |

## Closed Concept Glossary

| Concept | Code Symbol / File | Meaning |
| :--- | :--- | :--- |
| `booking-slot` | `reserveSlot` (`src/lib/bookings/slot.ts`) | Atomic reservation slot |
| `billing-invoice` | `issueInvoice` (`src/lib/billing/invoice.ts`) | Immutable invoice record |
"""


def _run_git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(repo),
        check=True,
        capture_output=True,
        text=True,
    )


def _init_git_repo(repo: Path) -> None:
    _run_git(repo, "init")
    _run_git(repo, "config", "user.email", "test@example.com")
    _run_git(repo, "config", "user.name", "Edge Test")


# =============================================================================
# [AC-01] Context System v1.2 Constitution Spec (rules/context-system.md)
# =============================================================================


def test_ac01_context_system_v1_2_spec_documents_contracts_and_observability_surface() -> None:
    spec_path = ROOT_DIR / "rules" / "context-system.md"
    assert spec_path.is_file(), f"Missing {spec_path}"
    text = spec_path.read_text(encoding="utf-8")
    low = text.lower()

    assert "v1.2" in low, "rules/context-system.md must be updated to Context System v1.2"
    assert "contracts" in low and "## domain map" in low, (
        "rules/context-system.md must document optional Contracts column in ## Domain Map"
    )
    assert "observability surface" in low, (
        "rules/context-system.md must document optional ## Observability Surface pointer table"
    )
    # Preserve v1.0 3-Layer Dependency Inversion & Diataxis requirements
    assert "CODE_LEAK_IN_DOMAIN_DOC" in text
    assert "dependency inversion" in low
    assert "diátaxis" in low or "diataxis" in low
    for tag in ("@intent", "@concepts", "@invariants"):
        assert tag in text


# =============================================================================
# [AC-02] Backward-Compatible v1.2 Parsing & Ontology Validation
# =============================================================================


def test_ac02_parse_context_v1_2_exported_from_domain_doc_and_models() -> None:
    from tools.drift import domain_doc, models

    assert hasattr(domain_doc, "parse_context_v1_2"), "tools.drift.domain_doc must export parse_context_v1_2"
    assert hasattr(domain_doc, "ContextV12Meta"), "tools.drift.domain_doc must export ContextV12Meta"
    assert hasattr(models, "parse_context_v1_2"), "tools.drift.models must re-export parse_context_v1_2"
    assert hasattr(models, "ContextV12Meta"), "tools.drift.models must re-export ContextV12Meta"
    assert models.parse_context_v1_2 is domain_doc.parse_context_v1_2
    assert models.ContextV12Meta is domain_doc.ContextV12Meta


def test_ac02_legacy_3col_context_parses_identically_and_backward_compatibly() -> None:
    from tools.drift.models import ContextV12Meta, parse_context_glossary, parse_context_v1_2

    legacy_pair = parse_context_glossary(LEGACY_3COL_CONTEXT_MD)
    assert isinstance(legacy_pair, tuple) and len(legacy_pair) == 2
    globs, concepts = legacy_pair
    assert globs == {
        "bookings": ["src/lib/bookings/**", "src/actions/bookings.ts"],
        "billing": ["src/lib/billing/**"],
    }
    assert concepts == ["booking-slot", "billing-invoice"]

    meta = parse_context_v1_2(LEGACY_3COL_CONTEXT_MD)
    assert isinstance(meta, ContextV12Meta)
    assert meta.domain_globs == globs
    assert meta.concept_ids == concepts
    assert meta.domain_contracts.get("bookings", []) == []
    assert meta.domain_contracts.get("billing", []) == []
    assert meta.observability_rows == []


def test_ac02_v1_2_4col_and_observability_surface_parsing() -> None:
    from tools.drift.models import parse_context_glossary, parse_context_v1_2

    # parse_context_glossary keeps exact 2-tuple signature and does not leak Observability Surface rows
    globs, concepts = parse_context_glossary(V12_4COL_CONTEXT_MD)
    assert globs == {
        "bookings": ["src/lib/bookings/**", "src/actions/bookings.ts"],
        "billing": ["src/lib/billing/**"],
        "auth": ["src/lib/auth/**"],
    }
    assert concepts == ["booking-slot", "billing-invoice"]
    assert "Logger" not in concepts
    assert "logger" not in concepts

    meta = parse_context_v1_2(V12_4COL_CONTEXT_MD)
    assert meta.domain_globs == globs
    assert meta.concept_ids == concepts
    assert meta.domain_contracts["bookings"] == ["schemas/booking.json", "openapi/bookings.yaml"]
    assert meta.domain_contracts.get("billing", []) == []
    assert meta.domain_contracts.get("auth", []) == []

    assert len(meta.observability_rows) == 5
    first = meta.observability_rows[0]
    assert isinstance(first, tuple) and len(first) == 3
    surface_names = [row[0].strip("`").strip() for row in meta.observability_rows]
    assert surface_names == ["Logger", "Error Tracker", "Health Check", "Runtime Logs", "Metrics"]
    assert "src/lib/logger.ts" in first[1]
    assert "Structured JSON logger" in first[2]


def test_ac02_validate_ontology_allows_v1_2_and_rejects_absolute_contract_paths(tmp_path: Path) -> None:
    from tools.drift.ontology_validator import validate_ontology

    # 1. Clean v1.2 repo passes with 0 errors and 0 warnings
    clean_repo = tmp_path / "clean_v12"
    (clean_repo / "docs" / "bookings").mkdir(parents=True)
    (clean_repo / "CONTEXT.md").write_text(V12_4COL_CONTEXT_MD, encoding="utf-8")
    (clean_repo / "docs" / "bookings" / "DOMAIN.md").write_text(
        "# Domain: bookings\n\n"
        "- **Owner / DRI:** @bookings\n"
        "- **Concepts:** `booking-slot`\n\n"
        "## Living Invariants\n"
        "- **[INV-BOOK-ATOMIC]** Slot reservations commit atomically without double-booking.\n\n"
        "## Adopted Patterns\n"
        "- **[PAT-BOOK-IDEMPOTENT]** Reservation retries remain idempotent.\n",
        encoding="utf-8",
    )

    clean_report = validate_ontology(clean_repo)
    assert clean_report.skipped is False
    assert clean_report.has_errors is False, f"Unexpected ontology errors: {clean_report.issues}"
    assert clean_report.issues == [], f"Unexpected ontology issues: {clean_report.issues}"

    # 2. Absolute POSIX contract path MUST fail with ERROR
    posix_bad = tmp_path / "posix_abs_contract"
    posix_bad.mkdir()
    (posix_bad / "CONTEXT.md").write_text(
        "# Bad Context\n\n"
        "## Domain Map\n\n"
        "| Domain | Paths | Owner | Contracts |\n"
        "| :--- | :--- | :--- | :--- |\n"
        "| `bookings` | `src/lib/bookings/**` | @bookings | `/etc/schemas/booking.json` |\n\n"
        "## Closed Concept Glossary\n\n"
        "| Concept | Code Symbol / File | Meaning |\n"
        "| :--- | :--- | :--- |\n"
        "| `booking-slot` | `reserveSlot` (`src/lib/bookings/slot.ts`) | Atomic reservation slot |\n",
        encoding="utf-8",
    )
    posix_report = validate_ontology(posix_bad)
    assert posix_report.has_errors is True, "Absolute POSIX path in Contracts column must emit an ERROR"
    assert any(
        issue.severity == "ERROR" and "CONTEXT.md" in issue.file_path
        for issue in posix_report.issues
    ), f"Expected ERROR referencing CONTEXT.md, got: {posix_report.issues}"

    # 3. Absolute Windows drive contract path MUST fail with ERROR
    win_bad = tmp_path / "win_abs_contract"
    win_bad.mkdir()
    (win_bad / "CONTEXT.md").write_text(
        "# Bad Context\n\n"
        "## Domain Map\n\n"
        "| Domain | Paths | Owner | Contracts |\n"
        "| :--- | :--- | :--- | :--- |\n"
        "| `bookings` | `src/lib/bookings/**` | @bookings | `C:/schemas/booking.json` |\n\n"
        "## Closed Concept Glossary\n\n"
        "| Concept | Code Symbol / File | Meaning |\n"
        "| :--- | :--- | :--- |\n"
        "| `booking-slot` | `reserveSlot` (`src/lib/bookings/slot.ts`) | Atomic reservation slot |\n",
        encoding="utf-8",
    )
    win_report = validate_ontology(win_bad)
    assert win_report.has_errors is True, "Absolute Windows path in Contracts column must emit an ERROR"


# =============================================================================
# [AC-03] Bounded <= 15L Navigation Injection of Contracts & Observability
# =============================================================================


def test_ac03_navigation_injects_matched_contracts_and_observability_pointer(tmp_path: Path) -> None:
    from tools.brigade.navigation import build_navigation_context

    repo = tmp_path / "v12_nav_repo"
    (repo / "src" / "lib" / "bookings").mkdir(parents=True)
    (repo / "src" / "lib" / "bookings" / "slot.ts").write_text("export const slot = 1;\n", encoding="utf-8")
    (repo / "src" / "lib" / "billing").mkdir(parents=True)
    (repo / "src" / "lib" / "billing" / "invoice.ts").write_text("export const inv = 1;\n", encoding="utf-8")
    (repo / "CONTEXT.md").write_text(V12_4COL_CONTEXT_MD, encoding="utf-8")

    # Matched domain WITH contracts + Observability Surface
    out_bookings = build_navigation_context(
        repo,
        target_paths=["src/lib/bookings/slot.ts"],
        domain="bookings",
    )
    lines = [ln for ln in out_bookings.splitlines() if ln.strip()]
    assert len(lines) <= 15, f"Exceeded 15-line nav cap:\n{out_bookings}"

    contract_lines = [ln for ln in lines if ln.startswith("Contracts:")]
    assert len(contract_lines) == 1, f"Expected exactly 1 Contracts: line, got:\n{out_bookings}"
    assert "schemas/booking.json" in contract_lines[0]
    assert "openapi/bookings.yaml" in contract_lines[0]

    obs_lines = [ln for ln in lines if ln.startswith("Observability:")]
    assert len(obs_lines) == 1, f"Expected exactly 1 Observability: line, got:\n{out_bookings}"
    assert "CONTEXT.md#observability-surface" in obs_lines[0]
    assert "Logger" in obs_lines[0]
    assert "Error Tracker" in obs_lines[0]

    # Matched domain with '-' contracts emits NO Contracts: line, still emits Observability:
    out_billing = build_navigation_context(
        repo,
        target_paths=["src/lib/billing/invoice.ts"],
        domain="billing",
    )
    assert not any(ln.startswith("Contracts:") for ln in out_billing.splitlines()), (
        f"Domain with '-' contracts must not emit Contracts: line:\n{out_billing}"
    )
    assert "Observability: CONTEXT.md#observability-surface" in out_billing

    # Path-glob match even when domain="" still resolves Contracts:
    out_by_path = build_navigation_context(
        repo,
        target_paths=["src/lib/bookings/slot.ts"],
        domain="",
    )
    assert any(
        ln.startswith("Contracts:") and "schemas/booking.json" in ln
        for ln in out_by_path.splitlines()
    ), f"Expected Contracts: injection via path-glob match:\n{out_by_path}"


def test_ac03_navigation_strictly_enforces_15_line_cap_when_all_buckets_saturated(tmp_path: Path) -> None:
    from tools.brigade.navigation import build_navigation_context

    repo = tmp_path / "saturated_nav"
    (repo / "src" / "lib" / "bookings").mkdir(parents=True)
    (repo / "src" / "lib" / "bookings" / "repo.ts").write_text("export const x = 1;\n", encoding="utf-8")

    # Saturated specs/INDEX.md (8 matching rows)
    (repo / "specs").mkdir(parents=True)
    index_rows = ["| Domain | File | Notes |", "| :--- | :--- | :--- |"] + [
        f"| bookings | [repo.ts](../src/lib/bookings/repo.ts) | Index row {i} |" for i in range(8)
    ]
    (repo / "specs" / "INDEX.md").write_text("\n".join(index_rows) + "\n", encoding="utf-8")

    # Saturated CONTEXT.md (4-col Contracts + 5 Observability rows + 6 matching glossary rows)
    glossary_extra = "\n".join(
        f"| `bookings-rule-{i}` | `fn{i}` (`src/lib/bookings/repo.ts`) | Bookings rule {i} |"
        for i in range(6)
    )
    (repo / "CONTEXT.md").write_text(V12_4COL_CONTEXT_MD + glossary_extra + "\n", encoding="utf-8")

    # Saturated canonical docs/bookings/DOMAIN.md (5 invariants)
    (repo / "docs" / "bookings").mkdir(parents=True)
    (repo / "docs" / "bookings" / "DOMAIN.md").write_text(
        "# Domain: bookings\n\n"
        "- **Owner / DRI:** @bookings\n"
        "- **Concepts:** `booking-slot`\n\n"
        "## Living Invariants\n"
        + "\n".join(f"- **[INV-BOOK-{i}]** Saturated invariant number {i}." for i in range(5))
        + "\n",
        encoding="utf-8",
    )

    # Saturated AGENTS.md env facts (4 facts)
    (repo / "AGENTS.md").write_text(
        "# Agents\n\n## 🌍 Repo Environment & Verification Facts\n"
        + "\n".join(f"- Env fact {i}: verify command {i}" for i in range(4))
        + "\n",
        encoding="utf-8",
    )

    # Saturated git co-changes (6 neighbors)
    _init_git_repo(repo)
    for i in range(6):
        (repo / "src" / "lib" / "bookings" / f"peer_{i}.ts").write_text("export const p = 1;\n", encoding="utf-8")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "chore: initial saturated cochanges")

    out = build_navigation_context(
        repo,
        target_paths=["src/lib/bookings/repo.ts"],
        domain="bookings",
    )
    all_lines = out.splitlines()
    non_empty_lines = [ln for ln in all_lines if ln.strip()]
    assert len(all_lines) <= 15, f"build_navigation_context exceeded 15 lines ({len(all_lines)}):\n{out}"
    assert len(non_empty_lines) <= 15, f"Non-empty lines exceeded 15 ({len(non_empty_lines)}):\n{out}"
    assert len([ln for ln in all_lines if ln.startswith("Contracts:")]) == 1, (
        f"Expected Contracts: pointer line within 15-line cap:\n{out}"
    )
    assert len([ln for ln in all_lines if ln.startswith("Observability:")]) == 1, (
        f"Expected Observability: pointer line within 15-line cap:\n{out}"
    )


def test_ac03_deeds_ignores_legacy_contracts_meta_bullet() -> None:
    from tools.brigade.nav.deeds import _extract_deed_body_lines, _is_canonical_meta_bullet

    assert _is_canonical_meta_bullet("- **Contracts:** `schemas/a.json`") is True
    assert _is_canonical_meta_bullet("- **contracts:** `schemas/a.json`") is True

    body = (
        "# Domain: bookings\n"
        "- **Paths:** `src/lib/bookings/**`\n"
        "- **Owner / DRI:** @bookings\n"
        "- **Concepts:** `booking-slot`\n"
        "- **Contracts:** `schemas/booking.json`\n"
        "- **[INV-1]** First invariant\n"
        "- **[INV-2]** Second invariant\n"
        "- **[INV-3]** Third invariant\n"
    )
    extracted = _extract_deed_body_lines(body, ROOT_DIR / "docs" / "bookings", ROOT_DIR, cap=3)
    assert len(extracted) == 3
    assert all("Contracts:" not in ln for ln in extracted)
    assert any("INV-3" in ln for ln in extracted)


# =============================================================================
# [AC-06] Self-Ontology Dogfooding & Clean Ontology Validation
# =============================================================================


def test_ac06_edge_self_ontology_v1_2_and_zero_code_leaks() -> None:
    from tools.drift.domain_doc import parse_canonical_domain_doc
    from tools.drift.models import parse_context_v1_2
    from tools.drift.ontology_validator import validate_ontology

    context_text = (ROOT_DIR / "CONTEXT.md").read_text(encoding="utf-8-sig")
    assert "| Domain | Paths | Owner | Contracts |" in context_text, (
        "Root CONTEXT.md ## Domain Map must be upgraded to 4-column v1.2 format with Contracts"
    )
    assert "## Observability Surface" in context_text, (
        "Root CONTEXT.md must define ## Observability Surface"
    )

    meta = parse_context_v1_2(context_text)
    assert 5 <= len(meta.observability_rows) <= 8, (
        f"Root CONTEXT.md ## Observability Surface must have 5-8 rows, got {len(meta.observability_rows)}"
    )
    obs_blob = " ".join(" ".join(row) for row in meta.observability_rows).lower()
    for expected_surface in ("flight recorder", "heat sentinel", "gate", "drift", "doctor"):
        assert expected_surface in obs_blob, (
            f"Root CONTEXT.md ## Observability Surface missing '{expected_surface}'"
        )

    for required_concept in (
        "observability-surface",
        "observability-hygiene-gate",
        "python-type-annotation-gate",
    ):
        assert required_concept in meta.concept_ids, (
            f"Root CONTEXT.md missing closed concept '{required_concept}'"
        )

    drift_doc = parse_canonical_domain_doc(
        (ROOT_DIR / "docs" / "drift" / "DOMAIN.md").read_text(encoding="utf-8-sig"),
        doc_path="docs/drift/DOMAIN.md",
        fallback_domain="drift",
    )
    assert "observability-surface" in drift_doc.concepts, (
        "docs/drift/DOMAIN.md must reference closed concept 'observability-surface'"
    )

    qg_doc = parse_canonical_domain_doc(
        (ROOT_DIR / "docs" / "quality-gates" / "DOMAIN.md").read_text(encoding="utf-8-sig"),
        doc_path="docs/quality-gates/DOMAIN.md",
        fallback_domain="quality-gates",
    )
    assert "observability-hygiene-gate" in qg_doc.concepts, (
        "docs/quality-gates/DOMAIN.md must reference closed concept 'observability-hygiene-gate'"
    )
    assert "python-type-annotation-gate" in qg_doc.concepts, (
        "docs/quality-gates/DOMAIN.md must reference closed concept 'python-type-annotation-gate'"
    )

    report = validate_ontology(ROOT_DIR)
    assert report.skipped is False
    assert report.has_errors is False, f"Ontology validation errors on repo: {report.issues}"
    assert report.issues == [], f"Expected 0 ontology issues (including CODE_LEAK_IN_DOMAIN_DOC), got: {report.issues}"
