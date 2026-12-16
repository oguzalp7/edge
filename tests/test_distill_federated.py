#!/usr/bin/env python3
"""
RED Unit & Contract Tests for Epic #20 Slice 2 (`#44`, `TICK-FEAT-EPIC20-SLIC-ARVEST`):
- `tools/distill/bus_adapter.py`: unpack `nodes/<id>/deltas/*.jsonl.gz` & `nodes/<id>/telemetry/**/*.jsonl(.gz)`
  into `<node_id>/<sid>` namespaced sessions without collisions, bypassing 100-dir cap and local `target_path` filter.
- 2D signal weighting (`source_projects` x `affected_nodes` with both canonical and `node-<sha8>` IDs):
  same canonical `project_slug` on >=2 nodes raises `priority == "high"` on `REPO_LOCAL`/`PACK_LOCAL` WITHOUT
  graduating to `edge` core (`ready_for_promotion` stays False); >=2 distinct canonical `project_slug`s graduate
  cleanly as `PLUGIN_CANDIDATE`.
- Backward-compatible `from_dict` defaults on legacy candidate/inbox JSON lacking `affected_nodes`/`priority`.
- Colloquial/multilingual/Turkish prompt UTF-8 resilience preserving friction/escalation signals.
- `[INV-DISTILL-ZERO-TOKEN-EXIT]` when bus has 0 unprocessed sessions; offline/missing `--bus` fail-fast without
  mutating watermark state; atomic watermark persistence post-success.
"""

import ast
import gzip
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Sequence

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import tools.distill.bus_adapter as bus_adapter
import tools.distill.candidate_pool as candidate_pool
import tools.distill.cli as distill_cli
import tools.distill.cli_parser as cli_parser
import tools.distill.factory_inbox as factory_inbox
import tools.distill.models_candidates as models_candidates
import tools.gate_cc as gate_cc
import tools.node.bus as node_bus


# ---------------------------------------------------------------------------
# Hermetic Isolation & Fixture Helpers
# ---------------------------------------------------------------------------


def _isolate_distill_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Dict[str, Path]:
    """Isolate all distill state files, brain roots, and holding bus inside tmp_path."""
    for key in (
        "EDGE_HOME",
        "PLUGIN_DATA",
        "PLUGIN_ROOT",
        "EDGE_PLUGIN_ROOT",
        "EDGE_ANTIGRAVITY_DIR",
        "GEMINI_BRAIN_ROOT",
        "EDGE_DISTILL_STATE_FILE",
        "EDGE_DISTILL_FACTORY_INBOX_FILE",
        "EDGE_DISTILL_CANDIDATES_FILE",
    ):
        monkeypatch.delenv(key, raising=False)

    edge_home = tmp_path / "edge_home"
    ag_dir = tmp_path / "antigravity"
    brain_dir = ag_dir / "brain"
    bus_root = tmp_path / "Edge-Holding-Bus"
    state_file = ag_dir / "edge_distill_state.json"
    inbox_file = ag_dir / "edge_factory_inbox.json"
    candidates_file = ag_dir / "edge_distill_candidates.json"

    for directory in (edge_home, brain_dir, bus_root / "nodes", bus_root / "registry", bus_root / "shared-distilled"):
        directory.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("EDGE_HOME", str(edge_home))
    monkeypatch.setenv("PLUGIN_ROOT", str(REPO_ROOT))
    monkeypatch.setenv("EDGE_ANTIGRAVITY_DIR", str(ag_dir))
    monkeypatch.setenv("GEMINI_BRAIN_ROOT", str(brain_dir))
    monkeypatch.setenv("EDGE_DISTILL_STATE_FILE", str(state_file))
    monkeypatch.setenv("EDGE_DISTILL_FACTORY_INBOX_FILE", str(inbox_file))
    monkeypatch.setenv("EDGE_DISTILL_CANDIDATES_FILE", str(candidates_file))

    return {
        "edge_home": edge_home,
        "brain_dir": brain_dir,
        "bus_root": bus_root,
        "state_file": state_file,
        "inbox_file": inbox_file,
        "candidates_file": candidates_file,
    }


def _write_gz_jsonl(path: Path, records: Sequence[Dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return path


def _write_plain_jsonl(path: Path, records: Sequence[Dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return path


def _make_friction_steps(
    session_id: str,
    *,
    node_id: str,
    project_slug: str = "remote-service",
    remote_path: str = "/remote/machine/remote-service",
    error_detail: str = "AssertionError: ledger mismatch",
) -> List[Dict[str, Any]]:
    return [
        {
            "node_id": node_id,
            "session_id": session_id,
            "project_slug": project_slug,
            "step_index": 0,
            "type": "USER_INPUT",
            "source": "USER_EXPLICIT",
            "content": f"Working on {remote_path}",
            "created_at": "2026-12-16T08:00:00Z",
        },
        {
            "node_id": node_id,
            "session_id": session_id,
            "project_slug": project_slug,
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "source": "MODEL",
            "content": "Running test suite",
            "tool_calls": [{"name": "run_command", "args": {"CommandLine": "pytest -q"}}],
            "created_at": "2026-12-16T08:00:05Z",
        },
        {
            "node_id": node_id,
            "session_id": session_id,
            "project_slug": project_slug,
            "step_index": 2,
            "type": "TOOL_RESULT",
            "source": "GENERIC",
            "content": f"Command exited with code 1\n{error_detail}",
            "created_at": "2026-12-16T08:00:06Z",
        },
    ]


# ---------------------------------------------------------------------------
# 1. Discovery & Namespaced Materialization (`<node_id>/<sid>`, Zero Collisions)
# ---------------------------------------------------------------------------


def test_discover_bus_session_files_reads_deltas_and_telemetry(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _isolate_distill_env(monkeypatch, tmp_path)
    bus_root = env["bus_root"]

    f_delta = _write_gz_jsonl(
        bus_root / "nodes" / "laptop__alice__win" / "deltas" / "delta-0001.jsonl.gz",
        [{"session_id": "s1", "step_index": 0, "content": "delta"}],
    )
    f_tel_plain = _write_plain_jsonl(
        bus_root / "nodes" / "desktop__bob__mac" / "telemetry" / "2026" / "session-a.jsonl",
        [{"session_id": "s2", "step_index": 0, "content": "telemetry-plain"}],
    )
    f_tel_gz = _write_gz_jsonl(
        bus_root / "nodes" / "node-a1b2c3d4" / "telemetry" / "nested" / "session-b.jsonl.gz",
        [{"session_id": "s3", "step_index": 0, "content": "telemetry-gz"}],
    )

    discovered = bus_adapter.discover_bus_session_files(bus_root)
    assert set(discovered.keys()) == {"laptop__alice__win", "desktop__bob__mac", "node-a1b2c3d4"}
    assert f_delta.resolve() in [p.resolve() for p in discovered["laptop__alice__win"]]
    assert f_tel_plain.resolve() in [p.resolve() for p in discovered["desktop__bob__mac"]]
    assert f_tel_gz.resolve() in [p.resolve() for p in discovered["node-a1b2c3d4"]]


def test_materialize_bus_roots_namespaces_node_and_sid_without_collisions(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _isolate_distill_env(monkeypatch, tmp_path)
    bus_root = env["bus_root"]

    # Three distinct nodes emit the EXACT SAME session_id ("sess-collision-001")
    _write_gz_jsonl(
        bus_root / "nodes" / "laptop__alice__win" / "deltas" / "delta-001.jsonl.gz",
        _make_friction_steps("sess-collision-001", node_id="laptop__alice__win", error_detail="AssertionError: alpha-only"),
    )
    _write_plain_jsonl(
        bus_root / "nodes" / "desktop__bob__mac" / "telemetry" / "raw" / "sess-collision-001.jsonl",
        _make_friction_steps("sess-collision-001", node_id="desktop__bob__mac", error_detail="AssertionError: beta-only"),
    )
    _write_gz_jsonl(
        bus_root / "nodes" / "node-deadbeef" / "deltas" / "delta-002.jsonl.gz",
        _make_friction_steps("sess-collision-001", node_id="node-deadbeef", error_detail="AssertionError: gamma-only"),
    )

    materialized = bus_adapter.materialize_bus_roots(bus_root, staging_dir=tmp_path / "staging")
    expected_keys = {
        "laptop__alice__win/sess-collision-001",
        "desktop__bob__mac/sess-collision-001",
        "node-deadbeef/sess-collision-001",
    }
    assert set(materialized.session_transcripts.keys()) == expected_keys
    assert materialized.records_unpacked == 9

    # Each namespaced transcript must preserve its own distinct content with zero overwrite
    assert "alpha-only" in materialized.session_transcripts["laptop__alice__win/sess-collision-001"].read_text(encoding="utf-8")
    assert "beta-only" in materialized.session_transcripts["desktop__bob__mac/sess-collision-001"].read_text(encoding="utf-8")
    assert "gamma-only" in materialized.session_transcripts["node-deadbeef/sess-collision-001"].read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 2. Bypass 100-Dir Local Cap & Local `target_path` Filter in `--bus` Mode
# ---------------------------------------------------------------------------


def test_harvest_bus_bypasses_100_dir_cap_and_local_target_path_filter(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _isolate_distill_env(monkeypatch, tmp_path)
    bus_root = env["bus_root"]

    # Emit 110 distinct sessions across 2 nodes (> 100 local discover_candidates cap),
    # all referencing foreign remote repo paths unrelated to local cwd / tmp_path.
    node_a_records: List[Dict[str, Any]] = []
    node_b_records: List[Dict[str, Any]] = []
    for idx in range(55):
        node_a_records.extend(
            _make_friction_steps(
                f"sid-a-{idx:03d}",
                node_id="laptop__alice__win",
                project_slug="foreign-repo-alpha",
                remote_path=f"/remote/workstation-a/foreign-repo-alpha-{idx}",
            )
        )
        node_b_records.extend(
            _make_friction_steps(
                f"sid-b-{idx:03d}",
                node_id="desktop__bob__mac",
                project_slug="foreign-repo-beta",
                remote_path=f"/remote/workstation-b/foreign-repo-beta-{idx}",
            )
        )

    _write_gz_jsonl(bus_root / "nodes" / "laptop__alice__win" / "deltas" / "delta-a.jsonl.gz", node_a_records)
    _write_gz_jsonl(bus_root / "nodes" / "desktop__bob__mac" / "deltas" / "delta-b.jsonl.gz", node_b_records)

    digest = bus_adapter.harvest_bus(bus_root, max_sessions=200)
    assert len(digest.sessions_analyzed) == 110
    assert all("/" in sid for sid in digest.sessions_analyzed)
    assert "laptop__alice__win/sid-a-000" in digest.sessions_analyzed
    assert "desktop__bob__mac/sid-b-054" in digest.sessions_analyzed


# ---------------------------------------------------------------------------
# 3. 2D Signal Weighting (`project_slug` x `affected_nodes`, No Core Leak)
# ---------------------------------------------------------------------------


def test_score_2d_signal_weight_same_repo_multi_node_vs_multi_repo_graduation() -> None:
    # Single project, single node -> normal priority, not ready for promotion
    single = bus_adapter.score_2d_signal_weight(["payments-api"], ["laptop__alice__win"], scope_class="REPO_LOCAL")
    assert single.priority == bus_adapter.PRIORITY_NORMAL
    assert single.ready_for_promotion is False

    # Same project, same node repeated -> must NOT escalate to high
    dup_node = bus_adapter.score_2d_signal_weight(
        ["payments-api", "payments-api"],
        ["laptop__alice__win", "laptop__alice__win"],
        scope_class="REPO_LOCAL",
    )
    assert dup_node.priority == bus_adapter.PRIORITY_NORMAL
    assert dup_node.ready_for_promotion is False

    # Same canonical project_slug across >=2 distinct nodes (canonical + anonymized node-<sha8>)
    # -> raises priority == "high" on REPO_LOCAL / PACK_LOCAL WITHOUT graduating to core
    repo_multi_node = bus_adapter.score_2d_signal_weight(
        ["payments-api"],
        ["laptop__alice__win", "node-1a2b3c4d"],
        scope_class="REPO_LOCAL",
    )
    assert repo_multi_node.scope_class == "REPO_LOCAL"
    assert repo_multi_node.priority == bus_adapter.PRIORITY_HIGH
    assert repo_multi_node.ready_for_promotion is False

    pack_multi_node = bus_adapter.score_2d_signal_weight(
        ["payments-api"],
        ["laptop__alice__win", "node-1a2b3c4d"],
        scope_class="PACK_LOCAL",
    )
    assert pack_multi_node.scope_class == "PACK_LOCAL"
    assert pack_multi_node.priority == bus_adapter.PRIORITY_HIGH
    assert pack_multi_node.ready_for_promotion is False

    # Even if initial scope was PLUGIN_CANDIDATE, 1 project across 2 nodes must NOT graduate to core
    no_core_leak = bus_adapter.score_2d_signal_weight(
        ["payments-api"],
        ["laptop__alice__win", "desktop__bob__mac"],
        scope_class="PLUGIN_CANDIDATE",
    )
    assert no_core_leak.priority == bus_adapter.PRIORITY_HIGH
    assert no_core_leak.ready_for_promotion is False
    assert no_core_leak.scope_class in ("REPO_LOCAL", "PACK_LOCAL")

    # >=2 distinct canonical project_slugs -> graduates cleanly as PLUGIN_CANDIDATE
    graduated = bus_adapter.score_2d_signal_weight(
        ["payments-api", "billing-web"],
        ["laptop__alice__win"],
        scope_class="PLUGIN_CANDIDATE",
    )
    assert graduated.scope_class == "PLUGIN_CANDIDATE"
    assert graduated.ready_for_promotion is True


def test_candidate_pool_2d_weighting_prevents_core_leak_and_graduates_multi_repo(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _isolate_distill_env(monkeypatch, tmp_path)
    pool = candidate_pool.CandidatePool(candidates_file_override=env["candidates_file"])

    # Same project_slug ("payments-api") across 2 distinct nodes (canonical + redacted node-<sha8>)
    # -> priority == "high" on REPO_LOCAL, ready_for_promotion stays False, promote_candidate refuses
    rule_repo = "Always validate drizzle migrations in src/db/ before commit"
    c1 = pool.record_candidate(rule_repo, "coder", "payments-api", node_id="laptop__alice__win")
    assert c1.priority == "normal"
    assert c1.ready_for_promotion is False

    c2 = pool.record_candidate(rule_repo, "coder", "payments-api", node_id="node-a1b2c3d4")
    assert c2.scope_class == "REPO_LOCAL"
    assert c2.priority == "high"
    assert set(c2.affected_nodes) == {"laptop__alice__win", "node-a1b2c3d4"}
    assert c2.status != "READY_FOR_PROMOTION"
    assert c2.ready_for_promotion is False
    assert pool.promote_candidate(c2.candidate_id) is False

    # Same project_slug across 2 distinct nodes with PACK_LOCAL scope -> stays PACK_LOCAL, high priority, no core leak
    rule_pack = "Always enforce domain invoice rounding invariants"
    pool.record_candidate(rule_pack, "coder", "payments-api", node_id="laptop__alice__win", scope_class="PACK_LOCAL")
    p2 = pool.record_candidate(rule_pack, "coder", "payments-api", node_id="desktop__bob__mac", scope_class="PACK_LOCAL")
    assert p2.scope_class == "PACK_LOCAL"
    assert p2.priority == "high"
    assert p2.ready_for_promotion is False

    # >=2 distinct canonical project_slugs -> graduates cleanly as PLUGIN_CANDIDATE
    rule_core = "Always verify failing test anchor before writing implementation code"
    g1 = pool.record_candidate(rule_core, "coder", "payments-api", node_id="laptop__alice__win")
    assert g1.ready_for_promotion is False
    g2 = pool.record_candidate(rule_core, "coder", "billing-web", node_id="node-a1b2c3d4")
    assert g2.scope_class == "PLUGIN_CANDIDATE"
    assert g2.status == "READY_FOR_PROMOTION"
    assert g2.ready_for_promotion is True
    assert g2.priority == "high"


# ---------------------------------------------------------------------------
# 4. Backward-Compatible `from_dict` Defaults on Legacy Candidate & Inbox JSON
# ---------------------------------------------------------------------------


def test_legacy_candidate_and_inbox_from_dict_defaults(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _isolate_distill_env(monkeypatch, tmp_path)

    # Legacy CandidateRule JSON lacking `affected_nodes` and `priority`
    legacy_candidate_dict: Dict[str, Any] = {
        "candidate_id": "CAND-12345678",
        "fingerprint": "1234567890abcdef",
        "rule_text": "Always check exit status before advancing state",
        "target_role": "coder",
        "scope_class": "PLUGIN_CANDIDATE",
        "stack_tokens_matched": [],
        "first_seen_at": "2026-01-01T00:00:00Z",
        "last_seen_at": "2026-01-01T00:00:00Z",
        "source_projects": ["repo-one"],
        "occurrence_count": 1,
        "status": "INCUBATING",
        "evidence": [],
    }
    cand = models_candidates.CandidateRule.from_dict(legacy_candidate_dict)
    assert cand.affected_nodes == []
    assert cand.priority == "normal"
    assert cand.ready_for_promotion is False

    # Legacy FactoryInbox JSON lacking `affected_nodes` and `priority`
    env["inbox_file"].write_text(
        json.dumps(
            {
                "signals": [
                    {
                        "signal_id": "SIG-INBOX-LEGACY01",
                        "fingerprint": "legacyfp0001",
                        "kind": "HARNESS_FRICTION",
                        "source_project": "payments-api",
                        "role_or_tool": "brigade",
                        "summary": "brigade advance failed with exit code 1",
                        "created_at": "2026-01-01T00:00:00Z",
                        "resolved": False,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    inbox = factory_inbox.FactoryInbox(inbox_file_override=env["inbox_file"])
    loaded = inbox.load_signals()
    assert len(loaded) == 1
    assert loaded[0]["affected_nodes"] == []
    assert loaded[0]["priority"] == "normal"

    # Appending same harness signal across 2 distinct nodes merges `affected_nodes` and raises `priority == "high"`
    inbox.append_signals(
        [
            {
                "kind": "HARNESS_FRICTION",
                "source_project": "payments-api",
                "role_or_tool": "brigade",
                "summary": "brigade worktree lock timeout exit code 1",
                "node_id": "laptop__alice__win",
            }
        ]
    )
    inbox.append_signals(
        [
            {
                "kind": "HARNESS_FRICTION",
                "source_project": "payments-api",
                "role_or_tool": "brigade",
                "summary": "brigade worktree lock timeout exit code 1",
                "node_id": "node-deadbeef",
            }
        ]
    )
    matching = [s for s in inbox.load_signals() if "worktree lock timeout" in s["summary"]]
    assert len(matching) == 1
    assert set(matching[0]["affected_nodes"]) == {"laptop__alice__win", "node-deadbeef"}
    assert matching[0]["priority"] == "high"


# ---------------------------------------------------------------------------
# 5. Colloquial / Multilingual / Turkish Prompt Resilience
# ---------------------------------------------------------------------------


def test_colloquial_multilingual_turkish_prompts_preserve_friction_signals(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _isolate_distill_env(monkeypatch, tmp_path)
    bus_root = env["bus_root"]

    turkish_steps: List[Dict[str, Any]] = [
        {
            "node_id": "laptop__deniz__win",
            "session_id": "sess-tr-001",
            "project_slug": "odeme-servisi",
            "step_index": 0,
            "type": "USER_INPUT",
            "source": "USER_EXPLICIT",
            "content": "Hayır ya! coder testi bozma lütfen 🤦‍♂️ çalıştır şunu düzgünce (şğüıİöç)",
            "created_at": "2026-12-16T09:00:00Z",
        },
        {
            "node_id": "laptop__deniz__win",
            "session_id": "sess-tr-001",
            "project_slug": "odeme-servisi",
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "source": "MODEL",
            "content": "Testleri tekrar çalıştırıyorum",
            "tool_calls": [{"name": "run_command", "args": {"CommandLine": "pytest -q tests/test_odeme.py"}}],
            "created_at": "2026-12-16T09:00:05Z",
        },
        {
            "node_id": "laptop__deniz__win",
            "session_id": "sess-tr-001",
            "project_slug": "odeme-servisi",
            "step_index": 2,
            "type": "TOOL_RESULT",
            "source": "GENERIC",
            "content": "Command exited with code 1\nAssertionError: şifre doğrulama başarısız — öğe bulunamadı",
            "created_at": "2026-12-16T09:00:06Z",
        },
        {
            "node_id": "laptop__deniz__win",
            "session_id": "sess-tr-001",
            "project_slug": "odeme-servisi",
            "step_index": 3,
            "type": "USER_INPUT",
            "source": "USER_EXPLICIT",
            "content": "Yanlış yapıyorsun coder, kırmızı testi silme sakın, assertionları bozma!",
            "created_at": "2026-12-16T09:00:10Z",
        },
    ]
    _write_gz_jsonl(
        bus_root / "nodes" / "laptop__deniz__win" / "deltas" / "delta-tr.jsonl.gz",
        turkish_steps,
    )

    digest = bus_adapter.harvest_bus(bus_root)
    assert "laptop__deniz__win/sess-tr-001" in digest.sessions_analyzed
    assert len(digest.tool_frictions) >= 1
    assert len(digest.repeated_escalations) >= 1
    joined_esc = json.dumps([e.to_dict() for e in digest.repeated_escalations], ensure_ascii=False)
    assert "testi bozma" in joined_esc.lower() or "yanlış" in joined_esc.lower()


# ---------------------------------------------------------------------------
# 6. CLI `--bus`, Zero-Token Exit, Offline Fail-Fast & Atomic Watermark
# ---------------------------------------------------------------------------


def test_cli_harvest_bus_zero_token_exit_atomic_watermark_and_offline_fail_fast(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env = _isolate_distill_env(monkeypatch, tmp_path)
    bus_root = env["bus_root"]

    # CLI parser accepts `--bus`
    parser = cli_parser.build_parser()
    parsed = parser.parse_args(["harvest", "--bus", str(bus_root), "--format", "json"])
    assert parsed.bus == str(bus_root)

    # Empty bus -> exit 0, 0 sessions analyzed, 0 tokens ([INV-DISTILL-ZERO-TOKEN-EXIT])
    rc_empty = distill_cli.main(["harvest", "--bus", str(bus_root), "--format", "json"])
    out_empty = capsys.readouterr().out
    assert rc_empty == 0
    payload_empty = json.loads(out_empty)
    assert payload_empty["sessions_analyzed"] == []
    assert payload_empty["total_tokens_estimate"] == 0

    # Populate 1 session on bus -> harvest succeeds & persists watermark atomically
    _write_gz_jsonl(
        bus_root / "nodes" / "laptop__alice__win" / "deltas" / "delta-001.jsonl.gz",
        _make_friction_steps("sess-bus-01", node_id="laptop__alice__win"),
    )
    rc_run1 = distill_cli.main(["harvest", "--bus", str(bus_root), "--format", "json"])
    out_run1 = capsys.readouterr().out
    assert rc_run1 == 0
    payload_run1 = json.loads(out_run1)
    assert "laptop__alice__win/sess-bus-01" in payload_run1["sessions_analyzed"]
    assert env["state_file"].is_file()
    watermark_snapshot = env["state_file"].read_bytes()
    watermark_data = json.loads(watermark_snapshot.decode("utf-8"))
    assert "laptop__alice__win/sess-bus-01" in watermark_data["processed_sessions"]

    # Re-run with 0 unprocessed sessions -> zero-token exit (0 sessions, 0 tokens)
    rc_run2 = distill_cli.main(["harvest", "--bus", str(bus_root), "--format", "json"])
    out_run2 = capsys.readouterr().out
    assert rc_run2 == 0
    payload_run2 = json.loads(out_run2)
    assert payload_run2["sessions_analyzed"] == []
    assert payload_run2["total_tokens_estimate"] == 0

    # Offline / missing `--bus` path -> fail-fast non-zero WITHOUT mutating watermark state
    offline_bus = tmp_path / "offline-unmounted-bus"
    with pytest.raises(node_bus.BusOfflineError):
        bus_adapter.harvest_bus(offline_bus)

    watermark_before_offline = env["state_file"].read_bytes()
    rc_offline = distill_cli.main(["harvest", "--bus", str(offline_bus), "--format", "json"])
    capsys.readouterr()
    assert rc_offline != 0
    assert env["state_file"].read_bytes() == watermark_before_offline


# ---------------------------------------------------------------------------
# 7. Standards Gate: CC <= 10 & Stdlib-Only Across Slice 2 Modules
# ---------------------------------------------------------------------------


def test_slice2_modules_comply_with_cc_limit_and_stdlib_only() -> None:
    slice2_files = [
        REPO_ROOT / "tools" / "distill" / "bus_adapter.py",
        REPO_ROOT / "tools" / "distill" / "cli_parser.py",
        REPO_ROOT / "tools" / "distill" / "cli_harvest.py",
        REPO_ROOT / "tools" / "distill" / "models_candidates.py",
        REPO_ROOT / "tools" / "distill" / "candidate_pool.py",
        REPO_ROOT / "tools" / "distill" / "factory_inbox.py",
    ]
    stdlib_names = sys.stdlib_module_names
    for path in slice2_files:
        src = path.read_text(encoding="utf-8")
        cc_res = gate_cc.compute_py_fallback_max_cc(src)
        assert cc_res is not None, f"Failed to parse {path}"
        max_cc, fn_name = cc_res
        assert max_cc <= 10, f"{path.name}:{fn_name} has CC={max_cc} > 10"

        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top in stdlib_names or top == "tools", f"Non-stdlib import {top} in {path}"
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".")[0]
                assert top in stdlib_names or top == "tools", f"Non-stdlib import {top} in {path}"
