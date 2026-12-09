"""
Hermetic RED TDD contract tests for Slice 2 (#17 — Parent Spec #15:
GitHub-First Spec SSOT, Single-Artifact Critic, Hybrid specs/INDEX.md & Omit-Empty Artifacts).

Covers all 5 Slice 2 acceptance criteria:
1. Canonical Labels (`tools/tracker/models.py`): `spec` (`5319e7`) and `ticket` (`1d76db`)
   coexisting with all 10 legacy labels in `CANONICAL_LABELS`.
2. Single-Artifact Native-Swarm Critic (`tools/brigade/spec_critic.py`, `station_dispatch.py`,
   `tools/tracker/cache.py`): default `native_swarm` (`gemini-4-neon-high` in `pro`, zero
   external `agy` CLI subprocess spawned by default), gitignored `.edge/cache/critiques/`
   when `issue_number is None` (zero `.edge/specs/` or Brain Artifact sibling clutter),
   and P2P single-artifact `<details>` Critic Audit brief.
3. Hybrid `specs/INDEX.md` (`tools/brigade/nav/stale.py`): backward-compatible `Source`
   (`disk` | `github:#N`) column; bare `github:#\\d+` cells and `[text](github:#\\d+)` links
   treated as non-stale while missing disk paths remain `[STALE]`.
4. Omit-Empty Learnings (`tools/brigade/flight_recorder.py`): `FlightRecorder.save()` skips
   `<ticket_id>-learnings.md` when all 5 finding lists are empty (while still atomically
   writing `<ticket_id>.json`), and writes it when any of the 5 lists is non-empty.
5. Omit-Empty Drift (`tools/drift/diff_checks.py`): `_render_drift_report()` keeps all domains
   in `## Domain Status Matrix`, omits `## Detailed Audit Findings` completely when all domains
   are `CLEAN`, and emits `### Domain:` blocks only for non-`CLEAN` domains.
"""

import json
import sys
from pathlib import Path
from typing import List

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools.brigade import spec_critic, station_dispatch
from tools.brigade.flight_recorder import FlightRecorder
from tools.brigade.nav.stale import _annotate_stale_links, _is_target_stale
from tools.brigade.navigation import build_navigation_context
from tools.drift.diff_checks import _render_drift_report, check_drift
from tools.drift.models import DriftCheckResult, DriftStateStore
from tools.tracker.local_backend import LocalTrackerBackend
from tools.tracker.models import CANONICAL_LABELS


def _isolate_pro_tier_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tier: str = "pro") -> None:
    agy_dir = tmp_path / "antigravity"
    agy_dir.mkdir(parents=True, exist_ok=True)
    state_path = agy_dir / "edge_tier.json"
    state_path.write_text(
        json.dumps(
            {
                "tier": tier,
                "branch": "main",
                "overrides": {},
                "updated_at": "2026-12-09T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("EDGE_TIER_STATE_PATH", str(state_path))
    monkeypatch.setenv("EDGE_ANTIGRAVITY_DIR", str(agy_dir))
    monkeypatch.setenv("EDGE_ACTIVE_STATIONS_FILE", str(agy_dir / "edge_active_stations.json"))
    monkeypatch.setenv("EDGE_ACTIVE_SESSIONS_DIR", str(agy_dir / "edge_active_sessions"))


# =============================================================================
# 1. Canonical Labels (`tools/tracker/models.py`)
# =============================================================================


class TestCanonicalLabels:
    def test_canonical_labels_include_spec_and_ticket_with_locked_hex_coexisting_with_legacy(
        self, tmp_path: Path
    ) -> None:
        legacy_labels = {
            "type:frontier",
            "spec:draft",
            "spec:approved",
            "status:ready",
            "status:in-progress",
            "status:done",
            "track:feature",
            "track:core",
            "track:ui",
            "track:bug",
        }
        assert "spec" in CANONICAL_LABELS, "CANONICAL_LABELS must include 'spec'"
        assert "ticket" in CANONICAL_LABELS, "CANONICAL_LABELS must include 'ticket'"
        assert CANONICAL_LABELS["spec"][0].lower() == "5319e7"
        assert CANONICAL_LABELS["ticket"][0].lower() == "1d76db"
        assert CANONICAL_LABELS["spec"][1].strip()
        assert CANONICAL_LABELS["ticket"][1].strip()
        assert legacy_labels.issubset(set(CANONICAL_LABELS.keys()))
        assert set(CANONICAL_LABELS.keys()) == (legacy_labels | {"spec", "ticket"})

        local = LocalTrackerBackend(tmp_path / "repo")
        ensured = set(local.ensure_labels())
        assert {"spec", "ticket"}.issubset(ensured)
        assert legacy_labels.issubset(ensured)


# =============================================================================
# 2. Single-Artifact Native-Swarm Critic & Zero `.edge/specs/` Pollution
# =============================================================================


class TestSingleArtifactNativeSwarmCritic:
    def test_run_spec_critique_defaults_to_native_swarm_neon_zero_agy_cli_and_gitignored_cache(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _isolate_pro_tier_env(monkeypatch, tmp_path, tier="pro")

        repo = tmp_path / "repo"
        repo.mkdir()
        brain_dir = tmp_path / "brain"
        brain_dir.mkdir()
        brain_spec = brain_dir / "anti-slop-spec.md"
        brain_spec.write_text("# Anti-Slop Spec\n\n### 1-Minute Briefing\n- Clean.\n", encoding="utf-8")

        def _forbid_agy(*_a, **_kw):
            raise AssertionError("External agy CLI subprocess must NOT be spawned by default")

        monkeypatch.setattr(spec_critic, "run_command", _forbid_agy)

        result = spec_critic.run_spec_critique(repo, brain_spec)

        assert result.success is True
        assert result.dispatch_mode == "native_swarm"
        assert result.model_used == "gemini-4-neon-high"
        assert isinstance(result.dispatch_directive, dict)
        assert result.dispatch_directive.get("action") == "add"
        assert result.dispatch_directive.get("name") == "spec_critic"
        assert result.dispatch_directive.get("model") == "gemini-4-neon-high"

        expected_prompt = repo / ".edge" / "cache" / "critiques" / "anti-slop-spec-critic-prompt.md"
        assert expected_prompt.is_file(), (
            f"Expected prompt under gitignored .edge/cache/critiques/, got report_path={result.report_path}"
        )
        assert Path(result.report_path).resolve() == expected_prompt.resolve()

        # Zero .edge/specs/ pollution and zero sibling clutter beside Brain Artifact
        assert not (repo / ".edge" / "specs").exists()
        assert list(brain_dir.iterdir()) == [brain_spec]

        # .edge/cache/ is gitignored via ensure_cache_gitignored
        gitignore_text = (repo / ".gitignore").read_text(encoding="utf-8")
        assert ".edge/cache/" in gitignore_text or ".edge/" in gitignore_text

    def test_build_spec_critic_dispatch_instructs_p2p_single_artifact_details_audit(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _isolate_pro_tier_env(monkeypatch, tmp_path, tier="pro")

        repo = tmp_path / "repo"
        repo.mkdir()
        brain_dir = tmp_path / "brain"
        brain_dir.mkdir()
        brain_spec = brain_dir / "my-feature-spec.md"
        brain_spec.write_text("# Feature Spec\n", encoding="utf-8")

        mode, directive, prompt_file = station_dispatch.build_spec_critic_dispatch(
            repo_path=repo,
            spec_path=brain_spec,
            prompt="Full critic prompt content",
            tier="pro",
            issue_number=None,
        )
        assert mode == "native_swarm"
        assert directive["model"] == "gemini-4-neon-high"
        assert prompt_file == repo / ".edge" / "cache" / "critiques" / "my-feature-spec-critic-prompt.md"
        assert prompt_file.is_file()
        assert not (repo / ".edge" / "specs").exists()
        assert list(brain_dir.iterdir()) == [brain_spec]
        assert ".edge/cache/" in (repo / ".gitignore").read_text(encoding="utf-8")

        brief = str(directive.get("brief") or "")
        brief_low = brief.lower()
        assert "<details>" in brief_low, f"Dispatch brief must instruct <details> Critic Audit embedding: {brief!r}"
        assert "audit" in brief_low and ("artifact" in brief_low or "p2p" in brief_low), (
            f"Dispatch brief must instruct P2P single-artifact audit embedding: {brief!r}"
        )
        assert ".edge/specs/" not in brief, f"Dispatch brief must NOT target .edge/specs/: {brief!r}"

        # Claude remains available strictly as optional Ultra/explicit override
        _, dir_ultra, _ = station_dispatch.build_spec_critic_dispatch(
            repo_path=repo,
            spec_path=brain_spec,
            prompt="Ultra critic prompt",
            tier="ultra",
            issue_number=None,
        )
        assert dir_ultra["model"] == "claude-opus-5-5-high"

    def test_cli_fallback_writes_critique_to_gitignored_cache_critiques_never_specs_or_brain(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _isolate_pro_tier_env(monkeypatch, tmp_path, tier="pro")

        repo = tmp_path / "repo"
        repo.mkdir()
        brain_dir = tmp_path / "brain"
        brain_dir.mkdir()
        brain_spec = brain_dir / "fallback-spec.md"
        brain_spec.write_text("# Fallback Spec\n", encoding="utf-8")

        monkeypatch.setattr(
            spec_critic,
            "run_command",
            lambda *_a, **_kw: (0, "## 1. Paraphrase Check\nSolid.", ""),
        )
        result = spec_critic.run_spec_critique(repo, brain_spec, native=False)

        assert result.success is True
        expected_report = repo / ".edge" / "cache" / "critiques" / "fallback-spec-critique.md"
        assert expected_report.is_file(), (
            f"CLI fallback critique must write under .edge/cache/critiques/, got {result.report_path}"
        )
        assert Path(result.report_path).resolve() == expected_report.resolve()
        assert not (repo / ".edge" / "specs").exists()
        assert list(brain_dir.iterdir()) == [brain_spec]
        assert ".edge/cache/" in (repo / ".gitignore").read_text(encoding="utf-8")


# =============================================================================
# 3. Hybrid `specs/INDEX.md` (`tools/brigade/nav/stale.py`)
# =============================================================================


class TestHybridSpecsIndexStale:
    def test_is_target_stale_treats_github_issue_refs_as_non_stale_and_flags_missing(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "repo"
        specs_dir = repo / "specs"
        specs_dir.mkdir(parents=True)
        (repo / "src").mkdir()
        (repo / "src" / "exists.py").write_text("OK = True\n", encoding="utf-8")

        assert _is_target_stale("github:#15", specs_dir, repo) is False
        assert _is_target_stale("github:#1234", specs_dir, repo) is False
        assert _is_target_stale("github:#abc", specs_dir, repo) is True
        assert _is_target_stale("github:", specs_dir, repo) is True
        assert _is_target_stale("../src/exists.py", specs_dir, repo) is False
        assert _is_target_stale("../src/missing.py", specs_dir, repo) is True

    def test_annotate_stale_links_and_navigation_support_hybrid_source_column(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "repo"
        specs_dir = repo / "specs"
        specs_dir.mkdir(parents=True)
        (repo / "src").mkdir()
        (repo / "src" / "exists.py").write_text("OK = True\n", encoding="utf-8")

        row_gh_link = "| anti-slop | github:#15 | [Spec #15](github:#15) | Active |"
        row_gh_bare = "| anti-slop | github:#15 | github:#15 | Active |"
        row_gh_code = "| anti-slop | github:#15 | `github:#15` | Active |"
        row_disk_ok = "| core | disk | [exists.py](../src/exists.py) | Active |"
        row_disk_stale = "| core | disk | [gone.py](../src/gone.py) | Broken |"
        row_mixed_stale = "| anti-slop | github:#15 | [Spec #15](github:#15) [Gone](../src/gone.py) | Mixed |"

        assert "[STALE]" not in _annotate_stale_links(row_gh_link, specs_dir, repo)
        assert "[STALE]" not in _annotate_stale_links(row_gh_bare, specs_dir, repo)
        assert "[STALE]" not in _annotate_stale_links(row_gh_code, specs_dir, repo)
        assert "[STALE]" not in _annotate_stale_links(row_disk_ok, specs_dir, repo)
        assert _annotate_stale_links(row_disk_stale, specs_dir, repo).endswith("[STALE]")
        assert _annotate_stale_links(row_mixed_stale, specs_dir, repo).endswith("[STALE]")

        # End-to-end hybrid specs/INDEX.md with Source column via build_navigation_context
        (specs_dir / "INDEX.md").write_text(
            "\n".join(
                [
                    "| Domain | Source | Reference | Notes |",
                    "| :--- | :--- | :--- | :--- |",
                    row_gh_link,
                    row_gh_bare,
                    row_disk_ok,
                    row_disk_stale,
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        out = build_navigation_context(repo, target_paths=["src/exists.py"], domain="anti-slop")
        lines = out.splitlines()
        gh_lines = [ln for ln in lines if "github:#15" in ln]
        assert gh_lines, f"Expected github:#15 rows in navigation output:\n{out}"
        for ln in gh_lines:
            assert "[STALE]" not in ln, f"github:#15 row falsely flagged [STALE]: {ln}"

        out_core = build_navigation_context(repo, target_paths=["src/exists.py"], domain="core")
        gone_line = next((ln for ln in out_core.splitlines() if "gone.py" in ln), "")
        assert "[STALE]" in gone_line, f"Missing disk path must remain [STALE]:\n{out_core}"


# =============================================================================
# 4. Omit-Empty Learnings (`tools/brigade/flight_recorder.py`)
# =============================================================================


class TestOmitEmptyLearnings:
    def test_flight_recorder_save_omits_learnings_md_when_all_five_lists_empty(
        self, tmp_path: Path
    ) -> None:
        rec = FlightRecorder(tmp_path, "TICK-CLEAN-01")
        rec.set_metadata(track="feature", domain="brigade", target_file="tools/brigade/flight_recorder.py")
        rec.mark_status("COMPLETED")
        rec.save()

        assert rec.json_file.is_file(), "FlightRecorder.save() must still write <ticket_id>.json atomically"
        saved = json.loads(rec.json_file.read_text(encoding="utf-8"))
        assert saved["ticket_id"] == "TICK-CLEAN-01"
        assert saved["status"] == "COMPLETED"
        assert not rec.md_file.exists(), (
            "FlightRecorder.save() must NOT create <ticket_id>-learnings.md when all 5 finding lists are empty"
        )
        assert list(rec.storage_dir.glob("*.tmp*")) == []

    @pytest.mark.parametrize(
        "finding_kind",
        ["dead_ends", "escalations", "attempts", "guard_failures", "review_findings"],
    )
    def test_flight_recorder_writes_learnings_md_when_any_of_five_lists_non_empty(
        self, tmp_path: Path, finding_kind: str
    ) -> None:
        rec = FlightRecorder(tmp_path, f"TICK-{finding_kind.upper()}")
        rec.set_metadata(track="core", domain="brigade")
        assert not rec.md_file.exists(), "Empty metadata-only save must not emit learnings.md"

        if finding_kind == "dead_ends":
            rec.record_dead_end(title="Bad path", reason="Failed", prohibited_rule="Avoid bad path")
        elif finding_kind == "escalations":
            rec.record_escalation(reason="Need captain ruling", station="CODER")
        elif finding_kind == "attempts":
            rec.record_attempt(attempt_num=1, exit_code=1, summary="Initial attempt failed")
        elif finding_kind == "guard_failures":
            rec.record_guard_failure(state="VERIFY", message="Pytest failed", details={"code": 1})
        elif finding_kind == "review_findings":
            rec.seal_review_findings([{"axis": "standards", "file_path": "a.py", "line_number": 1, "description": "fix"}])

        assert rec.md_file.is_file(), (
            f"FlightRecorder.save() MUST create learnings.md when '{finding_kind}' is non-empty"
        )
        assert rec.md_file.read_text(encoding="utf-8").strip()


# =============================================================================
# 5. Omit-Empty Drift Report (`tools/drift/diff_checks.py`)
# =============================================================================


class TestOmitEmptyDriftReport:
    def test_render_drift_report_omits_detailed_audit_findings_when_all_clean(self) -> None:
        clean_results: List[DriftCheckResult] = [
            DriftCheckResult(domain="delivery", status="CLEAN", summary="CLEAN (no code changes)"),
            DriftCheckResult(domain="brigade", status="CLEAN", summary="CLEAN (audit verified no drift)", llm_invoked=True),
        ]
        report = _render_drift_report("abc1234", clean_results)

        assert "## Domain Status Matrix" in report
        assert "| `delivery` | `CLEAN` |" in report
        assert "| `brigade` | `CLEAN` |" in report
        assert "## Detailed Audit Findings" not in report, (
            f"All-CLEAN drift report must omit ## Detailed Audit Findings completely:\n{report}"
        )
        assert "### Domain:" not in report

        empty_report = _render_drift_report("abc1234", [])
        assert "## Domain Status Matrix" in empty_report
        assert "## Detailed Audit Findings" not in empty_report

    def test_render_drift_report_emits_details_only_for_non_clean_domains(self) -> None:
        mixed_results: List[DriftCheckResult] = [
            DriftCheckResult(domain="delivery", status="CLEAN", summary="CLEAN (no code changes)"),
            DriftCheckResult(
                domain="brigade",
                status="DRIFT_DETECTED",
                changed_files=["tools/brigade/spec_critic.py"],
                llm_invoked=True,
                summary="DRIFT_DETECTED across 1 tracked files",
                findings_markdown="- [BROKEN_INVARIANT] Missing cache gitignore call",
            ),
            DriftCheckResult(domain="drift", status="ERROR", summary="Error executing agy: timeout"),
            DriftCheckResult(domain="legacy", status="UNTRACKED", summary="UNTRACKED (no tracked_paths)"),
        ]
        report = _render_drift_report("deadbeef", mixed_results)

        # All 4 domains remain in the summary matrix
        assert "## Domain Status Matrix" in report
        for dom in ("delivery", "brigade", "drift", "legacy"):
            assert f"| `{dom}` |" in report

        # Detailed Audit Findings present, CLEAN domain omitted, non-CLEAN domains included
        assert "## Detailed Audit Findings" in report
        assert "### Domain: `delivery`" not in report, (
            f"CLEAN domain must NOT get a ### Domain: block in Detailed Audit Findings:\n{report}"
        )
        assert "### Domain: `brigade`" in report
        assert "BROKEN_INVARIANT" in report
        assert "### Domain: `drift`" in report
        assert "### Domain: `legacy`" in report

    def test_check_drift_writes_omit_empty_report_when_all_domains_clean(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "repo"
        domains_dir = repo / "docs" / "domains"
        domains_dir.mkdir(parents=True)
        for dom in ("alpha", "beta"):
            (domains_dir / f"{dom}.md").write_text(
                f"---\ndomain: {dom}\ntracked_paths:\n  - src/{dom}/**\n---\n# {dom}\n",
                encoding="utf-8",
            )
        store = DriftStateStore.load_from_repo(repo)
        for dom in ("alpha", "beta"):
            store.update_record(domain=dom, sha="sha_same", doc_path=f"docs/domains/{dom}.md", tracked_paths=[f"src/{dom}/**"])

        def _fake_runner(cmd, cwd=None, timeout=None):
            if cmd == ["git", "rev-parse", "HEAD"]:
                return (0, "sha_same", "")
            raise AssertionError(f"Unexpected command: {cmd}")

        results = check_drift(repo, runner=_fake_runner)
        assert [r.status for r in results] == ["CLEAN", "CLEAN"]

        report_file = repo / ".edge" / "drift" / "latest-drift-report.md"
        assert report_file.is_file()
        report_text = report_file.read_text(encoding="utf-8")
        assert "## Domain Status Matrix" in report_text
        assert "| `alpha` | `CLEAN` |" in report_text
        assert "| `beta` | `CLEAN` |" in report_text
        assert "## Detailed Audit Findings" not in report_text
        assert "### Domain:" not in report_text
