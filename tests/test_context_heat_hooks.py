"""Hermetic RED/contract test suite for Slice 1 (#47, Parent Spec #46):
Unified Heat SSOT, <5ms Tail-Seek Scanner, Concurrency-Safe StationStore &
Real-CID Promotion, PreInvocation Self-Heat Sentinel, and Bloated-Elephant Guard.
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
import inspect
import json
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Dict, List

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.brigade import fsm as fsm_module
from tools.brigade import orchestrator_guard as guard
from tools.brigade.fsm_ops import constants as fsm_constants
from tools.brigade.guard import heat_policy
from tools.brigade.guard import pre_invocation
from tools.brigade.guard import pre_tool
from tools.brigade.guard import station_models
from tools.brigade.guard import transcript_scanner
from tools.brigade.models import ContextHeatZone
from tools.common import env as edge_env


@pytest.fixture(autouse=True)
def _isolate_heat_hooks_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Dict[str, Path]:
    """Ensure 100% hermetic isolation: never touch real ~/.edge, ~/.gemini, or repo .edge."""
    edge_home = tmp_path / "edge_home"
    agy_dir = tmp_path / "antigravity"
    stations_file = agy_dir / "edge_active_stations.json"
    tier_file = tmp_path / "edge_tier.json"
    tier_file.write_text(
        json.dumps(
            {
                "tier": "pro",
                "branch": "main",
                "overrides": {},
                "updated_at": "2026-12-01T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("EDGE_HOME", str(edge_home))
    monkeypatch.setenv("EDGE_ANTIGRAVITY_DIR", str(agy_dir))
    monkeypatch.setenv("EDGE_ACTIVE_STATIONS_FILE", str(stations_file))
    monkeypatch.setenv("EDGE_TIER_STATE_PATH", str(tier_file))
    monkeypatch.setattr(guard, "ACTIVE_STATIONS_FILE", stations_file)
    monkeypatch.chdir(tmp_path)

    for key in (
        "EDGE_AFK",
        "EDGE_AFK_MODE",
        "EDGE_SWARM_STALE_TTL_SECONDS",
        "EDGE_HEAT_WORKER_YELLOW",
        "EDGE_HEAT_WORKER_RED",
        "EDGE_HEAT_ORCHESTRATOR_YELLOW",
        "EDGE_HEAT_ORCHESTRATOR_RED",
    ):
        monkeypatch.delenv(key, raising=False)

    return {
        "edge_home": edge_home,
        "agy_dir": agy_dir,
        "stations_file": stations_file,
        "tier_file": tier_file,
    }


def _write_jsonl(path: Path, records: List[Dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec) + "\n")
    return path


def _seed_station(
    stations_file: Path,
    cid: str,
    canonical_role: str,
    parent_cid: str,
    *,
    status: str = "IDLE",
    tokens: int = 0,
    heat_zone: str = "GREEN",
    model: str = "gemini-4-hydrogen-medium",
    swarm_name: str = "",
    transcript_path: str = "",
    registered_at: str = "",
    last_active_at: str = "",
) -> None:
    now_iso = datetime.now(timezone.utc).isoformat()
    store = guard.StationStore(stations_file)
    env = store.load()
    rec: Dict[str, Any] = {
        "conversationId": cid,
        "role": canonical_role,
        "canonicalRole": canonical_role,
        "parentConversationId": parent_cid,
        "status": status,
        "model": model,
        "registeredAt": registered_at or now_iso,
        "lastActiveAt": last_active_at or now_iso,
        "tokenHeat": {
            "tokens": tokens,
            "heatZone": heat_zone,
            "heat_zone": heat_zone,
        },
    }
    if swarm_name:
        rec["swarmName"] = swarm_name
    if transcript_path:
        rec["transcriptPath"] = transcript_path
    env.get_stations()[cid] = rec
    if parent_cid:
        sess = env.setdefault("sessions", {}).setdefault(
            parent_cid,
            {
                "parentConversationId": parent_cid,
                "registeredStations": [],
                "lastScannedAt": now_iso,
            },
        )
        reg = sess.setdefault("registeredStations", [])
        if cid not in reg:
            reg.append(cid)
    store.save(env)


def _extract_system_message(step: Dict[str, Any]) -> str:
    assert "ephemeralMessage" not in step, f"Deprecated ephemeralMessage emitted: {step}"
    assert set(step.keys()) == {"systemMessage"}, f"Unexpected step keys: {step}"
    inner = step["systemMessage"]
    assert isinstance(inner, dict) and set(inner.keys()) == {"systemMessage"}
    assert isinstance(inner["systemMessage"], str) and inner["systemMessage"].strip()
    return inner["systemMessage"]


# ============================================================================
# AC-1.1: Unified Role-Tiered Heat SSOT, Half-Open Boundaries & Overrides
# ============================================================================


def test_ac1_1_ssot_constants_frozen_dataclass_and_reexports() -> None:
    assert heat_policy.DEFAULT_WORKER_YELLOW_THRESHOLD == 150_000
    assert heat_policy.DEFAULT_WORKER_RED_THRESHOLD == 250_000
    assert heat_policy.DEFAULT_ORCHESTRATOR_YELLOW_THRESHOLD == 250_000
    assert heat_policy.DEFAULT_ORCHESTRATOR_RED_THRESHOLD == 350_000
    assert heat_policy.GREEN_HEAT_THRESHOLD == 150_000
    assert heat_policy.YELLOW_HEAT_THRESHOLD == 250_000

    ht = heat_policy.HeatThresholds(yellow=150_000, red=250_000)
    assert ht.yellow == 150_000
    assert ht.red == 250_000
    with pytest.raises(FrozenInstanceError):
        ht.yellow = 999  # type: ignore[misc]

    # Backward-compatible module re-exports must unify on 150k / 250k SSOT
    for mod in (station_models, guard, fsm_constants, fsm_module):
        assert mod.GREEN_HEAT_THRESHOLD == 150_000, f"{mod.__name__}.GREEN_HEAT_THRESHOLD stale"
        assert mod.YELLOW_HEAT_THRESHOLD == 250_000, f"{mod.__name__}.YELLOW_HEAT_THRESHOLD stale"


@pytest.mark.parametrize(
    ("role", "tokens", "expected"),
    [
        # Workers: strict half-open [0, 150k), [150k, 250k), [250k, +inf)
        ("", 0, "GREEN"),
        ("", 149_999, "GREEN"),
        ("", 150_000, "YELLOW"),
        ("", 249_999, "YELLOW"),
        ("", 250_000, "RED"),
        ("CODER", 149_999, "GREEN"),
        ("coder", 150_000, "YELLOW"),
        ("SEAM_ARCHITECT", 249_999, "YELLOW"),
        ("SPEC_WRITER", 250_000, "RED"),
        ("EXAMINER", 250_000, "RED"),
        # Orchestrator: strict half-open [0, 250k), [250k, 350k), [350k, +inf)
        ("ORCHESTRATOR", 0, "GREEN"),
        ("ORCHESTRATOR", 249_999, "GREEN"),
        ("ORCHESTRATOR", 250_000, "YELLOW"),
        ("orchestrator", 349_999, "YELLOW"),
        ("ORCHESTRATOR", 350_000, "RED"),
        ("Orchestrator", 500_000, "RED"),
    ],
)
def test_ac1_1_half_open_boundaries_worker_and_orchestrator(
    role: str, tokens: int, expected: str
) -> None:
    assert heat_policy.classify_heat_zone(tokens, role=role) == expected


def test_ac1_1_classify_explicit_thresholds() -> None:
    custom = heat_policy.HeatThresholds(yellow=10_000, red=20_000)
    assert heat_policy.classify_heat_zone(9_999, thresholds=custom) == "GREEN"
    assert heat_policy.classify_heat_zone(10_000, thresholds=custom) == "YELLOW"
    assert heat_policy.classify_heat_zone(19_999, thresholds=custom) == "YELLOW"
    assert heat_policy.classify_heat_zone(20_000, thresholds=custom) == "RED"


def test_ac1_1_precedence_env_over_machine_json_over_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Defaults when neither env nor machine.json sets thresholds
    assert heat_policy.resolve_heat_thresholds("") == heat_policy.HeatThresholds(150_000, 250_000)
    assert heat_policy.resolve_heat_thresholds("CODER") == heat_policy.HeatThresholds(150_000, 250_000)
    assert heat_policy.resolve_heat_thresholds("ORCHESTRATOR") == heat_policy.HeatThresholds(250_000, 350_000)

    # 2. machine.json optional heat_thresholds on MachineConfig (round-trip + schema resilience)
    cfg = edge_env.MachineConfig.from_dict(
        {
            "schema_version": "1.0",
            "heat_thresholds": {
                "worker_yellow": 120_000,
                "worker_red": 200_000,
                "orchestrator_yellow": 220_000,
                "orchestrator_red": 320_000,
            },
        }
    )
    edge_env.save_machine_config(cfg)
    reloaded = edge_env.load_machine_config()
    assert getattr(reloaded, "heat_thresholds", None) == {
        "worker_yellow": 120_000,
        "worker_red": 200_000,
        "orchestrator_yellow": 220_000,
        "orchestrator_red": 320_000,
    }
    assert heat_policy.resolve_heat_thresholds("CODER") == heat_policy.HeatThresholds(120_000, 200_000)
    assert heat_policy.resolve_heat_thresholds("ORCHESTRATOR") == heat_policy.HeatThresholds(220_000, 320_000)

    # 3. Env vars override machine.json
    monkeypatch.setenv("EDGE_HEAT_WORKER_YELLOW", "100000")
    monkeypatch.setenv("EDGE_HEAT_WORKER_RED", "180000")
    monkeypatch.setenv("EDGE_HEAT_ORCHESTRATOR_YELLOW", "260000")
    monkeypatch.setenv("EDGE_HEAT_ORCHESTRATOR_RED", "380000")
    assert heat_policy.resolve_heat_thresholds("CODER") == heat_policy.HeatThresholds(100_000, 180_000)
    assert heat_policy.resolve_heat_thresholds("ORCHESTRATOR") == heat_policy.HeatThresholds(260_000, 380_000)


def test_ac1_1_invalid_bool_negative_and_inverted_threshold_fallbacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Corrupt / bool values in machine.json must fall back safely without raising
    cfg_path = edge_env.get_machine_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "heat_thresholds": {
                    "worker_yellow": True,
                    "worker_red": False,
                    "orchestrator_yellow": -10,
                    "orchestrator_red": "not-an-int",
                },
            }
        ),
        encoding="utf-8",
    )
    wt = heat_policy.resolve_heat_thresholds("CODER")
    ot = heat_policy.resolve_heat_thresholds("ORCHESTRATOR")
    assert wt == heat_policy.HeatThresholds(150_000, 250_000)
    assert ot == heat_policy.HeatThresholds(250_000, 350_000)

    # Non-int, zero, negative, equal, and inverted (red <= yellow) env vars fall back safely
    invalid_env_pairs = [
        ("abc", "def"),
        ("0", "250000"),
        ("-5000", "250000"),
        ("200000", "200000"),
        ("300000", "200000"),
    ]
    for y_raw, r_raw in invalid_env_pairs:
        monkeypatch.setenv("EDGE_HEAT_WORKER_YELLOW", y_raw)
        monkeypatch.setenv("EDGE_HEAT_WORKER_RED", r_raw)
        resolved = heat_policy.resolve_heat_thresholds("CODER")
        assert 0 < resolved.yellow < resolved.red, f"Invariant broken for ({y_raw!r}, {r_raw!r}): {resolved}"
        assert resolved == heat_policy.HeatThresholds(150_000, 250_000)


def test_ac1_1_dynamic_overrides_honored_in_swarm_guard_and_station_selector(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _isolate_heat_hooks_env: Dict[str, Path],
) -> None:
    stations_file = _isolate_heat_hooks_env["stations_file"]
    parent_cid = "orch-dyn-override"
    worker_cid = "cid-dyn-coder-1111"
    custom_tp = _write_jsonl(
        tmp_path / "custom_logs" / "coder.jsonl",
        [{"step_index": 1, "source": "MODEL", "input_tokens": 50_000, "cache_read_tokens": 40_000}],
    )

    # Case A: lower dynamic yellow threshold (80k) makes 90k worker saturated -> allow rotation
    monkeypatch.setenv("EDGE_HEAT_WORKER_YELLOW", "80000")
    monkeypatch.setenv("EDGE_HEAT_WORKER_RED", "120000")
    _seed_station(
        stations_file,
        worker_cid,
        "CODER",
        parent_cid,
        status="IDLE",
        tokens=0,
        heat_zone="GREEN",
        swarm_name="coder",
        transcript_path=str(custom_tp),
    )

    swarm_res = guard.handle_pre_tool(
        {
            "conversationId": parent_cid,
            "toolCall": {"name": "swarm", "args": {"action": "add", "name": "coder", "brief": "Rotate hot coder"}},
        }
    )
    assert swarm_res.get("decision") == "allow"
    assert guard.StationStore(stations_file).load().get_stations()[worker_cid]["status"] == "EXHAUSTED"

    # Re-seed IDLE and confirm StationSelector also respects dynamic override + transcriptPath
    _seed_station(
        stations_file,
        worker_cid,
        "CODER",
        parent_cid,
        status="IDLE",
        tokens=0,
        heat_zone="GREEN",
        swarm_name="coder",
        transcript_path=str(custom_tp),
    )
    sel_res = guard.StationSelector.evaluate_spawn_request(
        guard.StationStore(stations_file),
        guard.TranscriptStationScanner(stations_file.parent / "brain"),
        parent_cid,
        "CODER",
    )
    assert sel_res.get("decision") == "allow"
    assert guard.StationStore(stations_file).load().get_stations()[worker_cid]["status"] == "EXHAUSTED"

    # Case B: higher dynamic yellow threshold (200k) keeps 170k worker GREEN -> deny duplicate spawn
    _write_jsonl(
        custom_tp,
        [{"step_index": 2, "source": "MODEL", "input_tokens": 100_000, "cache_read_tokens": 70_000}],
    )
    monkeypatch.setenv("EDGE_HEAT_WORKER_YELLOW", "200000")
    monkeypatch.setenv("EDGE_HEAT_WORKER_RED", "300000")
    _seed_station(
        stations_file,
        worker_cid,
        "CODER",
        parent_cid,
        status="IDLE",
        tokens=0,
        heat_zone="GREEN",
        swarm_name="coder",
        transcript_path=str(custom_tp),
    )

    swarm_deny = guard.handle_pre_tool(
        {
            "conversationId": parent_cid,
            "toolCall": {"name": "swarm", "args": {"action": "add", "name": "coder", "brief": "Duplicate coder"}},
        }
    )
    assert swarm_deny.get("decision") == "deny"

    sel_deny = guard.StationSelector.evaluate_spawn_request(
        guard.StationStore(stations_file),
        guard.TranscriptStationScanner(stations_file.parent / "brain"),
        parent_cid,
        "CODER",
    )
    assert sel_deny.get("decision") == "deny"


# ============================================================================
# AC-1.2: <5ms Bounded Tail-Seek Scanner & Windows-Safe CID Handling
# ============================================================================


def test_ac1_2_read_transcript_live_heat_tail_seek_chunk_boundary_and_zero_step(
    tmp_path: Path,
) -> None:
    read_fn = getattr(transcript_scanner, "read_transcript_live_heat", None)
    assert callable(read_fn), "transcript_scanner.read_transcript_live_heat must be defined"

    # 1. Partial-line carry across a 256-byte chunk boundary
    tp_boundary = tmp_path / "chunk_boundary.jsonl"
    prefix_line = json.dumps({"step_index": 0, "type": "TOOL", "source": "MODEL", "content": "a" * 90})
    token_line = json.dumps(
        {
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "source": "MODEL",
            "input_tokens": 65_000,
            "cache_read_tokens": 100_000,
            "content": "b" * 140,
        }
    )
    trailing_lines = [
        json.dumps({"step_index": i, "type": "TOOL", "source": "MODEL", "content": "c" * 70})
        for i in range(2, 6)
    ]
    tp_boundary.write_text("\n".join([prefix_line, token_line, *trailing_lines]) + "\n", encoding="utf-8")
    # Choose chunk_bytes so EOF - chunk_bytes cuts straight through token_line
    assert read_fn(tp_boundary, chunk_bytes=256, max_scan_bytes=4096) == (165_000, True)

    # 2. Single JSON line larger than 64KB chunk_bytes carries cleanly across 2 chunks
    tp_huge_line = tmp_path / "huge_line.jsonl"
    huge_rec = {
        "step_index": 3,
        "type": "PLANNER_RESPONSE",
        "source": "MODEL",
        "input_tokens": 80_000,
        "cache_read_tokens": 20_000,
        "content": "z" * 80_000,
    }
    _write_jsonl(tp_huge_line, [huge_rec])
    assert read_fn(tp_huge_line, chunk_bytes=65_536, max_scan_bytes=1_048_576) == (100_000, True)

    # 3. Explicit 0-token step continues scanning backwards for a prior positive step
    tp_zero_cont = _write_jsonl(
        tmp_path / "zero_continue.jsonl",
        [
            {"step_index": 1, "source": "MODEL", "input_tokens": 35_000, "cache_read_tokens": 15_000},
            {"step_index": 2, "source": "MODEL", "input_tokens": 0, "cache_read_tokens": 0},
        ],
    )
    assert read_fn(tp_zero_cont) == (50_000, True)

    # 4. Only an explicit 0-token step returns (0, True)
    tp_zero_only = _write_jsonl(
        tmp_path / "zero_only.jsonl",
        [{"step_index": 1, "source": "MODEL", "input_tokens": 0, "cache_read_tokens": 0}],
    )
    assert read_fn(tp_zero_only) == (0, True)


def test_ac1_2_bool_rejection_and_structured_jsonl_false_red_guard(tmp_path: Path) -> None:
    read_fn = getattr(transcript_scanner, "read_transcript_live_heat", None)
    assert callable(read_fn), "transcript_scanner.read_transcript_live_heat must be defined"

    # 1. Bool token values are rejected before int coercion
    tp_bool_after_valid = _write_jsonl(
        tmp_path / "bool_after_valid.jsonl",
        [
            {"step_index": 1, "source": "MODEL", "input_tokens": 12_000, "cache_read_tokens": 3_000},
            {"step_index": 2, "source": "MODEL", "input_tokens": True, "cache_read_tokens": False},
        ],
    )
    assert read_fn(tp_bool_after_valid) == (15_000, True)

    tp_bool_only = _write_jsonl(
        tmp_path / "bool_only.jsonl",
        [{"step_index": 1, "type": "PLANNER_RESPONSE", "source": "MODEL", "input_tokens": True, "cache_read_tokens": True}],
    )
    assert read_fn(tp_bool_only) == (0, False)

    # 2. >256KB trailing structured tool logs:
    #    - With default 1MB cap, earlier token step is still found
    #    - When trailing structured tool logs exceed max_scan_bytes (and 1MB default cap), returns (0, False) — NO false-RED!
    tp_trailing_350k = tmp_path / "trailing_350k.jsonl"
    tool_line = json.dumps({"step_index": 9, "type": "TOOL", "source": "MODEL", "content": "x" * 2000}) + "\n"
    with open(tp_trailing_350k, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"step_index": 1, "source": "MODEL", "input_tokens": 30_000, "cache_read_tokens": 12_000}) + "\n")
        for _ in range(180):  # ~370KB of structured tool logs
            fh.write(tool_line)
    assert read_fn(tp_trailing_350k) == (42_000, True)
    assert read_fn(tp_trailing_350k, max_scan_bytes=262_144) == (0, False)

    # 3. >1.2MB of structured tool logs with default 1MB cap -> (0, False), NEVER file_size // 4
    tp_trailing_over_1mb = tmp_path / "trailing_over_1mb.jsonl"
    with open(tp_trailing_over_1mb, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"step_index": 1, "source": "MODEL", "input_tokens": 20_000, "cache_read_tokens": 5_000}) + "\n")
        for _ in range(620):  # ~1.28MB
            fh.write(tool_line)
    assert read_fn(tp_trailing_over_1mb) == (0, False)

    # 4. Structured tokenless JSONL (>300KB) returns (0, False), NEVER file_size // 4
    tp_tokenless_structured = tmp_path / "tokenless_structured.jsonl"
    with open(tp_tokenless_structured, "w", encoding="utf-8") as fh:
        for _ in range(160):
            fh.write(tool_line)
    assert read_fn(tp_tokenless_structured) == (0, False)

    # 5. Plain-text non-JSONL mock falls back to chars // 4
    tp_plain = tmp_path / "plain_mock.txt"
    tp_plain.write_text("a" * 4000, encoding="utf-8")
    assert read_fn(tp_plain) == (1000, False)


def test_ac1_2_five_mb_jsonl_under_5ms_and_hooks_under_50ms_zero_subprocesses(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _isolate_heat_hooks_env: Dict[str, Path],
) -> None:
    read_fn = getattr(transcript_scanner, "read_transcript_live_heat", None)
    assert callable(read_fn), "transcript_scanner.read_transcript_live_heat must be defined"

    big_tp = tmp_path / "five_mb_transcript.jsonl"
    filler = json.dumps({"step_index": 10, "type": "TOOL", "source": "MODEL", "content": "d" * 4000}) + "\n"
    tail_token = json.dumps(
        {
            "step_index": 999,
            "type": "PLANNER_RESPONSE",
            "source": "MODEL",
            "input_tokens": 120_000,
            "cache_read_tokens": 45_000,
        }
    ) + "\n"
    with open(big_tp, "w", encoding="utf-8") as fh:
        for _ in range(1320):  # > 5.3MB
            fh.write(filler)
        fh.write(tail_token)
        for _ in range(4):  # ~16KB of trailing tool output
            fh.write(filler)

    assert big_tp.stat().st_size >= 5 * 1024 * 1024

    # Warm tiny read to avoid first-call import/loader jitter, and warm big_tp first open
    # so Windows Defender/NTFS real-time scan of the newly created temp file doesn't skew tail-seek timing.
    warm_tp = _write_jsonl(tmp_path / "warm.jsonl", [{"input_tokens": 10, "cache_read_tokens": 0}])
    assert read_fn(warm_tp) == (10, True)
    with open(big_tp, "rb") as _w:
        _w.read(1)

    t0 = time.perf_counter()
    tokens, found = read_fn(big_tp)
    scan_ms = (time.perf_counter() - t0) * 1000.0
    assert (tokens, found) == (165_000, True)
    assert scan_ms < 5.0, f"5MB JSONL tail-seek took {scan_ms:.2f}ms (budget: <5ms)"

    # Full handle_pre_invocation & handle_pre_tool stay <50ms with ZERO subprocesses
    stations_file = _isolate_heat_hooks_env["stations_file"]
    parent_cid = "orch-perf-5mb"
    coder_cid = "cid-coder-perf-5mb"
    _seed_station(
        stations_file,
        coder_cid,
        "CODER",
        parent_cid,
        swarm_name="coder",
        transcript_path=str(big_tp),
    )

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Hook hot path must spawn zero subprocesses")),
    )

    artifact_dir = tmp_path / "artifact_5mb"
    t1 = time.perf_counter()
    inv_res = guard.handle_pre_invocation(
        {
            "conversationId": coder_cid,
            "transcriptPath": str(big_tp),
            "artifactDirectoryPath": str(artifact_dir),
            "invocationNum": 2,
        }
    )
    inv_ms = (time.perf_counter() - t1) * 1000.0
    assert isinstance(inv_res, dict)
    assert inv_ms < 50.0, f"handle_pre_invocation took {inv_ms:.2f}ms (>= 50ms)"

    t2 = time.perf_counter()
    tool_res = guard.handle_pre_tool(
        {
            "conversationId": parent_cid,
            "artifactDirectoryPath": str(tmp_path / "orch_artifact_5mb"),
            "toolCall": {"name": "post_message", "args": {"text": "@coder check status"}},
        }
    )
    tool_ms = (time.perf_counter() - t2) * 1000.0
    assert isinstance(tool_res, dict)
    assert tool_ms < 50.0, f"handle_pre_tool took {tool_ms:.2f}ms (>= 50ms)"


def test_ac1_2_calculate_subagent_heat_windows_safe_and_explicit_transcript_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scanner = guard.TranscriptStationScanner(tmp_path / "brain")

    # Simulate Windows WinError 123 if Path.exists() is ever called with ':' or '..' in path parts
    orig_exists = Path.exists

    def _win_strict_exists(self_path: Path) -> bool:
        for idx, part in enumerate(self_path.parts):
            if idx == 0 and len(part) >= 2 and part[1] == ":":
                continue
            if ":" in part or part == "..":
                raise OSError(22, f"WinError 123 invalid path segment: {part!r}")
        return orig_exists(self_path)

    monkeypatch.setattr(Path, "exists", _win_strict_exists)

    for bad_cid in ("swarm:coder", "../escape", "nested/cid", "nested\\cid"):
        rec = scanner.calculate_subagent_heat(bad_cid)
        assert rec.tokens == 0
        assert rec.heat_zone == "GREEN"

    # Explicit transcript_path + role-tiered classification
    custom_tp = _write_jsonl(
        tmp_path / "explicit.jsonl",
        [{"step_index": 1, "source": "MODEL", "input_tokens": 160_000, "cache_read_tokens": 100_000}],
    )
    worker_heat = scanner.calculate_subagent_heat("swarm:coder", transcript_path=custom_tp, role="CODER")
    orch_heat = scanner.calculate_subagent_heat("swarm:orch", transcript_path=custom_tp, role="ORCHESTRATOR")
    assert worker_heat.tokens == 260_000 and worker_heat.heat_zone == "RED"
    assert orch_heat.tokens == 260_000 and orch_heat.heat_zone == "YELLOW"


# ============================================================================
# AC-1.3: Concurrency-Safe StationStore, Fork-Safe Promotion & Sharded Lifecycle
# ============================================================================


def test_ac1_3_station_record_transcript_path_and_concurrent_store_writes(
    tmp_path: Path,
) -> None:
    rec_with_tp = guard.StationRecord(
        "cid-tp-1", "CODER", "CODER", "parent-1", transcript_path="/tmp/t.jsonl"
    )
    assert rec_with_tp.to_dict().get("transcriptPath") == "/tmp/t.jsonl"
    rec_without_tp = guard.StationRecord("cid-tp-2", "CODER", "CODER", "parent-1")
    assert "transcriptPath" not in rec_without_tp.to_dict()

    store_path = tmp_path / "concurrent_stations.json"

    def _register_one(idx: int) -> None:
        st = guard.StationStore(store_path)
        st.register(f"cid-worker-{idx:02d}", "CODER", parent_cid="orch-conc", swarm_name=f"coder-{idx}")

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(_register_one, range(16)))

    final_stations = guard.StationStore(store_path).load().get_stations()
    assert len(final_stations) == 16, f"Lost concurrent updates: only {len(final_stations)}/16 persisted"
    for idx in range(16):
        assert f"cid-worker-{idx:02d}" in final_stations

    tmp_leftovers = [p.name for p in store_path.parent.iterdir() if p.name.endswith(".tmp")]
    assert tmp_leftovers == [], f"Stray temp files left behind: {tmp_leftovers}"


def test_ac1_3_bind_and_refresh_promotes_synthetic_swarm_cid_and_syncs_brigade_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _isolate_heat_hooks_env: Dict[str, Path],
) -> None:
    assert callable(getattr(guard.StationStore, "bind_and_refresh_station", None)), (
        "StationStore.bind_and_refresh_station must be defined"
    )

    stations_file = _isolate_heat_hooks_env["stations_file"]
    parent_cid = "11111111-2222-3333-4444-555555555555"
    real_cid = "aaaa1111-bbbb-2222-cccc-333344445555"
    orig_reg_at = "2026-12-01T00:00:00+00:00"

    _seed_station(
        stations_file,
        "swarm:coder",
        "CODER",
        parent_cid,
        model="gemini-4-hydrogen-medium",
        swarm_name="coder",
        registered_at=orig_reg_at,
    )

    repo_dir = tmp_path / "repo"
    (repo_dir / ".edge").mkdir(parents=True, exist_ok=True)
    brigade_json = repo_dir / ".edge" / "brigade.json"
    brigade_json.write_text(
        json.dumps(
            {
                "version": "1.0.0",
                "stations": {
                    "CODER": {
                        "role": "CODER",
                        "conversation_id": "swarm:coder",
                        "conversationId": "swarm:coder",
                        "model": "gemini-4-hydrogen-medium",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    coder_tp = _write_jsonl(
        tmp_path / "coder_promoted.jsonl",
        [
            {
                "step_index": 0,
                "source": "SYSTEM",
                "content": (
                    f"[Message] timestamp=2026-12-23T10:00:00Z sender={parent_cid} "
                    "priority=MESSAGE_PRIORITY_HIGH content=You have just started. "
                    "Your assignment (recorded on the board as #7 for @coder):\n"
                    "You are the canonical CODER station."
                ),
            },
            {
                "step_index": 1,
                "source": "MODEL",
                "input_tokens": 40_000,
                "cache_read_tokens": 20_000,
            },
        ],
    )

    guard.handle_pre_invocation(
        {
            "conversationId": real_cid,
            "transcriptPath": str(coder_tp),
            "cwd": str(repo_dir),
            "invocationNum": 0,
        }
    )

    env = guard.StationStore(stations_file).load()
    stations = env.get_stations()
    assert "swarm:coder" not in stations, "Synthetic swarm:coder ghost must be deleted upon promotion"
    assert real_cid in stations, "Promoted real UUID must be stored in stations"
    promoted = stations[real_cid]
    assert promoted["canonicalRole"] == "CODER"
    assert promoted["parentConversationId"] == parent_cid
    assert promoted["model"] == "gemini-4-hydrogen-medium"
    assert promoted["registeredAt"] == orig_reg_at
    assert promoted["swarmName"] == "coder"
    assert promoted["transcriptPath"] == str(coder_tp)
    assert promoted["tokenHeat"]["tokens"] == 60_000
    assert promoted["tokenHeat"]["heatZone"] == "GREEN"

    reg_list = env["sessions"][parent_cid]["registeredStations"]
    assert real_cid in reg_list and "swarm:coder" not in reg_list

    brigade_data = json.loads(brigade_json.read_text(encoding="utf-8"))
    assert brigade_data["stations"]["CODER"]["conversation_id"] == real_cid

    # No-op fast path: unchanged second PreInvocation must NOT rewrite stations file
    save_calls: List[int] = []
    orig_save = guard.StationStore.save

    def _spy_save(self_store: Any, envelope: Any) -> None:
        save_calls.append(1)
        orig_save(self_store, envelope)

    monkeypatch.setattr(guard.StationStore, "save", _spy_save)
    guard.handle_pre_invocation(
        {
            "conversationId": real_cid,
            "transcriptPath": str(coder_tp),
            "cwd": str(repo_dir),
            "invocationNum": 1,
        }
    )
    assert save_calls == [], "Unchanged bound station must take zero-write no-op fast path"


def test_ac1_3_fork_hijack_guard_goldfish_and_sharded_handle_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _isolate_heat_hooks_env: Dict[str, Path],
) -> None:
    stations_file = _isolate_heat_hooks_env["stations_file"]
    parent_cid = "11111111-2222-3333-4444-666666666666"

    # 1. Goldfish examiner forked from spec_writer MUST NEVER hijack swarm:spec_writer
    _seed_station(
        stations_file,
        "swarm:spec_writer",
        "SPEC_WRITER",
        parent_cid,
        model="gemini-4-neon-high",
        swarm_name="spec_writer",
    )
    forked_examiner_cid = "eeee1111-2222-3333-4444-555566667777"
    forked_examiner_tp = _write_jsonl(
        tmp_path / "forked_examiner.jsonl",
        [
            {
                "step_index": 0,
                "source": "SYSTEM",
                "content": (
                    f"[Message] timestamp=2026-12-23T10:00:00Z sender={parent_cid} "
                    "content=You have just started. Your assignment "
                    "(recorded on the board as #1 for @spec_writer):\nYou are SPEC_WRITER."
                ),
            },
            {"step_index": 1, "source": "MODEL", "input_tokens": 50_000, "cache_read_tokens": 10_000},
        ],
    )
    with monkeypatch.context() as mp:
        mp.setattr(guard, "detect_session_role", lambda _p: ("EXAMINER", "test"))
        guard.handle_pre_invocation(
            {
                "conversationId": forked_examiner_cid,
                "transcriptPath": str(forked_examiner_tp),
                "invocationNum": 0,
            }
        )

    stations = guard.StationStore(stations_file).load().get_stations()
    assert "swarm:spec_writer" in stations, "Forked Goldfish examiner must NOT hijack swarm:spec_writer"
    assert stations["swarm:spec_writer"]["canonicalRole"] == "SPEC_WRITER"

    # 2. Elephant role mismatch (CODER forked from spec_writer) must NOT hijack swarm:spec_writer
    forked_coder_cid = "cccc9999-2222-3333-4444-555566667777"
    with monkeypatch.context() as mp:
        mp.setattr(guard, "detect_session_role", lambda _p: ("CODER", "test"))
        guard.handle_pre_invocation(
            {
                "conversationId": forked_coder_cid,
                "transcriptPath": str(forked_examiner_tp),
                "invocationNum": 0,
            }
        )
    stations = guard.StationStore(stations_file).load().get_stations()
    assert "swarm:spec_writer" in stations, "Mismatched canonical role must NOT hijack swarm:spec_writer"

    # 3. Sharded handle mismatch: coder-1 must NOT hijack swarm:coder-2
    _seed_station(
        stations_file,
        "swarm:coder-2",
        "CODER",
        parent_cid,
        swarm_name="coder-2",
    )
    coder1_tp = _write_jsonl(
        tmp_path / "coder_1.jsonl",
        [
            {
                "step_index": 0,
                "source": "SYSTEM",
                "content": (
                    f"[Message] timestamp=2026-12-23T10:00:00Z sender={parent_cid} "
                    "content=Your assignment (recorded on the board as #9 for @coder-1):\nYou are CODER."
                ),
            },
            {"step_index": 1, "source": "MODEL", "input_tokens": 10_000, "cache_read_tokens": 0},
        ],
    )
    guard.handle_pre_invocation(
        {
            "conversationId": "c0de1111-2222-3333-4444-555566667777",
            "transcriptPath": str(coder1_tp),
            "invocationNum": 0,
        }
    )
    stations = guard.StationStore(stations_file).load().get_stations()
    assert "swarm:coder-2" in stations, "coder-1 must NOT hijack sharded swarm:coder-2"
    assert "c0de1111-2222-3333-4444-555566667777" in stations, (
        "coder-1 must still bind its own real UUID without hijacking swarm:coder-2"
    )
    assert stations["c0de1111-2222-3333-4444-555566667777"]["transcriptPath"] == str(coder1_tp)


def test_ac1_3_reverse_race_post_tool_enriches_real_cid_without_ghost(
    tmp_path: Path,
    _isolate_heat_hooks_env: Dict[str, Path],
) -> None:
    stations_file = _isolate_heat_hooks_env["stations_file"]
    repo_dir = tmp_path / "repo_reverse_race"
    repo_dir.mkdir(parents=True, exist_ok=True)
    parent_cid = "11111111-2222-3333-4444-777777777777"
    real_cid = "bbbb1111-2222-3333-4444-555566667777"

    # Worker already bound its real CID before parent's PostToolUse arrived
    _seed_station(
        stations_file,
        real_cid,
        "CODER",
        parent_cid,
        model="flash",
        swarm_name="coder",
    )

    guard.handle_post_tool(
        {
            "conversationId": parent_cid,
            "cwd": str(repo_dir),
            "toolCall": {
                "name": "swarm",
                "args": {
                    "action": "add",
                    "name": "coder",
                    "model": "gemini-4-hydrogen-high",
                    "brief": "Implement Slice 1",
                },
            },
            "toolResponse": {"status": "added"},
        }
    )

    stations = guard.StationStore(stations_file).load().get_stations()
    assert "swarm:coder" not in stations, "Reverse-race PostToolUse must not create ghost swarm:coder"
    assert stations[real_cid]["model"] == "gemini-4-hydrogen-high"
    assert stations[real_cid]["swarmName"] == "coder"


def test_ac1_3_sharded_kill_and_model_scoped_by_swarm_name_and_exhausted_to_terminated(
    tmp_path: Path,
    _isolate_heat_hooks_env: Dict[str, Path],
) -> None:
    stations_file = _isolate_heat_hooks_env["stations_file"]
    repo_dir = tmp_path / "repo_sharded_ops"
    repo_dir.mkdir(parents=True, exist_ok=True)
    parent_cid = "11111111-2222-3333-4444-888888888888"

    _seed_station(
        stations_file,
        "cid-coder-1",
        "CODER",
        parent_cid,
        status="EXHAUSTED",
        model="gemini-4-hydrogen-medium",
        swarm_name="coder-1",
    )
    _seed_station(
        stations_file,
        "cid-coder-2",
        "CODER",
        parent_cid,
        status="IDLE",
        model="gemini-4-hydrogen-medium",
        swarm_name="coder-2",
    )

    # action="model" on coder-2 must NOT alter coder-1
    guard.handle_post_tool(
        {
            "conversationId": parent_cid,
            "cwd": str(repo_dir),
            "toolCall": {
                "name": "swarm",
                "args": {"action": "model", "name": "coder-2", "model": "gemini-4-neon-high"},
            },
        }
    )
    stations = guard.StationStore(stations_file).load().get_stations()
    assert stations["cid-coder-2"]["model"] == "gemini-4-neon-high"
    assert stations["cid-coder-1"]["model"] == "gemini-4-hydrogen-medium"

    # action="kill" on coder-1 must transition EXHAUSTED -> TERMINATED and NEVER touch coder-2
    guard.handle_post_tool(
        {
            "conversationId": parent_cid,
            "cwd": str(repo_dir),
            "toolCall": {"name": "swarm", "args": {"action": "kill", "name": "coder-1"}},
        }
    )
    stations = guard.StationStore(stations_file).load().get_stations()
    assert stations["cid-coder-1"]["status"] == "TERMINATED"
    assert stations["cid-coder-2"]["status"] == "IDLE"


# ============================================================================
# AC-1.4: PreInvocation Official systemMessage, invocationNum & Self-Heat Sentinel
# ============================================================================


@pytest.mark.parametrize("role", ["ORCHESTRATOR", "QA_ENGINEER", "CODER"])
def test_ac1_4_system_message_schema_and_invocation_num_gating(
    role: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(guard, "detect_session_role", lambda _p: (role, "test"))

    # invocationNum=None (omitted) -> emits official systemMessage
    res_none = guard.handle_pre_invocation({})
    assert len(res_none.get("injectSteps", [])) == 1
    _extract_system_message(res_none["injectSteps"][0])

    # invocationNum=0 -> emits official systemMessage
    res_zero = guard.handle_pre_invocation({"invocationNum": 0})
    assert len(res_zero.get("injectSteps", [])) == 1
    _extract_system_message(res_zero["injectSteps"][0])

    # invocationNum > 0 -> role instruction suppressed (zero mid-turn spam)
    for inv_num in (1, 5):
        res_later = guard.handle_pre_invocation({"invocationNum": inv_num})
        assert res_later.get("injectSteps") == []


def test_ac1_4_worker_self_heat_sentinel_debounce_exhausted_and_green_reset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _isolate_heat_hooks_env: Dict[str, Path],
) -> None:
    assert callable(getattr(pre_invocation, "evaluate_self_heat_sentinel", None)), (
        "pre_invocation.evaluate_self_heat_sentinel must be defined"
    )
    stations_file = _isolate_heat_hooks_env["stations_file"]
    parent_cid = "orch-self-heat"
    worker_cid = "cid-worker-self-heat"
    artifact_dir = tmp_path / "worker_artifact"
    tp = _write_jsonl(
        tmp_path / "worker_heat.jsonl",
        [{"step_index": 1, "source": "MODEL", "input_tokens": 60_000, "cache_read_tokens": 40_000}],
    )
    _seed_station(
        stations_file,
        worker_cid,
        "CODER",
        parent_cid,
        status="IDLE",
        swarm_name="coder",
        transcript_path=str(tp),
    )

    def _invoke(inv_num: int, with_artifact: bool = True) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "conversationId": worker_cid,
            "transcriptPath": str(tp),
            "invocationNum": inv_num,
        }
        if with_artifact:
            payload["artifactDirectoryPath"] = str(artifact_dir)
        return guard.handle_pre_invocation(payload)

    # 1. GREEN (100k) -> zero heat notices
    assert _invoke(2).get("injectSteps") == []

    # 2. First YELLOW (175k) -> ONE systemMessage, NOT marked EXHAUSTED
    _write_jsonl(tp, [{"step_index": 2, "source": "MODEL", "input_tokens": 100_000, "cache_read_tokens": 75_000}])
    res_y1 = _invoke(3)
    assert len(res_y1.get("injectSteps", [])) == 1
    msg_y1 = _extract_system_message(res_y1["injectSteps"][0])
    assert "YELLOW" in msg_y1.upper()
    assert guard.StationStore(stations_file).load().get_stations()[worker_cid]["status"] != "EXHAUSTED"

    hook_state_path = artifact_dir / "scratch" / ".hook_state.json"
    assert hook_state_path.exists()
    state_y = json.loads(hook_state_path.read_text(encoding="utf-8"))
    assert state_y["conversations"][worker_cid]["lastNotifiedZone"] == "YELLOW"
    assert [p for p in hook_state_path.parent.iterdir() if p.name.endswith(".tmp")] == []

    # 3. Repeated YELLOW (210k) -> debounced (zero steps)
    _write_jsonl(tp, [{"step_index": 3, "source": "MODEL", "input_tokens": 120_000, "cache_read_tokens": 90_000}])
    assert _invoke(4).get("injectSteps") == []

    # 4. First RED (265k) -> ONE systemMessage + station marked EXHAUSTED
    _write_jsonl(tp, [{"step_index": 4, "source": "MODEL", "input_tokens": 165_000, "cache_read_tokens": 100_000}])
    res_r1 = _invoke(5)
    assert len(res_r1.get("injectSteps", [])) == 1
    msg_r1 = _extract_system_message(res_r1["injectSteps"][0])
    assert "RED" in msg_r1.upper()
    assert guard.StationStore(stations_file).load().get_stations()[worker_cid]["status"] == "EXHAUSTED"
    state_r = json.loads(hook_state_path.read_text(encoding="utf-8"))
    assert state_r["conversations"][worker_cid]["lastNotifiedZone"] == "RED"

    # 5. Repeated RED (290k) -> debounced (zero steps)
    _write_jsonl(tp, [{"step_index": 5, "source": "MODEL", "input_tokens": 190_000, "cache_read_tokens": 100_000}])
    assert _invoke(6).get("injectSteps") == []

    # 6. Return to GREEN (50k, e.g. post-/compact) -> clears debounce entry, emits nothing
    _write_jsonl(tp, [{"step_index": 6, "source": "MODEL", "input_tokens": 30_000, "cache_read_tokens": 20_000}])
    assert _invoke(7).get("injectSteps") == []
    state_g = json.loads(hook_state_path.read_text(encoding="utf-8"))
    assert worker_cid not in state_g.get("conversations", {})

    # 7. Re-entering YELLOW (165k) emits ONE fresh YELLOW notice again
    _write_jsonl(tp, [{"step_index": 7, "source": "MODEL", "input_tokens": 100_000, "cache_read_tokens": 65_000}])
    res_y2 = _invoke(8)
    assert len(res_y2.get("injectSteps", [])) == 1
    assert "YELLOW" in _extract_system_message(res_y2["injectSteps"][0]).upper()

    # 8. Fallback per-CID debounce file when artifactDirectoryPath is omitted
    fallback_cid = "cid-fallback-debounce"
    _seed_station(stations_file, fallback_cid, "CODER", parent_cid, swarm_name="coder", transcript_path=str(tp))
    res_fb1 = guard.handle_pre_invocation(
        {"conversationId": fallback_cid, "transcriptPath": str(tp), "invocationNum": 2}
    )
    assert len(res_fb1.get("injectSteps", [])) == 1
    res_fb2 = guard.handle_pre_invocation(
        {"conversationId": fallback_cid, "transcriptPath": str(tp), "invocationNum": 3}
    )
    assert res_fb2.get("injectSteps") == []
    scratch_dir = stations_file.parent / "scratch"
    assert any(p.name.startswith(".hook_state_") and p.name.endswith(".json") for p in scratch_dir.iterdir())


def test_ac1_4_orchestrator_self_heat_tiers_and_strictly_non_blocking(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(guard, "detect_session_role", lambda _p: ("ORCHESTRATOR", "test"))
    orch_cid = "orch-self-heat-cid"
    artifact_dir = tmp_path / "orch_artifact"
    tp = tmp_path / "orch.jsonl"

    def _invoke_orch(tokens: int, inv_num: int) -> Dict[str, Any]:
        _write_jsonl(tp, [{"step_index": inv_num, "source": "MODEL", "input_tokens": tokens, "cache_read_tokens": 0}])
        return guard.handle_pre_invocation(
            {
                "conversationId": orch_cid,
                "transcriptPath": str(tp),
                "artifactDirectoryPath": str(artifact_dir),
                "invocationNum": inv_num,
            }
        )

    # 200k is GREEN for Orchestrator (< 250k) -> silent
    res_green = _invoke_orch(200_000, 2)
    assert res_green.get("injectSteps") == []
    assert "terminationBehavior" not in res_green

    # 280k is YELLOW for Orchestrator -> ONE notice, non-blocking
    res_y1 = _invoke_orch(280_000, 3)
    assert len(res_y1.get("injectSteps", [])) == 1
    assert "YELLOW" in _extract_system_message(res_y1["injectSteps"][0]).upper()
    assert "terminationBehavior" not in res_y1
    assert _invoke_orch(310_000, 4).get("injectSteps") == []

    # 360k is RED for Orchestrator -> ONE /compact reminder, strictly non-blocking (NO terminationBehavior)
    res_r1 = _invoke_orch(360_000, 5)
    assert len(res_r1.get("injectSteps", [])) == 1
    msg_r1 = _extract_system_message(res_r1["injectSteps"][0])
    assert "/compact" in msg_r1.lower() or "RED" in msg_r1.upper()
    assert "terminationBehavior" not in res_r1
    assert _invoke_orch(400_000, 6).get("injectSteps") == []


# ============================================================================
# AC-1.5: post_message & send_message Bloated-Elephant Guard
# ============================================================================


def test_ac1_5_post_message_regex_boundaries_and_self_system_exclusions(
    tmp_path: Path,
    _isolate_heat_hooks_env: Dict[str, Path],
) -> None:
    stations_file = _isolate_heat_hooks_env["stations_file"]
    parent_cid = "orch-msg-regex"
    red_tp = _write_jsonl(
        tmp_path / "red_worker.jsonl",
        [{"step_index": 1, "source": "MODEL", "input_tokens": 200_000, "cache_read_tokens": 80_000}],
    )
    orch_red_tp = _write_jsonl(
        tmp_path / "red_orch.jsonl",
        [{"step_index": 1, "source": "MODEL", "input_tokens": 400_000, "cache_read_tokens": 0}],
    )

    _seed_station(stations_file, "cid-coder-red", "CODER", parent_cid, swarm_name="coder", transcript_path=str(red_tp))
    _seed_station(stations_file, "cid-coder-1-red", "CODER", parent_cid, swarm_name="coder-1", transcript_path=str(red_tp))
    _seed_station(stations_file, "cid-surgeon-red", "SURGEON", parent_cid, swarm_name="surgeon", transcript_path=str(red_tp))
    _seed_station(stations_file, "cid-examiner-red", "EXAMINER", parent_cid, swarm_name="examiner", transcript_path=str(red_tp))
    _seed_station(stations_file, parent_cid, "ORCHESTRATOR", "", swarm_name="orchestrator", transcript_path=str(orch_red_tp))

    # 1. Positive boundary controls: real @coder mentions MUST be denied when coder is RED
    for denied_text in ("@coder please fix", "Hey @coder, check this", "(@coder)"):
        res_deny = guard.handle_pre_tool(
            {
                "conversationId": parent_cid,
                "toolCall": {"name": "post_message", "args": {"text": denied_text}},
            }
        )
        assert res_deny.get("decision") == "deny", f"Expected RED deny for {denied_text!r}, got {res_deny}"

    # 2. Emails, scoped npm packages, system handles, and Goldfish targets must NOT block
    allowed_texts = [
        "Reach out to user@coder.dev for credentials",
        "Upgrade @coder/sdk and @surgeon/core packages",
        "@all status update for everyone",
        "@coordinator task completed",
        "@orchestrator ready for merge",
        "@examiner please review diff",
    ]
    for text in allowed_texts:
        res = guard.handle_pre_tool(
            {
                "conversationId": parent_cid,
                "toolCall": {"name": "post_message", "args": {"text": text}},
            }
        )
        assert res.get("decision") == "allow", f"Expected allow for {text!r}, got {res}"

    # 3. Self-mention by own swarmName or own role.lower() never self-blocks
    res_self_name = guard.handle_pre_tool(
        {
            "conversationId": "cid-coder-red",
            "toolCall": {"name": "post_message", "args": {"text": "@coder self checkpoint"}},
        }
    )
    assert res_self_name.get("decision") == "allow"

    res_self_role = guard.handle_pre_tool(
        {
            "conversationId": "cid-coder-1-red",
            "toolCall": {"name": "post_message", "args": {"text": "@coder finished shard 1"}},
        }
    )
    assert res_self_role.get("decision") == "allow"


def test_ac1_5_post_message_yellow_advisory_debounced_red_beats_yellow_and_replacement(
    tmp_path: Path,
    _isolate_heat_hooks_env: Dict[str, Path],
) -> None:
    stations_file = _isolate_heat_hooks_env["stations_file"]
    parent_cid = "orch-multi-handle"
    artifact_dir = tmp_path / "orch_msg_artifact"

    tp_surgeon = _write_jsonl(
        tmp_path / "surgeon.jsonl",
        [{"step_index": 1, "source": "MODEL", "input_tokens": 120_000, "cache_read_tokens": 60_000}],
    )
    tp_coder = _write_jsonl(
        tmp_path / "coder.jsonl",
        [{"step_index": 1, "source": "MODEL", "input_tokens": 170_000, "cache_read_tokens": 100_000}],
    )
    tp_researcher = _write_jsonl(
        tmp_path / "researcher.jsonl",
        [{"step_index": 1, "source": "MODEL", "input_tokens": 210_000, "cache_read_tokens": 100_000}],
    )

    _seed_station(stations_file, "cid-surgeon-y", "SURGEON", parent_cid, swarm_name="surgeon", transcript_path=str(tp_surgeon))
    _seed_station(stations_file, "cid-coder-r", "CODER", parent_cid, swarm_name="coder", transcript_path=str(tp_coder))
    _seed_station(stations_file, "cid-researcher-r", "RESEARCHER", parent_cid, swarm_name="researcher", transcript_path=str(tp_researcher))

    # 1. YELLOW target: advise ONCE on allow, do NOT mark EXHAUSTED, debounce 2nd call
    res_y1 = guard.handle_pre_tool(
        {
            "conversationId": parent_cid,
            "artifactDirectoryPath": str(artifact_dir),
            "toolCall": {"name": "post_message", "args": {"text": "@surgeon refactor helper"}},
        }
    )
    assert res_y1.get("decision") == "allow"
    assert "YELLOW" in res_y1.get("reason", "").upper()
    assert guard.StationStore(stations_file).load().get_stations()["cid-surgeon-y"]["status"] == "IDLE"

    res_y2 = guard.handle_pre_tool(
        {
            "conversationId": parent_cid,
            "artifactDirectoryPath": str(artifact_dir),
            "toolCall": {"name": "post_message", "args": {"text": "@surgeon second task"}},
        }
    )
    assert res_y2.get("decision") == "allow"
    assert not res_y2.get("reason"), f"Repeated YELLOW advisory must be debounced, got {res_y2}"

    # Return surgeon to GREEN -> clears messageWarnings so re-entry into YELLOW advises once again
    _write_jsonl(tp_surgeon, [{"step_index": 2, "source": "MODEL", "input_tokens": 40_000, "cache_read_tokens": 10_000}])
    res_g = guard.handle_pre_tool(
        {
            "conversationId": parent_cid,
            "artifactDirectoryPath": str(artifact_dir),
            "toolCall": {"name": "post_message", "args": {"text": "@surgeon fresh after compact"}},
        }
    )
    assert res_g.get("decision") == "allow" and not res_g.get("reason")

    _write_jsonl(tp_surgeon, [{"step_index": 3, "source": "MODEL", "input_tokens": 120_000, "cache_read_tokens": 60_000}])
    res_y3 = guard.handle_pre_tool(
        {
            "conversationId": parent_cid,
            "artifactDirectoryPath": str(artifact_dir),
            "toolCall": {"name": "post_message", "args": {"text": "@surgeon warm again"}},
        }
    )
    assert res_y3.get("decision") == "allow" and "YELLOW" in res_y3.get("reason", "").upper()

    # 2. Multi-handle: RED beats YELLOW and marks ALL RED targets EXHAUSTED (not YELLOW)
    res_multi = guard.handle_pre_tool(
        {
            "conversationId": parent_cid,
            "artifactDirectoryPath": str(artifact_dir),
            "toolCall": {"name": "post_message", "args": {"text": "@surgeon @coder @researcher coordinate"}},
        }
    )
    assert res_multi.get("decision") == "deny"
    reason_multi = res_multi.get("reason", "")
    assert "RED" in reason_multi.upper()
    assert "kill" in reason_multi.lower() or "swarm" in reason_multi.lower()

    st_after = guard.StationStore(stations_file).load().get_stations()
    assert st_after["cid-coder-r"]["status"] == "EXHAUSTED"
    assert st_after["cid-researcher-r"]["status"] == "EXHAUSTED"
    assert st_after["cid-surgeon-y"]["status"] == "IDLE"

    # 3. Active GREEN replacement preferred over old EXHAUSTED record with same swarmName
    tp_coder_fresh = _write_jsonl(
        tmp_path / "coder_fresh.jsonl",
        [{"step_index": 1, "source": "MODEL", "input_tokens": 10_000, "cache_read_tokens": 5_000}],
    )
    _seed_station(
        stations_file,
        "cid-coder-fresh",
        "CODER",
        parent_cid,
        status="IDLE",
        swarm_name="coder",
        transcript_path=str(tp_coder_fresh),
    )
    res_rep = guard.handle_pre_tool(
        {
            "conversationId": parent_cid,
            "artifactDirectoryPath": str(artifact_dir),
            "toolCall": {"name": "post_message", "args": {"text": "@coder implement new slice"}},
        }
    )
    assert res_rep.get("decision") == "allow"

    # 4. Stale-TTL RED record is ignored and does not block
    stale_parent = "orch-stale-msg"
    two_hours_ago = (datetime.now(timezone.utc) - timedelta(seconds=7200)).isoformat()
    _seed_station(
        stations_file,
        "cid-stale-coder",
        "CODER",
        stale_parent,
        status="IDLE",
        swarm_name="coder",
        transcript_path=str(tp_coder),
        registered_at=two_hours_ago,
        last_active_at=two_hours_ago,
    )
    res_stale = guard.handle_pre_tool(
        {
            "conversationId": stale_parent,
            "toolCall": {"name": "post_message", "args": {"text": "@coder ping stale"}},
        }
    )
    assert res_stale.get("decision") == "allow"


def test_ac1_5_peer_p2p_relay_gets_coordinator_rotation_guidance(
    tmp_path: Path,
    _isolate_heat_hooks_env: Dict[str, Path],
) -> None:
    stations_file = _isolate_heat_hooks_env["stations_file"]
    parent_cid = "orch-p2p-relay"
    tp_green = _write_jsonl(
        tmp_path / "seam_green.jsonl",
        [{"step_index": 1, "source": "MODEL", "input_tokens": 20_000, "cache_read_tokens": 5_000}],
    )
    tp_red = _write_jsonl(
        tmp_path / "coder_red_p2p.jsonl",
        [{"step_index": 1, "source": "MODEL", "input_tokens": 200_000, "cache_read_tokens": 80_000}],
    )
    _seed_station(stations_file, "cid-seam-peer", "SEAM_ARCHITECT", parent_cid, swarm_name="seam_architect", transcript_path=str(tp_green))
    _seed_station(stations_file, "cid-coder-peer", "CODER", parent_cid, swarm_name="coder", transcript_path=str(tp_red))

    res = guard.handle_pre_tool(
        {
            "conversationId": "cid-seam-peer",
            "toolCall": {"name": "post_message", "args": {"text": "@coder turn RED tests green"}},
        }
    )
    assert res.get("decision") == "deny"
    reason = res.get("reason", "")
    assert "@coordinator" in reason
    assert "@coder" in reason
    assert guard.StationStore(stations_file).load().get_stations()["cid-coder-peer"]["status"] == "EXHAUSTED"


def test_ac1_5_send_message_bloated_elephant_guard_and_dispatch_signature(
    tmp_path: Path,
    _isolate_heat_hooks_env: Dict[str, Path],
) -> None:
    # Verify optional payload parameter threaded into _dispatch_tool_specific_guard
    sig = inspect.signature(pre_tool._dispatch_tool_specific_guard)
    assert "payload" in sig.parameters, "_dispatch_tool_specific_guard must accept optional payload"

    stations_file = _isolate_heat_hooks_env["stations_file"]
    parent_cid = "orch-send-msg"
    artifact_dir = tmp_path / "send_msg_artifact"

    tp_red = _write_jsonl(tmp_path / "sm_red.jsonl", [{"input_tokens": 200_000, "cache_read_tokens": 80_000}])
    tp_yel = _write_jsonl(tmp_path / "sm_yel.jsonl", [{"input_tokens": 120_000, "cache_read_tokens": 60_000}])
    tp_grn = _write_jsonl(tmp_path / "sm_grn.jsonl", [{"input_tokens": 20_000, "cache_read_tokens": 20_000}])
    tp_orch = _write_jsonl(tmp_path / "sm_orch.jsonl", [{"input_tokens": 400_000, "cache_read_tokens": 0}])

    _seed_station(stations_file, "cid-sm-coder-red", "CODER", parent_cid, transcript_path=str(tp_red))
    _seed_station(stations_file, "cid-sm-surgeon-yel", "SURGEON", parent_cid, transcript_path=str(tp_yel))
    _seed_station(stations_file, "cid-sm-qa-grn", "QA_ENGINEER", parent_cid, transcript_path=str(tp_grn))
    _seed_station(stations_file, "cid-sm-examiner-red", "EXAMINER", parent_cid, transcript_path=str(tp_red))
    _seed_station(stations_file, "cid-sm-orch-red", "ORCHESTRATOR", "", transcript_path=str(tp_orch))

    # RED Elephant -> deny + mark EXHAUSTED
    res_red = guard.handle_pre_tool(
        {
            "conversationId": parent_cid,
            "artifactDirectoryPath": str(artifact_dir),
            "toolCall": {"name": "send_message", "args": {"Recipient": "cid-sm-coder-red", "Message": "Next slice"}},
        }
    )
    assert res_red.get("decision") == "deny"
    assert "RED" in res_red.get("reason", "").upper()
    assert guard.StationStore(stations_file).load().get_stations()["cid-sm-coder-red"]["status"] == "EXHAUSTED"

    # YELLOW Elephant -> allow once with advisory, then silent
    res_y1 = guard.handle_pre_tool(
        {
            "conversationId": parent_cid,
            "artifactDirectoryPath": str(artifact_dir),
            "toolCall": {"name": "send_message", "args": {"recipient": "cid-sm-surgeon-yel", "message": "Polish"}},
        }
    )
    assert res_y1.get("decision") == "allow" and "YELLOW" in res_y1.get("reason", "").upper()

    res_y2 = guard.handle_pre_tool(
        {
            "conversationId": parent_cid,
            "artifactDirectoryPath": str(artifact_dir),
            "toolCall": {"name": "send_message", "args": {"recipient": "cid-sm-surgeon-yel", "message": "Polish 2"}},
        }
    )
    assert res_y2.get("decision") == "allow" and not res_y2.get("reason")

    # GREEN Elephant, Goldfish, Orchestrator, and browser auxiliary -> allowed
    for target in ("cid-sm-qa-grn", "cid-sm-examiner-red", "cid-sm-orch-red", "browser"):
        res_ok = guard.handle_pre_tool(
            {
                "conversationId": parent_cid,
                "artifactDirectoryPath": str(artifact_dir),
                "toolCall": {"name": "send_message", "args": {"Recipient": target, "Message": "Ping"}},
            }
        )
        assert res_ok.get("decision") == "allow", f"Target {target!r} must be allowed, got {res_ok}"


# ============================================================================
# AC-1.6: BrigadeFSM Real-JSONL Heat, Facade Lazy Exports & Import Hygiene
# ============================================================================


def test_ac1_6_fsm_calculate_token_estimate_and_role_tiered_heat_zones(tmp_path: Path) -> None:
    # 1. Real JSONL file returns actual input_tokens + cache_read_tokens (NOT chars // 4)
    real_tp = _write_jsonl(
        tmp_path / "real_fsm.jsonl",
        [{"step_index": 1, "source": "MODEL", "input_tokens": 110_000, "cache_read_tokens": 60_000}],
    )
    assert fsm_module.BrigadeFSM.calculate_token_estimate(real_tp) == 170_000

    # 2. Directory sums token estimates across *.jsonl files
    log_dir = tmp_path / "fsm_logs"
    _write_jsonl(log_dir / "a.jsonl", [{"input_tokens": 60_000, "cache_read_tokens": 40_000}])
    _write_jsonl(log_dir / "b.jsonl", [{"input_tokens": 50_000, "cache_read_tokens": 30_000}])
    assert fsm_module.BrigadeFSM.calculate_token_estimate(log_dir) == 180_000

    # 3. Plain non-JSONL mock falls back to chars // 4; missing path returns 0
    plain_tp = tmp_path / "plain.txt"
    plain_tp.write_text("a" * 4000, encoding="utf-8")
    assert fsm_module.BrigadeFSM.calculate_token_estimate(plain_tp) == 1000
    assert fsm_module.BrigadeFSM.calculate_token_estimate(tmp_path / "missing.jsonl") == 0

    # 4. get_heat_zone & check_heat honor role-tiered half-open thresholds
    assert fsm_module.BrigadeFSM.get_heat_zone(149_999)[0] == ContextHeatZone.GREEN
    assert fsm_module.BrigadeFSM.get_heat_zone(150_000)[0] == ContextHeatZone.YELLOW
    assert fsm_module.BrigadeFSM.get_heat_zone(249_999)[0] == ContextHeatZone.YELLOW
    assert fsm_module.BrigadeFSM.get_heat_zone(250_000)[0] == ContextHeatZone.RED

    assert fsm_module.BrigadeFSM.get_heat_zone(249_999, role="ORCHESTRATOR")[0] == ContextHeatZone.GREEN
    assert fsm_module.BrigadeFSM.get_heat_zone(250_000, role="ORCHESTRATOR")[0] == ContextHeatZone.YELLOW
    assert fsm_module.BrigadeFSM.get_heat_zone(349_999, role="ORCHESTRATOR")[0] == ContextHeatZone.YELLOW
    assert fsm_module.BrigadeFSM.get_heat_zone(350_000, role="ORCHESTRATOR")[0] == ContextHeatZone.RED

    repo_dir = tmp_path / "fsm_repo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    fsm = fsm_module.BrigadeFSM(repo_dir)
    z_worker, t_worker, _ = fsm.check_heat(real_tp)
    z_orch, t_orch, _ = fsm.check_heat(real_tp, role="ORCHESTRATOR")
    assert (z_worker, t_worker) == (ContextHeatZone.YELLOW, 170_000)
    assert (z_orch, t_orch) == (ContextHeatZone.GREEN, 170_000)


def test_ac1_6_orchestrator_guard_lazy_exports_and_stdlib_import_hygiene() -> None:
    expected_lazy = {
        "HeatThresholds": "tools.brigade.guard.heat_policy",
        "DEFAULT_WORKER_YELLOW_THRESHOLD": "tools.brigade.guard.heat_policy",
        "DEFAULT_WORKER_RED_THRESHOLD": "tools.brigade.guard.heat_policy",
        "DEFAULT_ORCHESTRATOR_YELLOW_THRESHOLD": "tools.brigade.guard.heat_policy",
        "DEFAULT_ORCHESTRATOR_RED_THRESHOLD": "tools.brigade.guard.heat_policy",
        "resolve_heat_thresholds": "tools.brigade.guard.heat_policy",
        "classify_heat_zone": "tools.brigade.guard.heat_policy",
        "read_transcript_live_heat": "tools.brigade.guard.transcript_scanner",
        "_handle_message_heat_guard": "tools.brigade.guard.swarm_guard",
    }
    for attr, expected_mod in expected_lazy.items():
        assert guard._LAZY_SUBMODULE_ATTRS.get(attr) == expected_mod, (
            f"orchestrator_guard._LAZY_SUBMODULE_ATTRS[{attr!r}] must map to {expected_mod!r}"
        )
        assert getattr(guard, attr) is not None

    # Fresh subprocess must import ONLY stdlib + tools.brigade.guard.* (never tools.common.env at import time)
    probe = (
        "import json, sys; "
        "import tools.brigade.orchestrator_guard; "
        "import tools.brigade.guard.heat_policy; "
        "loaded = sorted(k for k in sys.modules if k.startswith(('tools.', 'yaml', 'tree_sitter', 'pytest'))); "
        "print(json.dumps(loaded))"
    )
    res = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    loaded = json.loads(res.stdout.strip())
    forbidden = [
        mod
        for mod in loaded
        if mod not in ("tools", "tools.brigade", "tools.brigade.orchestrator_guard")
        and not mod.startswith("tools.brigade.guard")
    ]
    assert forbidden == [], f"Non-guard / heavy modules loaded at import time: {forbidden}"
