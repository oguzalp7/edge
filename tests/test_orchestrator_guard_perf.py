"""Stdlib-only import hygiene and <50ms dispatch budget tests for orchestrator_guard."""

import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

from tools.brigade import orchestrator_guard as guard


def test_orchestrator_guard_imports_only_stdlib_in_fresh_subprocess() -> None:
    """Importing orchestrator_guard must load only stdlib and tools.brigade.guard.* modules."""
    repo_root = Path(__file__).resolve().parent.parent
    probe = (
        "import json, sys; "
        "import tools.brigade.orchestrator_guard; "
        "loaded = sorted(k for k in sys.modules if k.startswith(('tools.', 'yaml', 'tree_sitter', 'pytest'))); "
        "print(json.dumps(loaded))"
    )
    res = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=True,
    )
    loaded = json.loads(res.stdout.strip())
    forbidden = [
        mod for mod in loaded
        if mod != "tools"
        and mod != "tools.brigade"
        and mod != "tools.brigade.orchestrator_guard"
        and not mod.startswith("tools.brigade.guard")
    ]
    assert forbidden == [], f"Non-guard / heavy modules loaded at import time: {forbidden}"


def test_handle_pre_tool_and_pre_invocation_under_50ms(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Hot-path hook dispatch must finish within the 50ms latency budget."""
    monkeypatch.setattr(guard, "ACTIVE_STATIONS_FILE", tmp_path / "edge_active_stations.json")
    monkeypatch.delenv("EDGE_AFK", raising=False)
    monkeypatch.delenv("EDGE_AFK_MODE", raising=False)

    pre_tool_payload = {
        "conversationId": "perf-cid-1",
        "toolCall": {"name": "read_file", "args": {"Path": str(tmp_path / "src/app.ts")}},
    }
    pre_inv_payload = {
        "conversationId": "perf-cid-1",
        "userMessage": "Inspect the codebase",
    }

    t0 = time.perf_counter()
    tool_res = guard.handle_pre_tool(pre_tool_payload)
    tool_ms = (time.perf_counter() - t0) * 1000.0

    t1 = time.perf_counter()
    inv_res = guard.handle_pre_invocation(pre_inv_payload)
    inv_ms = (time.perf_counter() - t1) * 1000.0

    assert tool_res.get("decision") == "allow"
    assert isinstance(inv_res, dict)
    assert tool_ms < 50.0, f"handle_pre_tool took {tool_ms:.2f}ms (>= 50ms)"
    assert inv_ms < 50.0, f"handle_pre_invocation took {inv_ms:.2f}ms (>= 50ms)"


def test_swarm_anti_graveyard_and_ssot_preload_under_50ms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Slice 2 (#10): Swarm Anti-Graveyard deny + active-tier SSOT preload must stay <50ms with zero subprocesses."""
    from datetime import datetime, timedelta, timezone

    stations_file = tmp_path / "edge_active_stations.json"
    tier_file = tmp_path / "edge_tier.json"
    tier_file.write_text(
        json.dumps({"tier": "pro", "branch": "main", "overrides": {}, "updated_at": "2026-12-01T00:00:00+00:00"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(guard, "ACTIVE_STATIONS_FILE", stations_file)
    monkeypatch.setenv("EDGE_TIER_STATE_PATH", str(tier_file))
    monkeypatch.delenv("EDGE_AFK", raising=False)
    monkeypatch.delenv("EDGE_AFK_MODE", raising=False)

    now = datetime.now(timezone.utc)
    old_iso = (now - timedelta(seconds=7200)).isoformat()
    stations: dict[str, dict[str, object]] = {
        "cid-active-coder": {
            "conversationId": "cid-active-coder",
            "role": "CODER",
            "canonicalRole": "CODER",
            "parentConversationId": "perf-orch-1",
            "status": "IDLE",
            "swarmName": "coder",
            "registeredAt": now.isoformat(),
            "lastActiveAt": now.isoformat(),
            "tokenHeat": {"tokens": 8000, "heatZone": "GREEN"},
        }
    }
    for idx in range(20):
        stations[f"cid-bg-{idx}"] = {
            "conversationId": f"cid-bg-{idx}",
            "role": "RESEARCHER" if idx % 2 == 0 else "SURGEON",
            "canonicalRole": "RESEARCHER" if idx % 2 == 0 else "SURGEON",
            "parentConversationId": "other-orch" if idx < 10 else "perf-orch-1",
            "status": "TERMINATED" if idx < 15 else "IDLE",
            "registeredAt": old_iso,
            "lastActiveAt": old_iso,
            "tokenHeat": {"tokens": 5000, "heatZone": "GREEN"},
        }
    guard.StationStore(stations_file).save({"version": "1.0", "sessions": {}, "stations": stations})

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Swarm hook hot path must spawn zero subprocesses")),
    )

    deny_payload = {
        "conversationId": "perf-orch-1",
        "toolCall": {"name": "swarm", "args": {"action": "add", "name": "coder", "brief": "Duplicate coder"}},
    }
    t0 = time.perf_counter()
    deny_res = guard.handle_pre_tool(deny_payload)
    deny_ms = (time.perf_counter() - t0) * 1000.0

    allow_payload = {
        "conversationId": "perf-orch-1",
        "toolCall": {"name": "swarm", "args": {"action": "add", "name": "qa_engineer", "brief": "Run E2E QA"}},
    }
    t1 = time.perf_counter()
    allow_res = guard.handle_pre_tool(allow_payload)
    allow_ms = (time.perf_counter() - t1) * 1000.0

    assert deny_res.get("decision") == "deny"
    assert "@coder" in deny_res.get("reason", "")
    assert allow_res.get("decision") == "allow"
    assert allow_res.get("overwrite", {}).get("model") == "gemini-4-hydrogen-medium"
    assert deny_ms < 50.0, f"Swarm Anti-Graveyard deny path took {deny_ms:.2f}ms (>= 50ms)"
    assert allow_ms < 50.0, f"Swarm SSOT preload allow path took {allow_ms:.2f}ms (>= 50ms)"


def test_cli_guard_allow_and_deny_under_50ms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Slice 3 (#11): Role-scoped Brigade CLI guard allow & deny paths must stay <50ms with zero subprocesses."""
    monkeypatch.setattr(guard, "ACTIVE_STATIONS_FILE", tmp_path / "edge_active_stations.json")
    monkeypatch.setenv("EDGE_TIER_STATE_PATH", str(tmp_path / "edge_tier.json"))
    monkeypatch.delenv("EDGE_AFK", raising=False)
    monkeypatch.delenv("EDGE_AFK_MODE", raising=False)
    monkeypatch.setattr("tools.common.env.detect_os_mode", lambda: "linux")
    monkeypatch.setattr(guard, "detect_session_role", lambda _p: ("CODER", "test"))
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("CLI guard hot path must spawn zero subprocesses")),
    )

    deny_payload = {
        "conversationId": "perf-cli-coder",
        "toolCall": {
            "name": "run_command",
            "args": {
                "CommandLine": "wsl --cd /tmp/repo bash -lc 'pytest -q && python3 tools/brigade/cli.py finish-slice .'",
            },
        },
    }
    t0 = time.perf_counter()
    deny_res = guard.handle_pre_tool(deny_payload)
    deny_ms = (time.perf_counter() - t0) * 1000.0

    allow_payload = {
        "conversationId": "perf-cli-coder",
        "toolCall": {
            "name": "run_command",
            "args": {
                "CommandLine": 'git commit -m "docs: mention brigade finish-slice and brigade abort" && brigade advance .',
            },
        },
    }
    t1 = time.perf_counter()
    allow_res = guard.handle_pre_tool(allow_payload)
    allow_ms = (time.perf_counter() - t1) * 1000.0

    assert deny_res.get("decision") == "deny"
    assert "finish-slice" in deny_res.get("reason", "").lower()
    assert allow_res.get("decision") == "allow"
    assert deny_ms < 50.0, f"CLI guard deny path took {deny_ms:.2f}ms (>= 50ms)"
    assert allow_ms < 50.0, f"CLI guard allow path took {allow_ms:.2f}ms (>= 50ms)"
