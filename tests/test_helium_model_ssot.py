"""Hermetic RED/contract test suite for Slice 2 (#51, Parent Spec #49):
Replace Hydrogen execution models with canonical Antigravity Helium model IDs
(`gemini-helium-{low,medium,high,xhigh}`, NO `-4-` prefix) across SSOT,
effort/subagent helpers, dispatch/guard fallbacks, and skill/playbook docs.
"""

import json
from pathlib import Path
import sys
from typing import Dict

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.brigade import orchestrator_guard as guard
from tools.brigade import station_dispatch
from tools.brigade import tier_models
from tools.brigade import tier_ssot
from tools.brigade.guard import swarm_ssot


@pytest.fixture(autouse=True)
def _isolate_helium_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Dict[str, Path]:
    """Ensure 100% hermetic isolation: never mutate real ~/.edge or ~/.gemini."""
    edge_home = tmp_path / "edge_home"
    agy_dir = tmp_path / "antigravity"
    tier_file = tmp_path / "edge_tier.json"
    stations_file = agy_dir / "edge_active_stations.json"

    monkeypatch.setenv("EDGE_HOME", str(edge_home))
    monkeypatch.setenv("EDGE_ANTIGRAVITY_DIR", str(agy_dir))
    monkeypatch.setenv("EDGE_TIER_STATE_PATH", str(tier_file))
    monkeypatch.setenv("EDGE_ACTIVE_STATIONS_FILE", str(stations_file))
    monkeypatch.setattr(guard, "ACTIVE_STATIONS_FILE", stations_file)
    monkeypatch.delenv("EDGE_STATION_MODELS_PATH", raising=False)
    monkeypatch.delenv("EDGE_AFK", raising=False)
    monkeypatch.delenv("EDGE_AFK_MODE", raising=False)

    return {"tier_file": tier_file, "stations_file": stations_file}


# ============================================================================
# AC-2.1: Exact Pro & Ultra Helium Matrix in station_models.json & tier_models.py
# ============================================================================


def test_ac2_1_station_models_json_and_tier_models_helium_matrix() -> None:
    expected_pro = {
        "spec_writer": "gemini-4-neon-medium",
        "researcher": "gemini-helium-medium",
        "spec_critic": "gemini-4-neon-high",
        "seam_architect": "gemini-4-neon-high",
        "coder": "gemini-helium-medium",
        "surgeon": "gemini-helium-medium",
        "examiner": "gemini-4-neon-medium",
        "qa_engineer": "gemini-helium-medium",
    }
    expected_ultra = {
        "spec_writer": "gemini-4-neon-high",
        "researcher": "gemini-helium-high",
        "spec_critic": "claude-opus-5-5-high",
        "seam_architect": "gemini-4-neon-xhigh",
        "coder": "gemini-helium-high",
        "surgeon": "gemini-helium-high",
        "examiner": "gemini-4-neon-high",
        "qa_engineer": "gemini-helium-medium",
    }

    assert tier_models.PRO_STATION_MODELS == expected_pro
    assert tier_models.ULTRA_STATION_MODELS == expected_ultra

    assert "gemini-helium" in tier_models.EFFORT_CAPABLE_FAMILIES, (
        "EFFORT_CAPABLE_FAMILIES must include canonical 'gemini-helium'"
    )
    assert "gemini-4-hydrogen" in tier_models.EFFORT_CAPABLE_FAMILIES, (
        "EFFORT_CAPABLE_FAMILIES must retain legacy 'gemini-4-hydrogen' for user override compat"
    )
    assert "gemini-4-helium" not in tier_models.EFFORT_CAPABLE_FAMILIES

    ssot_path = REPO_ROOT / "tools" / "brigade" / "station_models.json"
    raw_ssot = ssot_path.read_text(encoding="utf-8")
    assert "gemini-4-helium" not in raw_ssot
    assert "gemini-4-hydrogen" not in raw_ssot

    ssot_data = json.loads(raw_ssot)
    for role, expected_model in expected_pro.items():
        assert ssot_data["tiers"]["pro"]["stations"][role]["model"] == expected_model, (
            f"station_models.json pro.{role}.model mismatch"
        )
    for role, expected_model in expected_ultra.items():
        assert ssot_data["tiers"]["ultra"]["stations"][role]["model"] == expected_model, (
            f"station_models.json ultra.{role}.model mismatch"
        )


# ============================================================================
# AC-2.2: Effort Normalization & Subagent Model Mapping (+ Legacy Compat)
# ============================================================================


def test_ac2_2_apply_effort_and_resolve_subagent_model_helium_and_legacy_compat() -> None:
    # Effort suffix application on bare and suffixed canonical Helium IDs
    assert tier_ssot.apply_effort_to_model("gemini-helium", "low") == "gemini-helium-low"
    assert tier_ssot.apply_effort_to_model("gemini-helium", "medium") == "gemini-helium-medium"
    assert tier_ssot.apply_effort_to_model("gemini-helium", "high") == "gemini-helium-high"
    assert tier_ssot.apply_effort_to_model("gemini-helium", "xhigh") == "gemini-helium-xhigh"
    assert tier_ssot.apply_effort_to_model("gemini-helium-medium", "high") == "gemini-helium-high"

    # Legacy Hydrogen effort compat preserved
    assert tier_ssot.apply_effort_to_model("gemini-4-hydrogen", "xhigh") == "gemini-4-hydrogen-xhigh"

    # Subagent Model enum mapping: all 4 Helium levels + display names -> "flash" (checked BEFORE high/xhigh)
    for helium_id in (
        "gemini-helium-low",
        "gemini-helium-medium",
        "gemini-helium-high",
        "gemini-helium-xhigh",
        "Gemini Helium (High)",
        "Gemini Helium (XHigh)",
    ):
        assert tier_ssot.resolve_subagent_model(helium_id) == "flash", (
            f"resolve_subagent_model({helium_id!r}) must return 'flash'"
        )

    assert tier_ssot.resolve_subagent_model("gemini-helium-lite") == "flash_lite"

    # Legacy Hydrogen subagent mapping preserved
    assert tier_ssot.resolve_subagent_model("gemini-4-hydrogen-high") == "flash"
    assert tier_ssot.resolve_subagent_model("gemini-4-hydrogen-xhigh") == "flash"
    assert tier_ssot.resolve_subagent_model("gemini-4-hydrogen-lite") == "flash_lite"


# ============================================================================
# AC-2.1 / AC-2.3: Dispatch, Swarm SSOT & PreInvocation Helium Fallbacks
# ============================================================================


def test_ac2_1_dispatch_swarm_ssot_and_pre_invocation_helium_defaults(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _isolate_helium_env: Dict[str, Path],
) -> None:
    tier_file = _isolate_helium_env["tier_file"]

    # 1. station_dispatch.resolve_default_station_model (known execution roles + unknown fallback)
    for role in ("researcher", "coder", "surgeon", "qa_engineer"):
        assert station_dispatch.resolve_default_station_model(role, tier="pro") == "gemini-helium-medium"
    for role in ("researcher", "coder", "surgeon"):
        assert station_dispatch.resolve_default_station_model(role, tier="ultra") == "gemini-helium-high"
    assert station_dispatch.resolve_default_station_model("qa_engineer", tier="ultra") == "gemini-helium-medium"
    assert station_dispatch.resolve_default_station_model("unregistered_worker", tier="pro") == "gemini-helium-medium"
    assert station_dispatch.resolve_default_station_model("unregistered_worker", tier="ultra") == "gemini-helium-high"

    # 2. swarm_ssot.resolve_swarm_default_model for Pro and Ultra tiers
    tier_file.write_text(
        json.dumps({"tier": "pro", "branch": "main", "overrides": {}, "updated_at": "2026-12-23T00:00:00+00:00"}),
        encoding="utf-8",
    )
    assert swarm_ssot.resolve_swarm_default_model("coder") == "gemini-helium-medium"
    assert swarm_ssot.resolve_swarm_default_model("unregistered_helper") == "gemini-helium-medium"

    tier_file.write_text(
        json.dumps({"tier": "ultra", "branch": "main", "overrides": {}, "updated_at": "2026-12-23T00:00:00+00:00"}),
        encoding="utf-8",
    )
    assert swarm_ssot.resolve_swarm_default_model("coder") == "gemini-helium-high"
    assert swarm_ssot.resolve_swarm_default_model("qa_engineer") == "gemini-helium-medium"
    assert swarm_ssot.resolve_swarm_default_model("unregistered_helper") == "gemini-helium-high"

    # 3. pre_invocation Orchestrator systemMessage uses Helium (zero gemini-4-hydrogen)
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(guard, "detect_session_role", lambda _p: ("ORCHESTRATOR", "test"))

    tier_file.write_text(
        json.dumps({"tier": "pro", "branch": "main", "overrides": {}, "updated_at": "2026-12-23T00:00:00+00:00"}),
        encoding="utf-8",
    )
    pro_msg = guard.handle_pre_invocation({"conversationId": "orch-pro-h", "cwd": str(repo_dir)})["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "gemini-helium-medium" in pro_msg
    assert "gemini-4-hydrogen" not in pro_msg
    assert "gemini-4-helium" not in pro_msg

    tier_file.write_text(
        json.dumps({"tier": "ultra", "branch": "main", "overrides": {}, "updated_at": "2026-12-23T00:00:00+00:00"}),
        encoding="utf-8",
    )
    ultra_msg = guard.handle_pre_invocation({"conversationId": "orch-ultra-h", "cwd": str(repo_dir)})["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "gemini-helium-high" in ultra_msg
    assert "gemini-helium-medium" in ultra_msg
    assert "gemini-4-hydrogen" not in ultra_msg
    assert "gemini-4-helium" not in ultra_msg


# ============================================================================
# AC-2.3: Zero `gemini-4-helium` Typos & Skill/Playbook Sync
# ============================================================================


def test_ac2_3_zero_gemini_4_helium_typos_and_docs_migrated_to_helium() -> None:
    # 1. Zero invalid 'gemini-4-helium' typos across tools/, skills/, rules/, agents/
    typo_hits = []
    for folder in ("tools", "skills", "rules", "agents"):
        root = REPO_ROOT / folder
        if not root.is_dir():
            continue
        for fpath in root.rglob("*"):
            if not fpath.is_file() or fpath.suffix.lower() not in (".py", ".json", ".md"):
                continue
            text = fpath.read_text(encoding="utf-8", errors="ignore")
            if "gemini-4-helium" in text.lower():
                typo_hits.append(str(fpath.relative_to(REPO_ROOT)))
    assert typo_hits == [], f"Invalid 'gemini-4-helium' typo found in: {typo_hits}"

    # 2. All 5 skill & playbook docs updated from Hydrogen -> Helium
    docs_to_sync = (
        "skills/edge-brigade/SKILL.md",
        "skills/edge-orchestrator/SKILL.md",
        "skills/edge-pro/SKILL.md",
        "skills/edge-ultra/SKILL.md",
        "rules/playbooks/swarm-vs-brigade.md",
    )
    for rel_path in docs_to_sync:
        content = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
        low = content.lower()
        assert "helium" in low, f"{rel_path} must reference Helium execution models"
        assert "gemini-4-hydrogen" not in low, f"{rel_path} still contains stale gemini-4-hydrogen"
        assert "hydrogen" not in low, f"{rel_path} still contains stale Hydrogen prose"
