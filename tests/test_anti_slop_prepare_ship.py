"""
Hermetic RED TDD contract tests for Slice 1 (#16 — Parent Spec #15:
Anti-Slop Artifacts & GitHub-First Spec Lifecycle: Human-First prepare-ship PR Engine).

Covers all 6 Slice 1 acceptance criteria:
1. Briefing & Numstat: `### 1-Minute Briefing` first inside `## Summary` (<= 8 content lines)
   for Tier 1 & Tier 2 with `Prod: +X/-Y | Tests: +A/-B | Docs/Other: +D/-E` classified via
   `tools/gate_static.py` (`is_excluded_non_prod_path`, `PRODUCTION_CODE_SUFFIXES`) and safe
   binary (`- -`) numstat handling.
2. Anchor-Only Specs & Zero-Disk Tier 2 Discovery: unanchored stale `.edge/specs/*.md` (and
   their Mermaid blocks) never leak; zero-disk `discover_tracker_spec_candidates` precedence
   (1) explicit `--issue`/`--parent-issue`, (2) `git log base..HEAD` trailers (`Parent Spec: #P`,
   `Closes #N`), (3) `brigade.json` `active_ticket` + `history` in `base..HEAD`, with graceful
   offline/auth warning degradation.
3. Spec List Deduplication: Tier 2 keeps `### Included Specs & Realization` in `## Summary`,
   zero `- **Spec (...):**` wall, and compact `#N`/slug refs in `## Evidence`.
4. Summary Sanitizer & Domain Vocabulary: `_extract_spec_title_and_summary` strips leading
   `---...---` YAML frontmatter and TOC links while preserving `Summary:` / `Key: Value` prose;
   `_read_context_terms` returns `[]` on empty tokens or 0 hits and omits Domain Vocabulary line.
5. Concrete AC Evidence & Safe Table Cells: `_format_realization_subsection` &
   `compute_realization_audit` collapse `\\n`, escape `|`, cap expectation cells `<= 120` chars,
   cite up to 2 concrete file/QA/Examiner paths, and fall back to `"Unverified — check diff"`.
6. Dogfood & Hermeticity: all fixtures live strictly inside `tmp_path`.
"""

import ast
import inspect
import json
import logging
import re
import shutil
import struct
import subprocess
import sys
import zlib
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools.brigade import ship_prep, ship_tracker
from tools.brigade.models import CycleState, Ticket
from tools.brigade.ship.models import RealizationAudit, SpecDigest, SpecShipPlan
from tools.brigade.ship.realization import compute_realization_audit
from tools.brigade.ship.render_sections import _format_realization_subsection
from tools.tracker.local_backend import LocalTrackerBackend


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _make_solid_png(width: int = 2, height: int = 2, rgb: Tuple[int, int, int] = (10, 20, 30)) -> bytes:
    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw))
        + _chunk(b"IEND", b"")
    )


def _init_repo(
    repo_dir: Path,
    *,
    base_branch: str = "staging",
    dev_branch: Optional[str] = "development",
    remote_url: Optional[str] = None,
) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init", "-b", base_branch)
    _git(repo_dir, "config", "user.email", "test@edge.local")
    _git(repo_dir, "config", "user.name", "Edge Test")
    (repo_dir / ".gitignore").write_text(".edge/\n", encoding="utf-8")
    (repo_dir / "README.md").write_text("# Test Repo\n", encoding="utf-8")
    _git(repo_dir, "add", ".gitignore", "README.md")
    _git(repo_dir, "commit", "--no-gpg-sign", "-m", f"chore: init {base_branch}")
    if remote_url:
        _git(repo_dir, "remote", "add", "origin", remote_url)
    if dev_branch:
        _git(repo_dir, "checkout", "-b", dev_branch)
    return repo_dir


def _write_commit(repo: Path, files: Dict[str, str], message: str) -> str:
    for rel, content in files.items():
        full = repo / rel
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(content, encoding="utf-8")
    _git(repo, "add", *files.keys())
    _git(repo, "commit", "--no-gpg-sign", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _extract_section(body: str, heading: str) -> str:
    lines = body.splitlines()
    start: Optional[int] = None
    level = len(heading) - len(heading.lstrip("#"))
    for idx, ln in enumerate(lines):
        if ln.strip() == heading:
            start = idx + 1
            break
    if start is None:
        return ""
    out: List[str] = []
    for ln in lines[start:]:
        s = ln.strip()
        if s.startswith("#"):
            cur_level = len(s) - len(s.lstrip("#"))
            if cur_level <= level:
                break
        out.append(ln)
    return "\n".join(out)


def _extract_briefing_lines(body: str) -> Tuple[List[str], List[str]]:
    """Returns (all_h3_headings_in_summary, non_empty_briefing_content_lines)."""
    summary_block = _extract_section(body, "## Summary")
    h3s = [ln.strip() for ln in summary_block.splitlines() if ln.strip().startswith("### ")]
    briefing_block = _extract_section(summary_block, "### 1-Minute Briefing")
    content_lines = [ln for ln in briefing_block.splitlines() if ln.strip()]
    return h3s, content_lines


def _split_unescaped_pipes(row_line: str) -> List[str]:
    stripped = row_line.strip()
    assert stripped.startswith("|") and stripped.endswith("|"), f"Malformed table row: {row_line!r}"
    inner = stripped[1:-1]
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", inner)]


# =============================================================================
# 1. Briefing & Numstat
# =============================================================================


class TestBriefingAndNumstat:
    def test_tier1_and_tier2_emit_one_minute_briefing_first_in_summary_within_8_lines(
        self, tmp_path: Path
    ) -> None:
        repo = _init_repo(tmp_path / "repo")
        arch = repo / ".edge" / "archive" / "specs"
        arch.mkdir(parents=True, exist_ok=True)
        (arch / "alpha.md").write_text(
            "---\nexpected_files:\n  - src/alpha.py\n---\n\n"
            "# Alpha Engine\n\nSummary: Implements alpha engine.\n",
            encoding="utf-8",
        )
        (arch / "beta.md").write_text(
            "---\nexpected_files:\n  - src/beta.py\n---\n\n"
            "# Beta Engine\n\nSummary: Implements beta engine.\n",
            encoding="utf-8",
        )
        _write_commit(
            repo,
            {
                "src/alpha.py": "def alpha():\n    return 1\n",
                "src/beta.py": "def beta():\n    return 2\n",
            },
            "feat(alpha, beta): deliver alpha and beta engines",
        )

        ok, res, err = ship_prep.prepare_ship_payload(repo, base_branch="staging")
        assert ok, err
        assert len(res.spec_plans) == 2

        # Tier 2 top-level body + Tier 1 per-plan bodies
        bodies = [
            ("tier2_pr", res.pr_body),
            ("tier2_show_me", res.show_me_body),
            ("tier1_alpha", res.spec_plans[0].pr_body),
            ("tier1_beta", res.spec_plans[1].pr_body),
        ]
        for label, body in bodies:
            assert "## Summary" in body, f"{label} missing ## Summary"
            assert "## Evidence" in body, f"{label} missing ## Evidence"
            h3s, content_lines = _extract_briefing_lines(body)
            assert h3s and h3s[0] == "### 1-Minute Briefing", (
                f"{label}: expected '### 1-Minute Briefing' as first subsection in ## Summary, got {h3s}"
            )
            assert 1 <= len(content_lines) <= 8, (
                f"{label}: expected 1..8 non-empty content lines in ### 1-Minute Briefing, "
                f"got {len(content_lines)}: {content_lines}"
            )
            assert body.index("## Summary") < body.index("### 1-Minute Briefing") < body.index("## Evidence")

    def test_numstat_classifies_prod_tests_docs_via_gate_static_and_handles_binary_rows(
        self, tmp_path: Path
    ) -> None:
        repo = _init_repo(tmp_path / "repo", dev_branch=None)
        # Seed base files on staging so deletions are deterministic too
        _write_commit(
            repo,
            {
                "src/core/engine.py": "a = 1\nb = 2\nc = 3\n",
                "src/ui/widget.ts": "export const w = 1;\nexport const z = 2;\n",
                "tests/test_engine.py": "def test_a(): pass\ndef test_b(): pass\ndef test_c(): pass\ndef test_d(): pass\n",
                "docs/delivery/guide.md": "# Guide\nold line\n",
            },
            "chore: seed base files on staging",
        )
        _git(repo, "checkout", "-b", "development")

        # Create anchored spec covering the changed files so Tier 1 plan & Tier 2 top-level share the exact diff
        spec_dir = repo / ".edge" / "specs"
        spec_dir.mkdir(parents=True, exist_ok=True)
        (spec_dir / "numstat-check.md").write_text(
            "---\n"
            "expected_files:\n"
            "  - src/core/engine.py\n"
            "  - src/ui/widget.ts\n"
            "  - tests/test_engine.py\n"
            "  - docs/delivery/guide.md\n"
            "  - config/app.yaml\n"
            "  - assets/logo.png\n"
            "---\n\n"
            "# Numstat Check\n\n"
            "Summary: Verify deterministic numstat classification.\n",
            encoding="utf-8",
        )

        # Prod: src/core/engine.py (+10/-2) + src/ui/widget.ts (+5/-1) => +15/-3
        prod_py = "a = 1\n" + "".join(f"p_{i} = {i}\n" for i in range(10))
        prod_ts = "export const w = 1;\n" + "".join(f"export const v{i} = {i};\n" for i in range(5))
        # Tests: tests/test_engine.py (+20/-4) => +20/-4
        test_py = "".join(f"def test_new_{i}(): assert True\n" for i in range(20))
        # Docs/Other: docs/delivery/guide.md (+8/-1) + config/app.yaml (+3/-0) => +11/-1
        docs_md = "# Guide\n" + "".join(f"doc line {i}\n" for i in range(8))
        cfg_yaml = "k1: v1\nk2: v2\nk3: v3\n"

        for rel, content in (
            ("src/core/engine.py", prod_py),
            ("src/ui/widget.ts", prod_ts),
            ("tests/test_engine.py", test_py),
            ("docs/delivery/guide.md", docs_md),
            ("config/app.yaml", cfg_yaml),
        ):
            full = repo / rel
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(content, encoding="utf-8")

        # Binary PNG file -> `git diff --numstat` emits `-\t-\tassets/logo.png`
        bin_path = repo / "assets" / "logo.png"
        bin_path.parent.mkdir(parents=True, exist_ok=True)
        bin_path.write_bytes(_make_solid_png(4, 4, (50, 100, 150)))

        _git(repo, "add", "src", "tests", "docs", "config", "assets")
        _git(repo, "commit", "--no-gpg-sign", "-m", "feat(numstat-check): update prod, tests, docs, and binary")

        ok, res, err = ship_prep.prepare_ship_payload(repo, base_branch="staging")
        assert ok, f"prepare_ship_payload crashed or failed on binary numstat: {err}"
        assert len(res.spec_plans) == 1

        expected_split = "Prod: +15/-3 | Tests: +20/-4 | Docs/Other: +11/-1"
        for label, body in (("tier2", res.pr_body), ("tier1", res.spec_plans[0].pr_body)):
            _, briefing_lines = _extract_briefing_lines(body)
            briefing_text = "\n".join(briefing_lines)
            assert expected_split in briefing_text, (
                f"{label} briefing missing exact numstat split '{expected_split}'. Got:\n{briefing_text}"
            )
            assert re.search(r"\b1\s+binary\b|\bbinary\b[^\n]*\b1\b", briefing_text, re.IGNORECASE), (
                f"{label} briefing should report binary file count (1 binary). Got:\n{briefing_text}"
            )

    def test_ship_numstat_reuses_gate_static_classifier_helpers(self) -> None:
        ship_dir = ROOT_DIR / "tools" / "brigade" / "ship"
        imported_from_gate_static = set()
        for py_file in sorted(ship_dir.glob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module == "tools.gate_static":
                    for alias in node.names:
                        imported_from_gate_static.add(alias.name)
        assert "is_excluded_non_prod_path" in imported_from_gate_static, (
            "tools/brigade/ship must reuse is_excluded_non_prod_path from tools.gate_static"
        )
        assert "PRODUCTION_CODE_SUFFIXES" in imported_from_gate_static, (
            "tools/brigade/ship must reuse PRODUCTION_CODE_SUFFIXES from tools.gate_static"
        )


# =============================================================================
# 2. Anchor-Only Specs & Zero-Disk Tier 2 Discovery
# =============================================================================


class TestAnchorOnlyAndZeroDiskDiscovery:
    def test_unanchored_stale_disk_specs_and_mermaid_never_leak_into_tier2(
        self, tmp_path: Path
    ) -> None:
        # Case A: Zero anchored disk specs + stale unanchored .edge/specs/*.md overlapping diff
        repo_a = _init_repo(tmp_path / "repo_zero_anchors")
        specs_a = repo_a / ".edge" / "specs"
        specs_a.mkdir(parents=True, exist_ok=True)
        (specs_a / "stale-unanchored.md").write_text(
            "---\nexpected_files:\n  - src/core/shared.py\n---\n\n"
            "# Stale Unanchored Feature\n\n"
            "Summary: Old abandoned spec that must not leak.\n\n"
            "```mermaid\n"
            "flowchart LR\n"
            "  StaleLeakA --> NeverShowA\n"
            "```\n",
            encoding="utf-8",
        )
        _write_commit(repo_a, {"src/core/shared.py": "VALUE = 1\n"}, "feat: update shared helper")

        changed_a = _git(repo_a, "diff", "--name-only", "staging..HEAD").splitlines()
        discovered_a = ship_prep.discover_changed_specs(repo_a, "staging", changed_a, [])
        assert discovered_a == [], f"Unanchored stale spec leaked into discover_changed_specs: {discovered_a}"

        ok_a, res_a, err_a = ship_prep.prepare_ship_payload(repo_a, base_branch="staging")
        assert ok_a, err_a
        assert res_a.specs_linked == [], f"Stale spec leaked into specs_linked: {res_a.specs_linked}"
        assert "stale-unanchored" not in res_a.pr_body
        assert "StaleLeakA" not in res_a.pr_body

        # Case B: One anchored spec + one unanchored stale spec overlapping an uncovered changed file
        repo_b = _init_repo(tmp_path / "repo_one_anchor")
        specs_b = repo_b / ".edge" / "specs"
        specs_b.mkdir(parents=True, exist_ok=True)
        (specs_b / "anchored-alpha.md").write_text(
            "---\nexpected_files:\n  - src/core/alpha.py\n---\n\n"
            "# Anchored Alpha\n\nSummary: Real delivered slice.\n",
            encoding="utf-8",
        )
        (specs_b / "stale-uncovered.md").write_text(
            "---\nexpected_files:\n  - src/core/other.py\n---\n\n"
            "# Stale Uncovered Spec\n\n"
            "```mermaid\n"
            "flowchart LR\n"
            "  StaleLeakB --> NeverShowB\n"
            "```\n",
            encoding="utf-8",
        )
        _write_commit(
            repo_b,
            {
                "src/core/alpha.py": "ALPHA = 1\n",
                "src/core/other.py": "OTHER = 2\n",
            },
            "feat(anchored-alpha): deliver alpha and touch other helper",
        )

        ok_b, res_b, err_b = ship_prep.prepare_ship_payload(repo_b, base_branch="staging")
        assert ok_b, err_b
        assert res_b.specs_linked == [".edge/specs/anchored-alpha.md"]
        assert "stale-uncovered" not in res_b.pr_body
        assert "StaleLeakB" not in res_b.pr_body

    def test_zero_disk_tier2_discovery_precedence_explicit_then_trailers_then_brigade_history(
        self, tmp_path: Path
    ) -> None:
        # 1. Verify discover_tracker_spec_candidates supports base ref scoping
        sig = inspect.signature(ship_tracker.discover_tracker_spec_candidates)
        base_kw = next((k for k in ("base_ref", "eff_base", "base_branch", "base") if k in sig.parameters), None)
        assert base_kw is not None, (
            f"discover_tracker_spec_candidates must accept a base ref parameter for git log/history scoping; "
            f"got signature {sig}"
        )

        # Repo with ZERO .edge/specs/*.md on disk
        repo = _init_repo(tmp_path / "repo_zero_disk", dev_branch=None)
        local = LocalTrackerBackend(repo)
        p_issue = local.create_issue("Parent Epic #1", body="# Parent Epic\nOverview\n", labels=["spec"])
        trailer_issue = local.create_issue(
            "Trailer Slice #2",
            body="---\nexpected_files:\n  - src/core/trailer.py\n---\n\n# Trailer Slice\n\nSummary: From git trailer.\n",
            labels=["ticket"],
            parent_number=p_issue.number,
        )
        explicit_issue = local.create_issue(
            "Explicit Slice #3",
            body="---\nexpected_files:\n  - src/core/explicit.py\n---\n\n# Explicit Slice\n\nSummary: From explicit flag.\n",
            labels=["ticket"],
            parent_number=p_issue.number,
        )
        hist_issue = local.create_issue(
            "History Slice #4",
            body="---\nexpected_files:\n  - src/core/hist.py\n---\n\n# History Slice\n\nSummary: From brigade history.\n",
            labels=["ticket"],
            parent_number=p_issue.number,
        )
        active_issue = local.create_issue(
            "Active Slice #5",
            body="---\nexpected_files:\n  - src/core/active.py\n---\n\n# Active Slice\n\nSummary: From active ticket.\n",
            labels=["ticket"],
            parent_number=p_issue.number,
        )
        pre_base_issue = local.create_issue(
            "Old Pre-Base #6",
            body="---\nexpected_files:\n  - src/core/old.py\n---\n\n# Pre-Base Slice\n",
            labels=["ticket"],
        )

        # Pre-base commit on staging mentioning #6 (MUST NOT be discovered for staging..HEAD)
        _write_commit(repo, {"src/core/old.py": "OLD = 1\n"}, f"feat: old release\n\nCloses #{pre_base_issue.number}")
        _git(repo, "checkout", "-b", "development")

        # Write brigade.json containing active_ticket (#5), in-range history (#4), and stale pre-base history (#6)
        (repo / ".edge").mkdir(parents=True, exist_ok=True)
        brigade_data = {
            "base_branch": "staging",
            "current_state": CycleState.REVIEW.value,
            "active_ticket": Ticket(
                ticket_id="TICK-ACTIVE-5",
                track="feature",
                domain="delivery",
                rule_id="SLICE-5",
                severity="NORMAL",
                target_file="src/core/active.py",
                line_number=1,
                fingerprint="fp-5",
                description="Active",
                suggested_fix="Fix",
                issue_number=active_issue.number,
                parent_issue=p_issue.number,
                tracker_offline=True,
            ).to_dict(),
            "history": [
                {
                    "timestamp": "2020-01-01T00:00:00+00:00",
                    "from_state": "STAGING",
                    "to_state": "IDLE",
                    "success": True,
                    "message": "Old slice before base",
                    "details": {"issue_number": pre_base_issue.number},
                },
                {
                    "timestamp": "2099-01-01T00:00:00+00:00",
                    "from_state": "STAGING",
                    "to_state": "IDLE",
                    "success": True,
                    "message": "Recent slice in base..HEAD",
                    "details": {"issue_number": hist_issue.number, "parent_issue": p_issue.number},
                },
            ],
        }
        (repo / ".edge" / "brigade.json").write_text(json.dumps(brigade_data, indent=2), encoding="utf-8")

        # Precedence 3: NO trailers yet in staging..HEAD -> falls back to brigade.json active_ticket + in-range history
        _write_commit(
            repo,
            {"src/core/hist.py": "H = 1\n", "src/core/active.py": "A = 1\n"},
            "feat: deliver history and active slices without trailers",
        )
        cands_p3 = ship_tracker.discover_tracker_spec_candidates(repo, offline=True, **{base_kw: "staging"})
        assert f".edge/cache/issues/{active_issue.number}.md" in cands_p3
        assert f".edge/cache/issues/{hist_issue.number}.md" in cands_p3
        assert f".edge/cache/issues/{pre_base_issue.number}.md" not in cands_p3

        ok_p3, res_p3, err_p3 = ship_prep.prepare_ship_payload(repo, base_branch="staging", offline=True)
        assert ok_p3, err_p3
        assert {f"issue-{active_issue.number}", f"issue-{hist_issue.number}"}.issubset(
            {p.spec_slug for p in res_p3.spec_plans}
        )
        assert f"issue-{pre_base_issue.number}" not in {p.spec_slug for p in res_p3.spec_plans}

        # Precedence 2: Add commit with git log trailers in staging..HEAD -> trailers beat brigade.json
        _write_commit(
            repo,
            {"src/core/trailer.py": "T = 1\n"},
            f"feat: deliver trailer slice\n\nCloses #{trailer_issue.number}\nParent Spec: #{p_issue.number}",
        )
        cands_p2 = ship_tracker.discover_tracker_spec_candidates(repo, offline=True, **{base_kw: "staging"})
        assert cands_p2 == [f".edge/cache/issues/{trailer_issue.number}.md"], (
            f"Precedence 2 (git log trailers) must beat brigade.json fallback; got {cands_p2}"
        )

        ok_p2, res_p2, err_p2 = ship_prep.prepare_ship_payload(repo, base_branch="staging", offline=True)
        assert ok_p2, err_p2
        assert [p.spec_slug for p in res_p2.spec_plans] == [f"issue-{trailer_issue.number}"]
        assert f"Closes #{trailer_issue.number}" in res_p2.pr_body
        assert f"Parent Spec: #{p_issue.number}" in res_p2.pr_body
        assert f"Closes #{p_issue.number}" not in res_p2.pr_body

        # Precedence 1: Explicit --issue / --parent-issue beats both git trailers and brigade.json
        cands_p1 = ship_tracker.discover_tracker_spec_candidates(
            repo,
            issue_numbers=[explicit_issue.number],
            parent_issue=p_issue.number,
            offline=True,
            **{base_kw: "staging"},
        )
        assert cands_p1 == [f".edge/cache/issues/{explicit_issue.number}.md"]

        ok_p1, res_p1, err_p1 = ship_prep.prepare_ship_payload(
            repo,
            base_branch="staging",
            issue_numbers=[explicit_issue.number],
            parent_issue=p_issue.number,
            offline=True,
        )
        assert ok_p1, err_p1
        assert [p.spec_slug for p in res_p1.spec_plans] == [f"issue-{explicit_issue.number}"]

    def test_zero_disk_discovery_degrades_gracefully_with_warning_on_offline_or_auth_error(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        repo = _init_repo(
            tmp_path / "repo_offline_warn",
            remote_url="https://github.com/acme/widgets.git",
        )
        _write_commit(
            repo,
            {"src/core/offline.py": "OFFLINE = 1\n"},
            "feat: commit with tracker trailers\n\nCloses #42\nParent Spec: #10",
        )

        monkeypatch.delenv("EDGE_TRACKER", raising=False)
        monkeypatch.setattr(shutil, "which", lambda _name, *_a, **_kw: None)

        with caplog.at_level(logging.WARNING):
            ok, res, err = ship_prep.prepare_ship_payload(repo, base_branch="staging")

        captured = capsys.readouterr()
        assert ok, f"Auto-discovery should degrade gracefully on offline/auth error, not fail: {err}"
        assert res.specs_linked == []
        warn_text = (captured.err + "\n" + captured.out + "\n" + caplog.text).lower()
        assert any(tok in warn_text for tok in ("warn", "offline", "tracker", "auth", "skip")), (
            f"Expected graceful warning on stderr/log when tracker discovery degrades, got: {warn_text!r}"
        )


# =============================================================================
# 3. Spec List Deduplication
# =============================================================================


class TestSpecListDeduplication:
    def test_tier2_pr_body_deduplicates_spec_lists_across_summary_and_evidence(
        self, tmp_path: Path
    ) -> None:
        repo = _init_repo(tmp_path / "repo_dedup")
        local = LocalTrackerBackend(repo)
        parent = local.create_issue("Parent Epic", body="# Parent Epic\n", labels=["spec"])
        c1 = local.create_issue(
            "Slice One",
            body="---\nexpected_files:\n  - src/one.py\n---\n\n# Slice One\n\nSummary: First slice.\n",
            labels=["ticket"],
            parent_number=parent.number,
        )
        c2 = local.create_issue(
            "Slice Two",
            body="---\nexpected_files:\n  - src/two.py\n---\n\n# Slice Two\n\nSummary: Second slice.\n",
            labels=["ticket"],
            parent_number=parent.number,
        )
        _write_commit(
            repo,
            {"src/one.py": "ONE = 1\n", "src/two.py": "TWO = 2\n"},
            f"feat: deliver both slices\n\nCloses #{c1.number}\nCloses #{c2.number}\nParent Spec: #{parent.number}",
        )

        ok, res, err = ship_prep.prepare_ship_payload(repo, base_branch="staging", offline=True)
        assert ok, err
        summary_block = _extract_section(res.pr_body, "## Summary")
        evidence_block = _extract_section(res.pr_body, "## Evidence")

        # 1. Keep ### Included Specs & Realization in ## Summary
        assert "### Included Specs & Realization" in summary_block
        assert "Slice One" in summary_block
        assert "Slice Two" in summary_block

        # 2. Zero `- **Spec (...):**` wall in Tier 2 ## Summary
        assert "- **Spec (" not in summary_block, (
            f"Tier 2 ## Summary must NOT emit '- **Spec (...):**' wall:\n{summary_block}"
        )

        # 3. Compact `#N` refs in ## Evidence (excluding PR footer links), zero full path wall
        ev_body_only = "\n".join(
            ln for ln in evidence_block.splitlines()
            if not ln.strip().startswith(("Closes #", "Parent Spec: #"))
        )
        assert f"#{c1.number}" in ev_body_only, f"Expected compact '#{c1.number}' ref in ## Evidence:\n{ev_body_only}"
        assert f"#{c2.number}" in ev_body_only, f"Expected compact '#{c2.number}' ref in ## Evidence:\n{ev_body_only}"
        assert f".edge/cache/issues/{c1.number}.md" not in evidence_block, (
            f"## Evidence must not repeat full spec path wall:\n{evidence_block}"
        )
        assert f".edge/cache/issues/{c2.number}.md" not in evidence_block

    def test_tier1_pr_body_keeps_single_spec_line_and_compact_evidence_ref(
        self, tmp_path: Path
    ) -> None:
        repo = _init_repo(tmp_path / "repo_tier1_dedup")
        local = LocalTrackerBackend(repo)
        c1 = local.create_issue(
            "Single Slice",
            body="---\nexpected_files:\n  - src/single.py\n---\n\n# Single Slice\n\nSummary: One focused slice.\n",
            labels=["ticket"],
        )
        _write_commit(repo, {"src/single.py": "SINGLE = 1\n"}, f"feat: single\n\nCloses #{c1.number}")

        ok, res, err = ship_prep.prepare_ship_payload(
            repo, base_branch="staging", issue_numbers=[c1.number], offline=True
        )
        assert ok, err
        assert len(res.spec_plans) == 1
        plan_body = res.spec_plans[0].pr_body
        summary_block = _extract_section(plan_body, "## Summary")
        evidence_block = _extract_section(plan_body, "## Evidence")

        ev_body_only = "\n".join(
            ln for ln in evidence_block.splitlines()
            if not ln.strip().startswith(("Closes #", "Parent Spec: #"))
        )
        assert "### Included Specs & Realization" not in summary_block
        assert summary_block.count("- **Spec (") <= 1
        assert f"#{c1.number}" in ev_body_only, f"Expected compact '#{c1.number}' ref in ## Evidence:\n{ev_body_only}"
        assert f".edge/cache/issues/{c1.number}.md" not in evidence_block


# =============================================================================
# 4. Summary Sanitizer & Domain Vocabulary
# =============================================================================


class TestSummarySanitizerAndDomainVocabulary:
    def test_extract_spec_title_and_summary_strips_leading_yaml_and_toc_preserves_body_prose(
        self,
    ) -> None:
        lines_with_yaml_and_toc = [
            "---",
            "slug: billing-engine",
            "expected_files:",
            "  - src/core/billing.ts",
            "status: approved",
            "---",
            "",
            "# Billing Engine",
            "",
            "- [1. Overview](#1-overview)",
            "* [2. Invariants](#2-invariants)",
            "1. [3. Architecture](#3-architecture)",
            "",
            "Summary: Deterministic invoice totals with currency rounding.",
            "Owner: Delivery Team",
        ]
        title, summary = ship_prep._extract_spec_title_and_summary(lines_with_yaml_and_toc, "fallback")
        assert title == "Billing Engine"
        assert "slug:" not in summary
        assert "expected_files" not in summary
        assert "src/core/billing.ts" not in summary
        assert "status:" not in summary
        assert "[1. Overview](#1-overview)" not in summary
        assert "[2. Invariants](#2-invariants)" not in summary
        assert "[3. Architecture](#3-architecture)" not in summary
        assert "Summary: Deterministic invoice totals with currency rounding." in summary
        assert "Owner: Delivery Team" in summary

        # Body without leading frontmatter keeps `Summary:` and survives mid-doc `---` rule
        lines_no_yaml = [
            "# Beta Payment Refund",
            "",
            "Summary: Processes automated refund reversal on cancelled bookings.",
            "",
            "---",
            "",
            "Follow-up note after rule.",
        ]
        title2, summary2 = ship_prep._extract_spec_title_and_summary(lines_no_yaml, "beta")
        assert title2 == "Beta Payment Refund"
        assert "Summary: Processes automated refund reversal on cancelled bookings." in summary2

    def test_read_context_terms_returns_empty_on_empty_tokens_or_zero_hits_and_omits_vocabulary_line(
        self, tmp_path: Path
    ) -> None:
        # 1. Closed Concept Glossary format (15 concepts)
        repo_closed = tmp_path / "closed"
        repo_closed.mkdir()
        rows = "\n".join(
            f"| `concept-{i}` | `sym_{i}` (`tools/mod_{i}.py`) | Meaning {i} |" for i in range(15)
        )
        (repo_closed / "CONTEXT.md").write_text(
            "# Context\n\n## Closed Concept Glossary\n\n"
            "| Concept | Code Symbol / File | Meaning |\n"
            "| :--- | :--- | :--- |\n"
            f"{rows}\n",
            encoding="utf-8",
        )
        assert ship_prep._read_context_terms(repo_closed, []) == [], (
            "Empty search_tokens on Closed Concept Glossary must return [], not 12-term dump"
        )
        assert ship_prep._read_context_terms(repo_closed, ["no_such_domain_xyz"]) == []
        assert ship_prep._read_context_terms(repo_closed, ["sym_3"]) == ["concept-3"]

        # 2. Legacy **bold** CONTEXT.md format (15 terms)
        repo_legacy = tmp_path / "legacy"
        repo_legacy.mkdir()
        bold_lines = "\n".join(f"- **Term{i}**: Definition for term {i}." for i in range(15))
        (repo_legacy / "CONTEXT.md").write_text(f"# Context\n\n{bold_lines}\n", encoding="utf-8")
        assert ship_prep._read_context_terms(repo_legacy, []) == [], (
            "Empty search_tokens on legacy CONTEXT.md must return [], not 12-term dump"
        )
        assert ship_prep._read_context_terms(repo_legacy, ["completely_unmatched_xyz"]) == [], (
            "0 domain hits on legacy CONTEXT.md must return [], not 12-term fallback dump"
        )
        assert ship_prep._read_context_terms(repo_legacy, ["term7"]) == ["Term7"]

        # 3. End-to-end PR body omits `- **Domain Vocabulary ...**` when 0 concepts match
        git_repo = _init_repo(tmp_path / "git_no_vocab")
        (git_repo / "CONTEXT.md").write_text(
            (repo_closed / "CONTEXT.md").read_text(encoding="utf-8"), encoding="utf-8"
        )
        _git(git_repo, "add", "CONTEXT.md")
        _git(git_repo, "commit", "--no-gpg-sign", "-m", "chore: add unrelated context glossary")
        _write_commit(git_repo, {"src/unmatched/foo.py": "FOO = 1\n"}, "feat: touch unmatched file")

        ok, res, err = ship_prep.prepare_ship_payload(git_repo, base_branch="staging")
        assert ok, err
        assert res.context_terms == []
        assert "Domain Vocabulary" not in res.pr_body


# =============================================================================
# 5. Concrete AC Evidence & Safe Table Cells
# =============================================================================


class TestConcreteACEvidenceAndSafeTableCells:
    def test_format_realization_subsection_collapses_newlines_escapes_pipes_and_caps_expectation_120(
        self,
    ) -> None:
        long_exp = "Validate deterministic rounding across multi-currency invoices " + ("x" * 140)
        audit = RealizationAudit(
            actual_code_files=["src/billing/invoice.py"],
            realized_files=["src/billing/invoice.py"],
            untouched_expected_files=[],
            unplanned_extra_files=[],
            file_tree_diff="```diff\n+ src/billing/invoice.py (expected)\n```",
            criteria_rows=[
                {
                    "id": "AC-01",
                    "expectation": "First line | with pipe\nSecond line | another pipe",
                    "status": "✅ Verified",
                    "evidence": "Line A | raw\nLine B",
                },
                {
                    "id": "AC-02",
                    "expectation": long_exp,
                    "status": "☑️ Implemented",
                    "evidence": "`src/billing/invoice.py`",
                },
            ],
        )

        lines = _format_realization_subsection(audit)
        row_lines = [ln for ln in lines if ln.startswith("| `AC-")]
        assert len(row_lines) == 2, f"Expected 2 single-line table rows, got: {row_lines}"

        # Row 1: newlines collapsed to spaces, pipes escaped, exactly 4 unescaped cells
        assert "\n" not in row_lines[0] and "\r" not in row_lines[0]
        cells_1 = _split_unescaped_pipes(row_lines[0])
        assert len(cells_1) == 4, f"Expected 4 table cells after escaping pipes, got {cells_1}"
        assert "\\|" in cells_1[1]
        assert "First line" in cells_1[1] and "Second line" in cells_1[1]
        assert "\\|" in cells_1[3]
        assert "Line A" in cells_1[3] and "Line B" in cells_1[3]

        # Row 2: expectation cell capped at <= 120 chars
        cells_2 = _split_unescaped_pipes(row_lines[1])
        assert len(cells_2) == 4
        assert len(cells_2[1]) <= 120, f"Expectation cell exceeded 120 chars ({len(cells_2[1])}): {cells_2[1]!r}"

    def test_compute_realization_audit_cites_up_to_two_concrete_paths_and_uses_unverified_fallback(
        self,
    ) -> None:
        digest = SpecDigest(
            path=".edge/cache/issues/16.md",
            title="Billing Engine",
            summary="Invoice calculations.",
            acceptance_criteria=[
                {
                    "id": "AC-01",
                    "title": "Invoice QA",
                    "expectation": "Verify invoice totals on checkout page",
                },
                {
                    "id": "AC-02",
                    "title": "Billing Modules",
                    "expectation": "Implement billing invoice tax rounding calculation",
                },
                {
                    "id": "AC-99",
                    "title": "Quantum Sync",
                    "expectation": "Quantum teleportation ledger synchronization",
                },
            ],
        )
        plan = SpecShipPlan(
            spec_slug="issue-16",
            spec_path=".edge/cache/issues/16.md",
            pr_branch="ship/issue-16",
            pr_title="feat(issue-16): Billing Engine",
            expected_files=[
                "src/billing/invoice.py",
                "src/billing/tax.py",
                "src/billing/rounding.py",
            ],
            matched_files=[
                "src/billing/invoice.py",
                "src/billing/tax.py",
                "src/billing/rounding.py",
                ".edge/qa/proofs/billing.json",
            ],
            verified_proofs=[
                {
                    "slug": "billing",
                    "path": ".edge/qa/proofs/billing.json",
                    "directives_checklist": {"AC-01": "Verified invoice totals on checkout page"},
                    "user_actions_executed": ["open checkout"],
                    "visited_urls": ["/checkout"],
                }
            ],
            spec_digest=digest,
        )

        # Without examiner receipt: AC-01 -> QA proof path; AC-02 -> <= 2 concrete realized paths; AC-99 -> fallback
        audit = compute_realization_audit(plan, digest, examiner_receipt=None)
        rows = {r["id"]: r for r in audit.criteria_rows}

        assert ".edge/qa/proofs/billing.json" in rows["AC-01"]["evidence"], (
            f"AC-01 should cite concrete QA proof path, got: {rows['AC-01']}"
        )

        ac2_ev = rows["AC-02"]["evidence"]
        assert "Diff / code realization" not in ac2_ev, (
            f"AC-02 must NOT use generic 'Diff / code realization', got: {ac2_ev!r}"
        )
        cited_paths = re.findall(r"src/billing/[a-z]+\.py", ac2_ev)
        assert 1 <= len(cited_paths) <= 2, (
            f"AC-02 must cite 1..2 concrete matched realized paths (not 0 and not >2), got {cited_paths} in {ac2_ev!r}"
        )

        assert rows["AC-99"]["evidence"] == "Unverified — check diff", (
            f"Unmatched AC-99 must fall back to 'Unverified — check diff', got: {rows['AC-99']}"
        )

        # With Examiner PASS seal & evidence_reviewed: must cite concrete paths (<= 2) and never generic boilerplate
        examiner = {
            "verdict": "PASS",
            "summary": "Reviewed billing implementation",
            "evidence_reviewed": [
                "src/billing/invoice.py",
                "src/billing/tax.py",
                "src/billing/rounding.py",
            ],
        }
        audit_ex = compute_realization_audit(plan, digest, examiner_receipt=examiner)
        for row in audit_ex.criteria_rows:
            assert "Diff / code realization" not in row["evidence"]
            ex_paths = re.findall(r"(?:src/billing/[a-z]+\.py|\.edge/qa/proofs/[a-z]+\.json)", row["evidence"])
            assert len(ex_paths) <= 2, f"Row {row['id']} cited >2 paths: {row['evidence']!r}"


# =============================================================================
# 6. Dogfood End-to-End Integration (Hermetic tmp_path)
# =============================================================================


class TestAntiSlopDogfoodEndToEnd:
    def test_dogfood_tier2_prepare_ship_zero_slop_end_to_end(self, tmp_path: Path) -> None:
        repo = _init_repo(tmp_path / "dogfood_repo", dev_branch=None)

        # Unmatched CONTEXT.md with 15 concepts seeded on staging (must NOT dump 12 terms)
        glossary_rows = "\n".join(
            f"| `unrelated-{i}` | `unused_{i}` (`tools/unused_{i}.py`) | Unused {i} |" for i in range(15)
        )
        (repo / "CONTEXT.md").write_text(
            "# Context\n\n## Closed Concept Glossary\n\n"
            "| Concept | Code Symbol / File | Meaning |\n"
            "| :--- | :--- | :--- |\n"
            f"{glossary_rows}\n",
            encoding="utf-8",
        )
        _git(repo, "add", "CONTEXT.md")
        _git(repo, "commit", "--no-gpg-sign", "-m", "chore: seed context on staging")
        _git(repo, "checkout", "-b", "development")

        # Stale unanchored disk spec with Mermaid leak (must NOT leak!)
        specs_dir = repo / ".edge" / "specs"
        specs_dir.mkdir(parents=True, exist_ok=True)
        (specs_dir / "legacy-stale-spec.md").write_text(
            "---\nexpected_files:\n  - src/core/engine.py\n---\n\n"
            "# Legacy Stale Spec\n\n"
            "```mermaid\nflowchart LR\n  ZombieStale --> LeakedNode\n```\n",
            encoding="utf-8",
        )

        # GitHub-first cached issue specs discovered via git log trailers (zero anchored disk specs)
        local = LocalTrackerBackend(repo)
        parent = local.create_issue("Parent Anti-Slop Epic", body="# Parent Epic\n", labels=["spec"])
        child = local.create_issue(
            "Anti-Slop PR Engine",
            body=(
                "---\n"
                "slug: anti-slop-pr\n"
                "expected_files:\n"
                "  - src/core/engine.py\n"
                "  - tests/test_engine.py\n"
                "  - docs/notes.md\n"
                "  - assets/badge.png\n"
                "---\n\n"
                "# Anti-Slop PR Engine\n\n"
                "- [Overview](#overview)\n"
                "1. [Criteria](#criteria)\n\n"
                "Summary: Concise human-first PR briefings with concrete evidence.\n\n"
                "| ID | Title | Expectation |\n"
                "| :--- | :--- | :--- |\n"
                "| AC-01 | Engine | Verify core engine numstat split works cleanly with "
                + ("detail " * 25)
                + " |\n"
                "| AC-99 | Unmatched | Completely unverified quantum flux |\n"
            ),
            labels=["ticket"],
            parent_number=parent.number,
        )

        # Commit prod + test + doc + binary files with trailer
        (repo / "src" / "core").mkdir(parents=True, exist_ok=True)
        (repo / "src" / "core" / "engine.py").write_text("def run():\n    return 1\n", encoding="utf-8")
        (repo / "tests").mkdir(parents=True, exist_ok=True)
        (repo / "tests" / "test_engine.py").write_text("def test_run():\n    assert True\n", encoding="utf-8")
        (repo / "docs").mkdir(parents=True, exist_ok=True)
        (repo / "docs" / "notes.md").write_text("# Notes\n", encoding="utf-8")
        (repo / "assets").mkdir(parents=True, exist_ok=True)
        (repo / "assets" / "badge.png").write_bytes(_make_solid_png())
        _git(repo, "add", "src", "tests", "docs", "assets")
        _git(
            repo,
            "commit",
            "--no-gpg-sign",
            "-m",
            f"feat: deliver anti-slop pr engine\n\nCloses #{child.number}\nParent Spec: #{parent.number}",
        )

        ok, res, err = ship_prep.prepare_ship_payload(repo, base_branch="staging", offline=True)
        assert ok, err
        assert [p.spec_slug for p in res.spec_plans] == [f"issue-{child.number}"]

        # Briefing & numstat checks on both Tier 2 and Tier 1
        for body in (res.pr_body, res.spec_plans[0].pr_body):
            h3s, b_lines = _extract_briefing_lines(body)
            assert h3s and h3s[0] == "### 1-Minute Briefing"
            assert 1 <= len(b_lines) <= 8
            assert "Prod: +2/-0 | Tests: +2/-0 | Docs/Other: +1/-0" in "\n".join(b_lines)

        # Zero stale leak, zero YAML frontmatter leak, zero TOC leak, zero 12-term dump
        assert "ZombieStale" not in res.pr_body
        assert "legacy-stale-spec" not in res.pr_body
        assert "slug: anti-slop-pr" not in res.spec_plans[0].pr_body
        assert "[Overview](#overview)" not in res.spec_plans[0].pr_body
        assert "Domain Vocabulary" not in res.pr_body

        # Tier 2 spec dedup & compact Evidence ref
        t2_summary = _extract_section(res.pr_body, "## Summary")
        t2_evidence = _extract_section(res.pr_body, "## Evidence")
        t2_ev_body = "\n".join(
            ln for ln in t2_evidence.splitlines()
            if not ln.strip().startswith(("Closes #", "Parent Spec: #"))
        )
        assert "### Included Specs & Realization" in t2_summary
        assert "- **Spec (" not in t2_summary
        assert f"#{child.number}" in t2_ev_body
        assert f".edge/cache/issues/{child.number}.md" not in t2_evidence

        # Tier 1 AC evidence & <= 120 char cap
        t1_body = res.spec_plans[0].pr_body
        assert "Diff / code realization" not in t1_body
        assert "Unverified — check diff" in t1_body
        ac_rows = [ln for ln in t1_body.splitlines() if ln.startswith("| `AC-")]
        assert len(ac_rows) == 2
        for row_ln in ac_rows:
            cells = _split_unescaped_pipes(row_ln)
            assert len(cells) == 4
            assert len(cells[1]) <= 120
