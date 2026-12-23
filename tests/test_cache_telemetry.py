"""Hermetic RED/contract test suite for Slice 2 (#48, Parent Spec #46):
Cache-Hit % & Same-Model Cold-Drop Telemetry across tools/common/cache_telemetry.py,
brigade status / check-heat, and edge-distill (harvester, bus_adapter, FrictionDigest).
"""

import argparse
import gzip
import inspect
import json
from pathlib import Path
import subprocess
import sys
from typing import Any, Dict, List, Sequence

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.brigade.cli_ops.parser import build_parser
from tools.brigade.cli_ops.status_cmds import cmd_status
from tools.brigade.cli_ops.worktree_cmds import cmd_check_heat
from tools.common import cache_telemetry
from tools.common.cache_telemetry import (
    AggregateCacheTelemetry,
    SessionCacheTelemetry,
    aggregate_cache_telemetry,
    analyze_steps_cache_telemetry,
    analyze_transcript_cache_telemetry,
)
from tools.distill import bus_adapter
from tools.distill import harvester_runner
from tools.distill import models as distill_models
from tools.distill import models_economy
from tools.distill import models_toon
from tools.distill.harvester import TranscriptGraphHarvester
from tools.distill.models_digest import FrictionDigest
from tools.distill.models_economy import NavigationFrictionSignal
from tools.distill.models_signals import RepeatedEscalation, ToolFrictionSignal


@pytest.fixture(autouse=True)
def _isolate_cache_telemetry_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Dict[str, Path]:
    """Ensure 100% hermetic isolation: never read/write real ~/.edge, ~/.gemini, or repo .edge."""
    for key in (
        "EDGE_HOME",
        "EDGE_ANTIGRAVITY_DIR",
        "GEMINI_BRAIN_ROOT",
        "EDGE_ACTIVE_STATIONS_FILE",
        "EDGE_ACTIVE_SESSIONS_DIR",
        "EDGE_DISTILL_STATE_FILE",
        "EDGE_DISTILL_FACTORY_INBOX_FILE",
        "EDGE_DISTILL_CANDIDATES_FILE",
        "EDGE_AFK",
        "EDGE_AFK_MODE",
        "EDGE_HEAT_WORKER_YELLOW",
        "EDGE_HEAT_WORKER_RED",
        "EDGE_HEAT_ORCHESTRATOR_YELLOW",
        "EDGE_HEAT_ORCHESTRATOR_RED",
    ):
        monkeypatch.delenv(key, raising=False)

    edge_home = tmp_path / "edge_home"
    agy_dir = tmp_path / "antigravity"
    brain_dir = agy_dir / "brain"
    stations_file = agy_dir / "edge_active_stations.json"
    state_file = agy_dir / "edge_distill_state.json"
    inbox_file = agy_dir / "edge_factory_inbox.json"
    candidates_file = agy_dir / "edge_distill_candidates.json"

    edge_home.mkdir(parents=True, exist_ok=True)
    brain_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("EDGE_HOME", str(edge_home))
    monkeypatch.setenv("EDGE_ANTIGRAVITY_DIR", str(agy_dir))
    monkeypatch.setenv("GEMINI_BRAIN_ROOT", str(brain_dir))
    monkeypatch.setenv("EDGE_ACTIVE_STATIONS_FILE", str(stations_file))
    monkeypatch.setenv("EDGE_DISTILL_STATE_FILE", str(state_file))
    monkeypatch.setenv("EDGE_DISTILL_FACTORY_INBOX_FILE", str(inbox_file))
    monkeypatch.setenv("EDGE_DISTILL_CANDIDATES_FILE", str(candidates_file))

    return {
        "edge_home": edge_home,
        "agy_dir": agy_dir,
        "brain_dir": brain_dir,
        "stations_file": stations_file,
    }


def _write_jsonl(path: Path, records: Sequence[Dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return path


def _write_gz_jsonl(path: Path, records: Sequence[Dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return path


def _make_brigade_repo(tmp_path: Path, name: str, stations: Dict[str, Dict[str, Any]]) -> Path:
    repo = tmp_path / name
    edge_dir = repo / ".edge"
    edge_dir.mkdir(parents=True, exist_ok=True)
    (edge_dir / "brigade.json").write_text(
        json.dumps(
            {
                "version": "1.0.0",
                "repo_path": str(repo),
                "base_branch": "main",
                "current_state": "IDLE",
                "stations": stations,
                "review_findings": [],
                "history": [],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return repo


# ============================================================================
# AC-2.1: Core Cache Telemetry Analyzer, Cold-Drop Precision & Deduplication
# ============================================================================


def test_ac2_1_same_model_cold_drop_exact_and_cache_hit_rate() -> None:
    steps = [
        {
            "step_index": 1,
            "model": "gemini-4-hydrogen-high",
            "input_tokens": 8_383,
            "cache_read_tokens": 140_000,
            "created_at": "2026-12-23T01:00:00Z",
        },
        {
            "step_index": 2,
            "model": "GEMINI-4-HYDROGEN-HIGH",
            "input_tokens": 148_260,
            "cache_read_tokens": 0,
            "created_at": "2026-12-23T01:01:00Z",
        },
    ]

    result = analyze_steps_cache_telemetry(steps, session_id="sess-cold-1", role="coder")
    assert isinstance(result, SessionCacheTelemetry)
    assert result.session_id == "sess-cold-1"
    assert result.role == "coder"
    assert result.turns == 2
    assert result.latest_tokens == 148_260
    assert result.peak_tokens == 148_383
    assert result.total_input_tokens == 156_643
    assert result.total_cache_read_tokens == 140_000
    assert result.cache_hit_rate == round(140_000 / 296_643, 4)
    assert result.cold_drop_count == 1
    assert result.cold_drop_tokens == 148_260

    # Dataclass serialization round-trip
    restored = SessionCacheTelemetry.from_dict(result.to_dict())
    assert restored == result


def test_ac2_1_cold_drop_non_triggers_and_bool_rejection() -> None:
    # 1. Cross-model switch MUST NOT count as a cold drop
    cross_model = analyze_steps_cache_telemetry(
        [
            {"step_index": 1, "model": "gemini-4-neon-high", "input_tokens": 10_000, "cache_read_tokens": 140_000},
            {"step_index": 2, "model": "gemini-4-hydrogen-high", "input_tokens": 150_000, "cache_read_tokens": 0},
        ],
        session_id="s-cross",
    )
    assert cross_model.cold_drop_count == 0
    assert cross_model.cold_drop_tokens == 0

    # 2. /compact reset (inp < 0.5 * prev_ctx: 300k -> 25k) MUST NOT count as a cold drop
    compact_reset = analyze_steps_cache_telemetry(
        [
            {"step_index": 1, "model": "gemini-4-hydrogen-high", "input_tokens": 20_000, "cache_read_tokens": 280_000},
            {"step_index": 2, "model": "gemini-4-hydrogen-high", "input_tokens": 25_000, "cache_read_tokens": 0},
        ],
        session_id="s-compact",
    )
    assert compact_reset.cold_drop_count == 0
    assert compact_reset.cold_drop_tokens == 0

    # 3. Missing / empty model MUST NOT count as a cold drop
    missing_model = analyze_steps_cache_telemetry(
        [
            {"step_index": 1, "input_tokens": 10_000, "cache_read_tokens": 140_000},
            {"step_index": 2, "model": "", "input_tokens": 150_000, "cache_read_tokens": 0},
        ],
        session_id="s-nomodel",
    )
    assert missing_model.cold_drop_count == 0

    # 4. Low-volume turns (prev_ctx <= 10_000 or inp <= 10_000) MUST NOT count as cold drops
    low_vol_prev = analyze_steps_cache_telemetry(
        [
            {"step_index": 1, "model": "gemini-4-hydrogen-high", "input_tokens": 2_000, "cache_read_tokens": 8_000},
            {"step_index": 2, "model": "gemini-4-hydrogen-high", "input_tokens": 12_000, "cache_read_tokens": 0},
        ],
        session_id="s-low-prev",
    )
    assert low_vol_prev.cold_drop_count == 0

    low_vol_inp = analyze_steps_cache_telemetry(
        [
            {"step_index": 1, "model": "gemini-4-hydrogen-high", "input_tokens": 5_000, "cache_read_tokens": 10_000},
            {"step_index": 2, "model": "gemini-4-hydrogen-high", "input_tokens": 10_000, "cache_read_tokens": 0},
        ],
        session_id="s-low-inp",
    )
    assert low_vol_inp.cold_drop_count == 0

    # 5. Healthy warm cache hit (cache >= 0.1 * prev_ctx) MUST NOT count as cold drop
    warm_hit = analyze_steps_cache_telemetry(
        [
            {"step_index": 1, "model": "gemini-4-hydrogen-high", "input_tokens": 10_000, "cache_read_tokens": 90_000},
            {"step_index": 2, "model": "gemini-4-hydrogen-high", "input_tokens": 25_000, "cache_read_tokens": 80_000},
        ],
        session_id="s-warm",
    )
    assert warm_hit.cold_drop_count == 0
    assert warm_hit.cache_hit_rate == round(170_000 / 205_000, 4)

    # 6. Bool token values are rejected (never coerced to 1)
    bool_steps = analyze_steps_cache_telemetry(
        [{"step_index": 1, "model": "gemini-4-hydrogen-high", "input_tokens": True, "cache_read_tokens": False}],
        session_id="s-bool",
    )
    assert bool_steps.turns == 0
    assert bool_steps.total_input_tokens == 0
    assert bool_steps.total_cache_read_tokens == 0
    assert bool_steps.cache_hit_rate == 0.0


def test_ac2_1_intra_session_step_index_deduplication() -> None:
    overlapping_steps = [
        {"step_index": 1, "model": "gemini-4-hydrogen-high", "input_tokens": 8_383, "cache_read_tokens": 140_000},
        {"step_index": 1, "model": "gemini-4-hydrogen-high", "input_tokens": 8_383, "cache_read_tokens": 140_000},
        {"step_index": 2, "model": "gemini-4-hydrogen-high", "input_tokens": 148_260, "cache_read_tokens": 0},
        {"step_index": 2, "model": "gemini-4-hydrogen-high", "input_tokens": 148_260, "cache_read_tokens": 0},
    ]
    res = analyze_steps_cache_telemetry(overlapping_steps, session_id="s-overlap", role="coder")
    assert res.turns == 2
    assert res.cold_drop_count == 1
    assert res.cold_drop_tokens == 148_260
    assert res.total_input_tokens == 156_643
    assert res.total_cache_read_tokens == 140_000

    # Steps with step_index=None must NOT collapse into one another
    none_idx = analyze_steps_cache_telemetry(
        [
            {"model": "gemini-4-hydrogen-high", "input_tokens": 10_000, "cache_read_tokens": 40_000},
            {"model": "gemini-4-hydrogen-high", "input_tokens": 5_000, "cache_read_tokens": 45_000},
        ],
        session_id="s-none-idx",
    )
    assert none_idx.turns == 2
    assert none_idx.total_input_tokens == 15_000
    assert none_idx.total_cache_read_tokens == 85_000


def test_ac2_1_streaming_transcript_scan_and_guard_import_isolation(tmp_path: Path) -> None:
    tp = tmp_path / "stream_session.jsonl"
    lines = [
        json.dumps({"step_index": 0, "type": "TOOL", "source": "MODEL", "content": "x" * 2048}),
        "not valid json line {{{",
        json.dumps(
            {
                "step_index": 1,
                "model": "gemini-4-hydrogen-high",
                "input_tokens": 8_383,
                "cache_read_tokens": 140_000,
            }
        ),
        json.dumps(
            {
                "step_index": 2,
                "model": "gemini-4-hydrogen-high",
                "input_tokens": 148_260,
                "cache_read_tokens": 0,
            }
        ),
    ]
    tp.write_text("\n".join(lines) + "\n", encoding="utf-8")

    res = analyze_transcript_cache_telemetry(tp, session_id="s-stream", role="surgeon")
    assert res.session_id == "s-stream"
    assert res.role == "surgeon"
    assert res.turns == 2
    assert res.cold_drop_count == 1
    assert res.cold_drop_tokens == 148_260
    assert res.latest_tokens == 148_260

    missing_res = analyze_transcript_cache_telemetry(tmp_path / "nonexistent.jsonl", session_id="s-missing")
    assert missing_res.turns == 0
    assert missing_res.cache_hit_rate == 0.0

    # Verify tools.common.cache_telemetry is NEVER imported by orchestrator_guard
    probe = (
        "import json, sys; "
        "import tools.brigade.orchestrator_guard; "
        "print(json.dumps('tools.common.cache_telemetry' in sys.modules))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(proc.stdout.strip()) is False, "orchestrator_guard must NEVER import tools.common.cache_telemetry"


def test_ac2_1_aggregate_cache_telemetry_and_worst_sessions_top3_sort() -> None:
    sig = inspect.signature(aggregate_cache_telemetry)
    assert "dedup_step_keys" in sig.parameters, "aggregate_cache_telemetry must accept dedup_step_keys"

    items = [
        SessionCacheTelemetry(session_id="s-empty", role="coder", turns=0),
        SessionCacheTelemetry(
            session_id="s-clean",
            role="coder",
            turns=4,
            total_input_tokens=5_000,
            total_cache_read_tokens=95_000,
            cache_hit_rate=0.95,
            cold_drop_count=0,
            cold_drop_tokens=0,
        ),
        SessionCacheTelemetry(
            session_id="s-low-hit",
            role="researcher",
            turns=2,
            total_input_tokens=80_000,
            total_cache_read_tokens=20_000,
            cache_hit_rate=0.20,
            cold_drop_count=0,
            cold_drop_tokens=0,
        ),
        SessionCacheTelemetry(
            session_id="s-drop-med",
            role="surgeon",
            turns=3,
            total_input_tokens=120_000,
            total_cache_read_tokens=120_000,
            cache_hit_rate=0.50,
            cold_drop_count=1,
            cold_drop_tokens=100_000,
        ),
        SessionCacheTelemetry(
            session_id="s-drop-big",
            role="spec_writer",
            turns=5,
            total_input_tokens=240_000,
            total_cache_read_tokens=360_000,
            cache_hit_rate=0.60,
            cold_drop_count=2,
            cold_drop_tokens=200_000,
        ),
        SessionCacheTelemetry(
            session_id="s-drop-tie-low",
            role="seam_architect",
            turns=3,
            total_input_tokens=140_000,
            total_cache_read_tokens=60_000,
            cache_hit_rate=0.30,
            cold_drop_count=1,
            cold_drop_tokens=100_000,
        ),
    ]

    agg = aggregate_cache_telemetry(items)
    assert isinstance(agg, AggregateCacheTelemetry)
    assert agg.sessions_with_telemetry == 5
    assert agg.total_turns == 17
    assert agg.total_input_tokens == 585_000
    assert agg.total_cache_read_tokens == 655_000
    assert agg.cache_hit_rate == round(655_000 / 1_240_000, 4)
    assert agg.cold_drop_count == 4
    assert agg.cold_drop_tokens == 400_000
    assert len(agg.worst_sessions) == 3
    assert [w["session_id"] for w in agg.worst_sessions] == [
        "s-drop-big",
        "s-drop-tie-low",
        "s-drop-med",
    ]
    assert AggregateCacheTelemetry.from_dict(agg.to_dict()) == agg


# ============================================================================
# AC-2.2: brigade status & brigade check-heat Integration
# ============================================================================


def test_ac2_2_brigade_status_telemetry_resolution_omit_empty_and_read_only(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    _isolate_cache_telemetry_env: Dict[str, Path],
) -> None:
    stations_file = _isolate_cache_telemetry_env["stations_file"]
    brain_dir = _isolate_cache_telemetry_env["brain_dir"]

    # 1. Empty / unresolved repo + absent edge_active_stations.json -> strictly read-only & omit empty
    empty_repo = _make_brigade_repo(
        tmp_path,
        "empty_repo",
        {
            "coder": {"role": "coder", "conversation_id": "swarm:coder", "name": "Coder Station", "status": "IDLE"},
            "surgeon": {"role": "surgeon", "conversation_id": "missing-uuid-9999", "name": "Surgeon Station", "status": "IDLE"},
        },
    )

    orig_exists = Path.exists

    def _win_strict_exists(self_path: Path) -> bool:
        for idx, part in enumerate(self_path.parts):
            if idx == 0 and len(part) >= 2 and part[1] == ":":
                continue
            if ":" in part or part == "..":
                raise OSError(22, f"WinError 123 invalid path segment: {part!r}")
        return orig_exists(self_path)

    with monkeypatch.context() as mp:
        mp.setattr(Path, "exists", _win_strict_exists)
        assert not stations_file.exists()

        assert cmd_status(argparse.Namespace(repo=str(empty_repo), format="json")) == 0
        out_json_empty = json.loads(capsys.readouterr().out)
        assert "brigade_status" in out_json_empty
        assert "station_telemetry" not in out_json_empty, "[INV-BRIGADE-OMIT-EMPTY] empty station_telemetry must be omitted"
        assert not stations_file.exists(), "brigade status must NEVER create edge_active_stations.json"

        assert cmd_status(argparse.Namespace(repo=str(empty_repo), format="toon")) == 0
        out_toon_empty = capsys.readouterr().out
        assert "station_telemetry" not in out_toon_empty

        assert cmd_status(argparse.Namespace(repo=str(empty_repo), format="human")) == 0
        out_human_empty = capsys.readouterr().out
        assert "cache " not in out_human_empty.lower()
        assert not stations_file.exists()

    # 2. Populated telemetry:
    #    - Legacy synthetic `swarm:coder` in brigade.json resolved via promoted real CID + transcriptPath in edge_active_stations.json
    #    - Real UUID `res-uuid-1111` resolved via brain_dir fallback
    coder_real_cid = "aaaa1111-bbbb-4222-8ccc-333344445555"
    coder_tp = _write_jsonl(
        tmp_path / "custom_coder_logs" / "transcript.jsonl",
        [
            {"step_index": 1, "model": "gemini-4-hydrogen-high", "input_tokens": 10_000, "cache_read_tokens": 140_000},
            {"step_index": 2, "model": "gemini-4-hydrogen-high", "input_tokens": 178_400, "cache_read_tokens": 0},
        ],
    )
    stations_file.parent.mkdir(parents=True, exist_ok=True)
    stations_file.write_text(
        json.dumps(
            {
                "version": "1.0",
                "sessions": {},
                "stations": {
                    coder_real_cid: {
                        "conversationId": coder_real_cid,
                        "role": "CODER",
                        "canonicalRole": "CODER",
                        "swarmName": "coder",
                        "status": "IDLE",
                        "transcriptPath": str(coder_tp),
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    researcher_cid = "bbbb1111-cccc-4222-8ddd-444455556666"
    _write_jsonl(
        brain_dir / researcher_cid / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {"step_index": 1, "model": "gemini-4-neon-high", "input_tokens": 3_700, "cache_read_tokens": 38_400},
        ],
    )

    live_repo = _make_brigade_repo(
        tmp_path,
        "live_repo",
        {
            "coder": {"role": "coder", "conversation_id": "swarm:coder", "name": "Coder Station", "status": "IDLE"},
            "researcher": {"role": "researcher", "conversation_id": researcher_cid, "name": "Researcher Station", "status": "IDLE"},
        },
    )

    # Human output shows compact inline heat + cache summary (including cold drop count for coder)
    assert cmd_status(argparse.Namespace(repo=str(live_repo), format="human")) == 0
    out_human = capsys.readouterr().out
    assert "178,400" in out_human
    assert "42,100" in out_human
    assert "cache" in out_human.lower()
    assert "cold drop" in out_human.lower()

    # JSON output preserves brigade_status and adds non-empty station_telemetry
    assert cmd_status(argparse.Namespace(repo=str(live_repo), format="json")) == 0
    out_json = json.loads(capsys.readouterr().out)
    assert "brigade_status" in out_json
    assert "station_telemetry" in out_json and out_json["station_telemetry"]
    telem_blob = json.dumps(out_json["station_telemetry"])
    assert "178400" in telem_blob
    assert "42100" in telem_blob

    # TOON output also includes station_telemetry
    assert cmd_status(argparse.Namespace(repo=str(live_repo), format="toon")) == 0
    out_toon = capsys.readouterr().out
    assert "station_telemetry" in out_toon
    assert "178400" in out_toon


def test_ac2_2_brigade_check_heat_role_flag_and_cache_summary(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    parser = build_parser()
    parsed_default = parser.parse_args(["check-heat", str(tmp_path / "t.jsonl")])
    assert getattr(parsed_default, "role", None) == ""
    parsed_orch = parser.parse_args(["check-heat", str(tmp_path / "t.jsonl"), "--role", "orchestrator"])
    assert parsed_orch.role == "orchestrator"

    repo_dir = tmp_path / "heat_repo"
    repo_dir.mkdir(parents=True, exist_ok=True)

    # 280k transcript: RED for Worker (>=250k), YELLOW for Orchestrator (250k..349,999), with 1 cold drop
    hot_tp = _write_jsonl(
        tmp_path / "hot_280k.jsonl",
        [
            {"step_index": 1, "model": "gemini-4-hydrogen-high", "input_tokens": 20_000, "cache_read_tokens": 200_000},
            {"step_index": 2, "model": "gemini-4-hydrogen-high", "input_tokens": 280_000, "cache_read_tokens": 0},
        ],
    )

    assert cmd_check_heat(argparse.Namespace(transcript=str(hot_tp), repo=str(repo_dir), role="")) == 0
    out_worker = capsys.readouterr().out
    assert "RED" in out_worker
    assert "Cache Hit Rate:" in out_worker
    assert "Cold Drops:" in out_worker

    assert cmd_check_heat(argparse.Namespace(transcript=str(hot_tp), repo=str(repo_dir), role="orchestrator")) == 0
    out_orch = capsys.readouterr().out
    assert "YELLOW" in out_orch
    assert "RED ZONE" not in out_orch
    assert "Cache Hit Rate:" in out_orch
    assert "Cold Drops:" in out_orch

    # Plain-text non-JSONL transcript (turns == 0) omits cache summary line ([INV-BRIGADE-OMIT-EMPTY])
    plain_tp = tmp_path / "plain_mock.txt"
    plain_tp.write_text("a" * 4000, encoding="utf-8")
    assert cmd_check_heat(argparse.Namespace(transcript=str(plain_tp), repo=str(repo_dir), role="")) == 0
    out_plain = capsys.readouterr().out
    assert "Cache Hit Rate:" not in out_plain
    assert "Cold Drops:" not in out_plain


# ============================================================================
# AC-2.3: edge-distill Models, TOON Budget, Harvester & Bus Adapter
# ============================================================================


def test_ac2_3_cache_telemetry_summary_model_and_friction_digest_compat() -> None:
    summary_cls = getattr(models_economy, "CacheTelemetrySummary", None)
    assert summary_cls is not None, "CacheTelemetrySummary must be defined in tools.distill.models_economy"
    assert getattr(distill_models, "CacheTelemetrySummary", None) is summary_cls, (
        "CacheTelemetrySummary must be re-exported via tools.distill.models"
    )
    assert "CacheTelemetrySummary" in distill_models.__all__

    sample = summary_cls(
        sessions_with_telemetry=2,
        total_turns=5,
        total_input_tokens=160_000,
        total_cache_read_tokens=290_000,
        cache_hit_rate=0.6444,
        cold_drop_count=1,
        cold_drop_tokens=148_260,
        worst_sessions=[
            {
                "session_id": "11111111-1111-4111-8111-111111111111",
                "role": "coder",
                "cache_hit_rate": 0.4719,
                "cold_drop_count": 1,
                "cold_drop_tokens": 148_260,
            }
        ],
    )
    assert summary_cls.from_dict(sample.to_dict()) == sample
    assert isinstance(sample.to_toon(), str) and sample.to_toon().strip()

    # Legacy FrictionDigest dict lacking cache_telemetry deserializes cleanly with cache_telemetry=None
    legacy = FrictionDigest.from_dict(
        {
            "digest_id": "DIGEST-legacy",
            "project_path": "/tmp/demo",
            "project_name": "demo",
            "generated_at": "2026-12-23T00:00:00Z",
            "sessions_analyzed": ["s1"],
        }
    )
    assert hasattr(legacy, "cache_telemetry")
    assert legacy.cache_telemetry is None

    # Populated FrictionDigest round-trips cleanly
    populated = FrictionDigest(
        digest_id="DIGEST-live",
        project_path="/tmp/demo",
        project_name="demo",
        generated_at="2026-12-23T00:00:00Z",
        sessions_analyzed=["s1", "s2"],
        cache_telemetry=sample,
    )
    restored = FrictionDigest.from_dict(populated.to_dict())
    assert restored.cache_telemetry == sample


def test_ac2_3_render_cache_telemetry_toon_omit_empty_and_budget_fairness() -> None:
    render_fn = getattr(models_toon, "_render_cache_telemetry_toon", None)
    assert callable(render_fn), "_render_cache_telemetry_toon must exist in tools.distill.models_toon"
    summary_cls = getattr(models_economy, "CacheTelemetrySummary", None)
    assert summary_cls is not None

    # Empty / None omits section cleanly ([INV-BRIGADE-OMIT-EMPTY])
    assert render_fn(None) is None
    assert render_fn(summary_cls(sessions_with_telemetry=0)) is None

    empty_digest = FrictionDigest(
        digest_id="DIGEST-empty",
        project_path="/tmp/demo",
        project_name="demo",
        generated_at="2026-12-23T00:00:00Z",
        cache_telemetry=None,
    )
    assert "## Cache Telemetry" not in empty_digest.to_toon()

    zero_digest = FrictionDigest(
        digest_id="DIGEST-zero",
        project_path="/tmp/demo",
        project_name="demo",
        generated_at="2026-12-23T00:00:00Z",
        cache_telemetry=summary_cls(sessions_with_telemetry=0),
    )
    assert "## Cache Telemetry" not in zero_digest.to_toon()

    # Budget fairness: to_toon(max_tokens=2000) stays <= 8000 chars without starving Repeated Escalations
    heavy_escalations = [
        RepeatedEscalation(
            escalation_id=f"esc-{i}",
            category="REPEATED_CORRECTION",
            pattern_key=f"escalation-pattern-{i}",
            occurrence_count=3,
            occurrences=[{"text": f"User escalation quote #{i}: fix broken production invariant immediately"}],
        )
        for i in range(6)
    ]
    heavy_frictions = [
        ToolFrictionSignal(
            signal_id=f"tf-{i}",
            tool_name=f"run_command_{i}",
            command_or_args=f"pytest tests/test_mod_{i}.py --verbose",
            error_output=("Error detail line " * 40),
            conversation_id=f"sess-{i}",
            step_index=i,
            timestamp="2026-12-23T00:00:00Z",
            exit_code=1,
        )
        for i in range(15)
    ]
    heavy_nav = [
        NavigationFrictionSignal(
            signal_type="blind_grep",
            session_id=f"sess-{i}",
            role="coder",
            step_index=i,
            count=5,
            metric_value=12000,
            summary="Repeated redundant search across repository " * 15,
        )
        for i in range(15)
    ]
    cache_summary = summary_cls(
        sessions_with_telemetry=4,
        total_turns=20,
        total_input_tokens=450_000,
        total_cache_read_tokens=1_200_000,
        cache_hit_rate=0.7273,
        cold_drop_count=2,
        cold_drop_tokens=296_520,
        worst_sessions=[
            {
                "session_id": "11111111-1111-4111-8111-111111111111",
                "role": "coder",
                "cache_hit_rate": 0.45,
                "cold_drop_count": 2,
                "cold_drop_tokens": 296_520,
            }
        ],
    )
    heavy_digest = FrictionDigest(
        digest_id="DIGEST-heavy",
        project_path="/tmp/demo",
        project_name="demo",
        generated_at="2026-12-23T00:00:00Z",
        sessions_analyzed=[f"sess-{i}" for i in range(15)],
        repeated_escalations=heavy_escalations,
        tool_frictions=heavy_frictions,
        navigation_frictions=heavy_nav,
        total_tokens_estimate=900_000,
        cache_telemetry=cache_summary,
    )
    toon_out = heavy_digest.to_toon(max_tokens=2000)
    assert len(toon_out) <= 8000, f"TOON output exceeded 8000-char budget: {len(toon_out)}"
    assert "## Repeated Escalations" in toon_out
    assert "## Cache Telemetry" in toon_out


def test_ac2_3_harvester_harvest_roles_fork_prefix_dedup_and_zero_token_empty(
    tmp_path: Path,
    _isolate_cache_telemetry_env: Dict[str, Path],
) -> None:
    sig = inspect.signature(harvester_runner.build_friction_digest)
    assert "session_roles" in sig.parameters, "build_friction_digest must accept optional session_roles"

    repo_dir = tmp_path / "target_proj"
    repo_dir.mkdir(parents=True, exist_ok=True)
    brain_dir = _isolate_cache_telemetry_env["brain_dir"]
    stations_file = _isolate_cache_telemetry_env["stations_file"]

    spec_cid = "11111111-1111-4111-8111-111111111111"
    examiner_cid = "22222222-2222-4222-8222-222222222222"
    parent_cid = "00000000-0000-4000-8000-000000000000"

    stations_file.parent.mkdir(parents=True, exist_ok=True)
    stations_file.write_text(
        json.dumps(
            {
                "version": "1.0",
                "sessions": {},
                "stations": {
                    spec_cid: {"conversationId": spec_cid, "role": "SPEC_WRITER", "parentConversationId": parent_cid},
                    examiner_cid: {"conversationId": examiner_cid, "role": "EXAMINER", "parentConversationId": parent_cid},
                },
            }
        ),
        encoding="utf-8",
    )

    pre_fork_steps = [
        {
            "step_index": 0,
            "source": "SYSTEM",
            "workspaceUris": [str(repo_dir)],
            "content": "You are SPEC_WRITER.",
            "created_at": "2026-12-23T01:00:00Z",
        },
        {
            "step_index": 1,
            "source": "MODEL",
            "model": "gemini-4-neon-high",
            "input_tokens": 8_383,
            "cache_read_tokens": 140_000,
            "created_at": "2026-12-23T01:00:10Z",
        },
        {
            "step_index": 2,
            "source": "MODEL",
            "model": "gemini-4-neon-high",
            "input_tokens": 148_260,
            "cache_read_tokens": 0,
            "created_at": "2026-12-23T01:01:10Z",
        },
    ]
    post_fork_examiner_step = {
        "step_index": 3,
        "source": "MODEL",
        "model": "gemini-4-neon-high",
        "input_tokens": 5_000,
        "cache_read_tokens": 150_000,
        "created_at": "2026-12-23T01:02:10Z",
    }

    _write_jsonl(brain_dir / spec_cid / ".system_generated" / "logs" / "transcript.jsonl", pre_fork_steps)
    _write_jsonl(
        brain_dir / examiner_cid / ".system_generated" / "logs" / "transcript.jsonl",
        [*pre_fork_steps, post_fork_examiner_step],
    )

    harvester = TranscriptGraphHarvester(
        repo_path=repo_dir,
        brain_roots=[brain_dir],
        active_stations_file=stations_file,
    )
    digest = harvester.harvest(reprocess=True)
    assert set(digest.sessions_analyzed) == {spec_cid, examiner_cid}
    assert digest.cache_telemetry is not None, "harvest() must populate FrictionDigest.cache_telemetry"

    # Fork-prefix deduplication: pre-fork steps (step 1 & cold-drop step 2) counted ONCE, not doubled!
    ct = digest.cache_telemetry
    assert ct.total_turns == 3, f"Expected 3 deduplicated turns (not 5), got {ct.total_turns}"
    assert ct.cold_drop_count == 1, f"Expected 1 deduplicated cold drop (not 2), got {ct.cold_drop_count}"
    assert ct.cold_drop_tokens == 148_260
    assert ct.total_input_tokens == 161_643
    assert ct.total_cache_read_tokens == 290_000
    assert ct.worst_sessions, "worst_sessions must include telemetry sessions"
    roles_seen = {str(w.get("role", "")).lower() for w in ct.worst_sessions}
    assert roles_seen.issubset({"spec_writer", "examiner"}) and roles_seen, (
        f"Expected accurate station roles from _session_roles, got {roles_seen}"
    )

    # Empty harvest -> cache_telemetry MUST be None ([INV-DISTILL-ZERO-TOKEN-EXIT])
    empty_brain = tmp_path / "empty_brain"
    empty_brain.mkdir(parents=True, exist_ok=True)
    empty_harvester = TranscriptGraphHarvester(repo_path=repo_dir, brain_roots=[empty_brain])
    empty_digest = empty_harvester.harvest()
    assert empty_digest.sessions_analyzed == []
    assert empty_digest.cache_telemetry is None


def test_ac2_3_harvest_bus_populates_cache_telemetry_dedups_overlap_and_empty_is_none(
    tmp_path: Path,
) -> None:
    bus_root = tmp_path / "Edge-Holding-Bus"
    for sub in ("nodes", "registry", "shared-distilled"):
        (bus_root / sub).mkdir(parents=True, exist_ok=True)

    sid = "33333333-3333-4333-8333-333333333333"
    step_1 = {
        "node_id": "node-alpha",
        "session_id": sid,
        "project_slug": "demo-app",
        "step_index": 1,
        "model": "gemini-4-hydrogen-high",
        "input_tokens": 8_383,
        "cache_read_tokens": 140_000,
        "created_at": "2026-12-23T02:00:00Z",
    }
    step_2 = {
        "node_id": "node-alpha",
        "session_id": sid,
        "project_slug": "demo-app",
        "step_index": 2,
        "model": "gemini-4-hydrogen-high",
        "input_tokens": 148_260,
        "cache_read_tokens": 0,
        "created_at": "2026-12-23T02:01:00Z",
    }
    # Write overlapping delta chunks containing the same step_index records
    _write_gz_jsonl(bus_root / "nodes" / "node-alpha" / "deltas" / "delta-0001.jsonl.gz", [step_1, step_2])
    _write_gz_jsonl(bus_root / "nodes" / "node-alpha" / "deltas" / "delta-0002.jsonl.gz", [step_1, step_2])

    digest = bus_adapter.harvest_bus(bus_root)
    assert digest.cache_telemetry is not None, "harvest_bus() must populate FrictionDigest.cache_telemetry"
    ct = digest.cache_telemetry
    assert ct.sessions_with_telemetry == 1
    assert ct.total_turns == 2
    assert ct.cold_drop_count == 1
    assert ct.cold_drop_tokens == 148_260
    assert ct.total_input_tokens == 156_643
    assert ct.total_cache_read_tokens == 140_000

    # Empty bus -> cache_telemetry MUST be None ([INV-DISTILL-ZERO-TOKEN-EXIT])
    empty_bus = tmp_path / "Empty-Holding-Bus"
    for sub in ("nodes", "registry", "shared-distilled"):
        (empty_bus / sub).mkdir(parents=True, exist_ok=True)
    empty_digest = bus_adapter.harvest_bus(empty_bus)
    assert empty_digest.sessions_analyzed == []
    assert empty_digest.cache_telemetry is None
