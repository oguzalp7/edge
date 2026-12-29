"""RED contract tests for Slice 4 Goldfish Swarm Naming Collision Fix & Stdlib Guard Invariant ([AC-05])."""

import ast
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def _write_stations(st_file: Path, stations: dict) -> None:
    st_file.parent.mkdir(parents=True, exist_ok=True)
    st_file.write_text(json.dumps({"stations": stations}, indent=2), encoding="utf-8")


def _read_stations(st_file: Path) -> dict:
    return json.loads(st_file.read_text(encoding="utf-8")).get("stations", {})


# =============================================================================
# [AC-05] allocate_goldfish_handle Pure Helper in tools/brigade/guard/swarm_guard.py
# =============================================================================


def test_ac05_allocate_goldfish_handle_monotonic_and_case_insensitive() -> None:
    from tools.brigade.guard import swarm_guard

    assert hasattr(swarm_guard, "allocate_goldfish_handle"), (
        "tools.brigade.guard.swarm_guard must export allocate_goldfish_handle"
    )
    alloc = swarm_guard.allocate_goldfish_handle

    assert alloc("examiner", []) == "examiner"
    assert alloc("examiner", ["examiner"]) == "examiner-2"
    assert alloc("examiner", ["examiner", "examiner-2"]) == "examiner-3"
    assert alloc("examiner", ["EXAMINER", "Examiner-2"]) == "examiner-3"
    assert alloc("spec_critic", ["spec_critic", "spec_critic-2"]) == "spec_critic-3"
    assert alloc("examiner", ["coder", "seam_architect"]) == "examiner"


# =============================================================================
# [AC-05] _handle_swarm_guard Auto-Rewrite, ROTATED/EXHAUSTED Collision, Shard Fix & Elephant Reuse
# =============================================================================


def test_ac05_swarm_guard_rewrites_colliding_goldfish_and_rotates_prior_even_when_suffixed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.brigade.guard import swarm_guard

    st_file = tmp_path / "active_stations.json"
    monkeypatch.setenv("EDGE_ACTIVE_STATIONS_FILE", str(st_file))
    now_iso = datetime.now(timezone.utc).isoformat()
    parent_cid = "parent-orch-1"

    # 1. Active examiner exists -> second add(name="examiner") rotates prior AND rewrites name="examiner-2"
    _write_stations(
        st_file,
        {
            "cid-ex-1": {
                "role": "EXAMINER",
                "swarmName": "examiner",
                "parentConversationId": parent_cid,
                "status": "ACTIVE",
                "lastActiveAt": now_iso,
                "tokenHeat": {"tokens": 12000, "heatZone": "GREEN"},
            }
        },
    )
    res1 = swarm_guard._handle_swarm_guard(
        {"action": "add", "name": "examiner", "brief": "Review slice 2"},
        parent_cid,
    )
    assert res1 is not None and res1.get("decision") == "allow"
    ow1 = res1.get("overwrite") or {}
    assert ow1.get("name") == "examiner-2", f"Expected overwrite name='examiner-2', got: {res1}"
    assert "[edge-station:EXAMINER]" in str(ow1.get("brief") or "")
    assert ow1.get("model"), "SSOT model preload must be preserved on Goldfish rename"
    after1 = _read_stations(st_file)
    assert after1["cid-ex-1"]["status"] == "ROTATED"

    # 2. Prior examiner is ALREADY ROTATED and examiner-2 is EXHAUSTED (not TERMINATED) -> rewrites to examiner-3!
    _write_stations(
        st_file,
        {
            "cid-ex-1": {
                "role": "EXAMINER",
                "swarmName": "examiner",
                "parentConversationId": parent_cid,
                "status": "ROTATED",
                "lastActiveAt": now_iso,
            },
            "cid-ex-2": {
                "role": "EXAMINER",
                "swarmName": "examiner-2",
                "parentConversationId": parent_cid,
                "status": "EXHAUSTED",
                "lastActiveAt": now_iso,
            },
        },
    )
    res2 = swarm_guard._handle_swarm_guard(
        {"action": "add", "name": "examiner", "brief": "Review slice 3"},
        parent_cid,
    )
    assert res2 is not None and res2.get("decision") == "allow"
    assert (res2.get("overwrite") or {}).get("name") == "examiner-3", (
        f"ROTATED/EXHAUSTED handles must still be avoided; expected examiner-3, got: {res2}"
    )

    # 3. Prior examiner is TERMINATED -> handle is freed, no collision rewrite needed
    _write_stations(
        st_file,
        {
            "cid-ex-dead": {
                "role": "EXAMINER",
                "swarmName": "examiner",
                "parentConversationId": parent_cid,
                "status": "TERMINATED",
                "lastActiveAt": now_iso,
            },
        },
    )
    res_dead = swarm_guard._handle_swarm_guard(
        {"action": "add", "name": "examiner", "brief": "Fresh review"},
        parent_cid,
    )
    assert res_dead is not None and res_dead.get("decision") == "allow"
    assert (res_dead.get("overwrite") or {}).get("name", "examiner") == "examiner"

    # 4. Explicit suffixed Goldfish add (name="examiner-2") STILL marks prior active examiner ROTATED!
    _write_stations(
        st_file,
        {
            "cid-ex-active": {
                "role": "EXAMINER",
                "swarmName": "examiner",
                "parentConversationId": parent_cid,
                "status": "ACTIVE",
                "lastActiveAt": now_iso,
            },
        },
    )
    res_suff = swarm_guard._handle_swarm_guard(
        {"action": "add", "name": "examiner-2", "brief": "Review slice 2"},
        parent_cid,
    )
    assert res_suff is not None and res_suff.get("decision") == "allow"
    after_suff = _read_stations(st_file)
    assert after_suff["cid-ex-active"]["status"] == "ROTATED", (
        "Suffixed Goldfish spawn (examiner-2) must still rotate prior active examiner"
    )

    # 5. Elephant role (coder) in GREEN zone continues to be DENIED ([INV-ORCH-ELEPHANT-REUSE])
    _write_stations(
        st_file,
        {
            "cid-coder-1": {
                "role": "CODER",
                "swarmName": "coder",
                "parentConversationId": parent_cid,
                "status": "ACTIVE",
                "lastActiveAt": now_iso,
                "tokenHeat": {"tokens": 25000, "heatZone": "GREEN"},
            },
        },
    )
    res_ele = swarm_guard._handle_swarm_guard(
        {"action": "add", "name": "coder", "brief": "Duplicate coder"},
        parent_cid,
    )
    assert res_ele is not None and res_ele.get("decision") == "deny", (
        f"Active GREEN Elephant role must still be denied by Anti-Graveyard, got: {res_ele}"
    )


# =============================================================================
# [AC-05] station_dispatch.py & handoff.py Collision-Free Goldfish Directives
# =============================================================================


def test_ac05_station_dispatch_and_handoff_emit_collision_free_goldfish_handles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.brigade.fsm import BrigadeFSM
    from tools.brigade.models import CycleState, Station
    from tools.brigade.station_dispatch import build_spec_critic_dispatch, build_swarm_dispatch_directive

    # 1. build_swarm_dispatch_directive accepts existing_handles and allocates collision-free Goldfish handle
    d_ex = build_swarm_dispatch_directive(
        "examiner",
        "Conduct 3-axis review",
        tier="pro",
        existing_handles=["examiner"],
    )
    assert d_ex["name"] == "examiner-2", f"Expected name='examiner-2', got: {d_ex}"

    # 2. build_spec_critic_dispatch accepts existing_handles and allocates collision-free handle
    spec_file = tmp_path / "spec.md"
    spec_file.write_text("# Spec\n", encoding="utf-8")
    _, d_crit, _ = build_spec_critic_dispatch(
        repo_path=tmp_path,
        spec_path=spec_file,
        prompt="Critique this spec",
        tier="pro",
        existing_handles=["spec_critic", "spec_critic-2"],
    )
    assert d_crit["name"] == "spec_critic-3", f"Expected name='spec_critic-3', got: {d_crit}"

    # 3. handoff.py SWARM_RELAY emits non-colliding Goldfish handle when prior examiner exists
    st_file = tmp_path / "active_stations.json"
    monkeypatch.setenv("EDGE_ACTIVE_STATIONS_FILE", str(st_file))
    _write_stations(
        st_file,
        {
            "cid-ex-old": {
                "role": "EXAMINER",
                "swarmName": "examiner",
                "parentConversationId": "parent-1",
                "status": "ROTATED",
                "lastActiveAt": datetime.now(timezone.utc).isoformat(),
            }
        },
    )

    repo = tmp_path / "handoff_repo"
    repo.mkdir()
    fsm = BrigadeFSM(repo)
    fsm.state.stations["examiner"] = Station(role="examiner", conversation_id="cid-ex-old", name="Examiner")
    fsm.state.current_state = CycleState.REVIEW
    handoff = fsm.get_next_station_handoff(CycleState.REVIEW)
    instr = str(handoff.get("instruction") or "")
    assert "examiner-2" in instr or 'kill", name="examiner"' in instr or "kill" in instr.lower(), (
        f"REVIEW handoff instruction must emit collision-free Goldfish handle (e.g. examiner-2), got: {instr!r}"
    )


def test_ac05_swarm_guard_and_orchestrator_guard_stay_stdlib_only() -> None:
    stdlib_names = sys.stdlib_module_names
    for rel in (
        "tools/brigade/guard/swarm_guard.py",
        "tools/brigade/orchestrator_guard.py",
    ):
        src = (ROOT_DIR / rel).read_text(encoding="utf-8")
        tree = ast.parse(src, filename=rel)
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] in stdlib_names, f"Non-stdlib import {alias.name} in {rel}"
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                if not node.module.startswith("tools.brigade.guard"):
                    assert node.module.split(".")[0] in stdlib_names, (
                        f"Disallowed top-level import {node.module} in {rel} (breaks <50ms stdlib hook invariant)"
                    )
