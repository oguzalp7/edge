"""
Hermetic test suite for Edge Brigade Tier Switcher and Skills (TICK-FEAT-TIER-SWITCH-SKILLS).
Validates:
- TierState dataclass serialization / deserialization roundtrip
- Model matrices (PRO_STATION_MODELS, ULTRA_STATION_MODELS)
- State discovery with branch fallback (main -> pro, ultra -> ultra)
- Clean working tree validation and branch switching (main <-> ultra)
- Rejection of dirty tracked files outside .edge/
- Tolerance of .edge/ internal changes and untracked files
- Invalid tier rejection
- Markdown card formatting
- CLI integration (tools/brigade/tier.py and tools/brigade/cli.py tier)
- Skill definitions (skills/edge-pro/SKILL.md, skills/edge-ultra/SKILL.md)
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

# Soft import to allow clean RED test discovery before Coder implements the module
try:
    import tools.brigade.tier as tier
    from tools.brigade.tier import (
        EFFORT_CAPABLE_FAMILIES,
        PRO_BRANCH,
        PRO_STATION_MODELS,
        PRO_TRANSPORT,
        STATION_DESCRIPTIONS,
        ULTRA_BRANCH,
        ULTRA_STATION_MODELS,
        ULTRA_TRANSPORT,
        VALID_TIERS,
        TierState,
        format_tier_card,
        get_tier_state_path,
        get_tier_status,
        switch_tier,
    )
except ImportError:
    tier = None

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def hermetic_env(tmp_path, monkeypatch):
    """
    Ensures zero mutation of the operator's live ~/.gemini/antigravity/edge_tier.json
    by forcing EDGE_TIER_STATE_PATH to point inside tmp_path.
    """
    sandbox_state = tmp_path / "sandbox_edge_tier.json"
    monkeypatch.setenv("EDGE_TIER_STATE_PATH", str(sandbox_state))
    return sandbox_state


def create_mock_git_repo(path: Path, branch: str = "main") -> Path:
    """Initializes a hermetic git repository with an initial commit on the given branch."""
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=str(path), check=True, capture_output=True, text=True)
    subprocess.run(
        ["git", "config", "user.email", "brigade-test@example.com"],
        cwd=str(path),
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Brigade Test"],
        cwd=str(path),
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(["git", "checkout", "-b", branch], cwd=str(path), check=True, capture_output=True, text=True)
    readme = path / "README.md"
    readme.write_text("# Mock Repository\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=str(path), check=True, capture_output=True, text=True)
    subprocess.run(["git", "commit", "-m", "Initial commit"], cwd=str(path), check=True, capture_output=True, text=True)
    return path


def get_current_branch(repo_path: Path) -> str:
    """Helper to inspect current branch via git rev-parse."""
    res = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=str(repo_path),
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


# =========================================================================
# 1. Constants & Model Matrices Contract
# =========================================================================


def test_station_model_matrices_and_constants():
    """Validates Neon/Hydrogen model allocation matrices and EFFORT_CAPABLE_FAMILIES for all 8 canonical station roles."""
    assert tier is not None, "tools.brigade.tier module must be implemented"

    canonical_roles = {
        "spec_writer",
        "researcher",
        "spec_critic",
        "seam_architect",
        "coder",
        "surgeon",
        "examiner",
        "qa_engineer",
    }

    assert set(PRO_STATION_MODELS.keys()) == canonical_roles
    assert set(ULTRA_STATION_MODELS.keys()) == canonical_roles
    assert set(STATION_DESCRIPTIONS.keys()) == canonical_roles

    # EFFORT_CAPABLE_FAMILIES: Neon & Helium included (legacy Hydrogen retained for compat), retired 3.8-flash & standalone 4-argon excluded
    assert "gemini-4-neon" in EFFORT_CAPABLE_FAMILIES
    assert "gemini-helium" in EFFORT_CAPABLE_FAMILIES
    assert "gemini-4-hydrogen" in EFFORT_CAPABLE_FAMILIES
    assert "gemini-4-carbon" in EFFORT_CAPABLE_FAMILIES
    assert "claude-opus-5-5" in EFFORT_CAPABLE_FAMILIES
    assert "claude-sonnet-5-5" in EFFORT_CAPABLE_FAMILIES
    assert "gemini-3.8-flash" not in EFFORT_CAPABLE_FAMILIES
    assert "gemini-4-argon" not in EFFORT_CAPABLE_FAMILIES

    # Pro models verification (Neon for thinking + critic, Helium for execution)
    expected_pro = {
        "spec_writer": "gemini-4-neon-medium",
        "seam_architect": "gemini-4-neon-high",
        "examiner": "gemini-4-neon-medium",
        "spec_critic": "gemini-4-neon-high",
        "coder": "gemini-helium-medium",
        "surgeon": "gemini-helium-medium",
        "researcher": "gemini-helium-medium",
        "qa_engineer": "gemini-helium-medium",
    }
    assert PRO_STATION_MODELS == expected_pro

    # Ultra models verification (Neon for thinking, Opus for critic, Helium for execution)
    expected_ultra = {
        "spec_writer": "gemini-4-neon-high",
        "seam_architect": "gemini-4-neon-xhigh",
        "examiner": "gemini-4-neon-high",
        "spec_critic": "claude-opus-5-5-high",
        "coder": "gemini-helium-high",
        "surgeon": "gemini-helium-high",
        "researcher": "gemini-helium-high",
        "qa_engineer": "gemini-helium-medium",
    }
    assert ULTRA_STATION_MODELS == expected_ultra

    # Zero retired model identifiers in hardcoded matrices
    for model_id in (*PRO_STATION_MODELS.values(), *ULTRA_STATION_MODELS.values()):
        assert "gemini-3.8-flash" not in model_id
        assert "gemini-4-argon" not in model_id

    # Invariant constants (Slice 2 #10: unified Swarm transport for both Pro & Ultra)
    assert PRO_BRANCH == "main"
    assert ULTRA_BRANCH == "ultra"
    assert PRO_TRANSPORT == "swarm"
    assert ULTRA_TRANSPORT == "swarm"
    assert tier.default_transport("pro") == "swarm"
    assert tier.default_transport("ultra") == "swarm"
    assert VALID_TIERS == ("pro", "ultra")


# =========================================================================
# 2. TierState Dataclass Serialization Roundtrip & Persisted Schema
# =========================================================================


def test_tier_state_serialization_roundtrip():
    """Validates to_dict/from_dict roundtrip and minimal to_persisted_dict schema."""
    import inspect

    assert tier is not None, "tools.brigade.tier module must be implemented"

    state = TierState(
        tier="ultra",
        branch="ultra",
        transport="swarm",
        station_models=dict(ULTRA_STATION_MODELS),
        updated_at="2026-11-12T23:45:00+00:00",
    )

    d = state.to_dict()
    assert d["tier"] == "ultra"
    assert d["branch"] == "ultra"
    assert d["transport"] == "swarm"
    assert d["station_models"]["spec_critic"] == "claude-opus-5-5-high"
    assert d["updated_at"] == "2026-11-12T23:45:00+00:00"

    restored = TierState.from_dict(d)
    assert restored.tier == state.tier
    assert restored.branch == state.branch
    assert restored.transport == state.transport
    assert restored.station_models == state.station_models
    assert restored.updated_at == state.updated_at

    # Slice 1 Live Sync contract: TierState carries per-tier overrides and to_persisted_dict()
    assert "overrides" in inspect.signature(TierState).parameters, (
        "TierState must support per-tier overrides: Dict[str, Dict[str, str]]"
    )
    assert hasattr(state, "to_persisted_dict") and callable(state.to_persisted_dict), (
        "TierState must define to_persisted_dict() returning {tier, branch, overrides, updated_at}"
    )

    state_with_overrides = TierState(
        tier="ultra",
        branch="main",
        transport="swarm",
        station_models=dict(ULTRA_STATION_MODELS),
        updated_at="2026-11-12T23:45:00+00:00",
        overrides={"ultra": {"coder": "gemini-4-neon-high"}},
    )
    persisted = state_with_overrides.to_persisted_dict()
    assert set(persisted.keys()) == {"tier", "branch", "overrides", "updated_at"}
    assert "station_models" not in persisted
    assert "transport" not in persisted
    assert persisted["tier"] == "ultra"
    assert persisted["branch"] == "main"
    assert persisted["overrides"] == {"ultra": {"coder": "gemini-4-neon-high"}}
    assert persisted["updated_at"] == "2026-11-12T23:45:00+00:00"


def test_tier_state_from_dict_defaults():
    """Validates from_dict backward compatibility with missing or sparse fields."""
    assert tier is not None, "tools.brigade.tier module must be implemented"

    sparse = {"tier": "pro"}
    state = TierState.from_dict(sparse)
    assert state.tier == "pro"
    assert state.branch == "main"
    assert state.transport == PRO_TRANSPORT
    assert state.station_models == PRO_STATION_MODELS
    assert state.updated_at != ""
    assert getattr(state, "overrides", None) == {}


# =========================================================================
# 3. State Path Resolver & Hermetic Environment Invariant
# =========================================================================


def test_get_tier_state_path_respects_env_override(tmp_path, monkeypatch):
    """Validates get_tier_state_path honors EDGE_TIER_STATE_PATH and delegates to get_antigravity_data_dir()."""
    import tools.common.env as common_env

    assert tier is not None, "tools.brigade.tier module must be implemented"

    # 1. Explicit EDGE_TIER_STATE_PATH always wins
    custom_path = tmp_path / "custom" / "tier.json"
    monkeypatch.setenv("EDGE_TIER_STATE_PATH", str(custom_path))
    assert get_tier_state_path() == custom_path

    # 2. Without EDGE_TIER_STATE_PATH, delegates to tools.common.env.get_antigravity_data_dir()
    monkeypatch.delenv("EDGE_TIER_STATE_PATH", raising=False)
    shared_agy_dir = tmp_path / "shared_antigravity_data"
    monkeypatch.setenv("EDGE_ANTIGRAVITY_DIR", str(shared_agy_dir))
    assert get_tier_state_path() == shared_agy_dir / "edge_tier.json"

    # 3. Unset overrides match tools.common.env.get_antigravity_data_dir() / "edge_tier.json"
    monkeypatch.delenv("EDGE_ANTIGRAVITY_DIR", raising=False)
    assert get_tier_state_path() == common_env.get_antigravity_data_dir() / "edge_tier.json"


# =========================================================================
# 4. State Status Discovery & Fallback
# =========================================================================


def test_get_tier_status_fallback_to_main_branch(tmp_path):
    """Validates that a fresh repository on 'main' branch without state file resolves to Pro tier."""
    assert tier is not None, "tools.brigade.tier module must be implemented"

    repo = create_mock_git_repo(tmp_path / "repo_main", branch="main")
    state_file = tmp_path / "non_existent_tier.json"

    state = get_tier_status(repo, state_path=state_file)
    assert state.tier == "pro"
    assert state.branch == "main"
    assert state.transport == "swarm"
    assert state.station_models == PRO_STATION_MODELS


def test_get_tier_status_fallback_to_ultra_branch(tmp_path):
    """Validates that a repository on 'ultra' branch without state file resolves to Ultra tier."""
    assert tier is not None, "tools.brigade.tier module must be implemented"

    repo = create_mock_git_repo(tmp_path / "repo_ultra", branch="ultra")
    state_file = tmp_path / "non_existent_tier.json"

    state = get_tier_status(repo, state_path=state_file)
    assert state.tier == "ultra"
    assert state.branch == "ultra"
    assert state.transport == "swarm"
    assert state.station_models == ULTRA_STATION_MODELS


def test_get_tier_status_reads_persisted_file(tmp_path):
    """Validates reading from a persisted minimal edge_tier.json and merging live SSOT models."""
    assert tier is not None, "tools.brigade.tier module must be implemented"

    repo = create_mock_git_repo(tmp_path / "repo_test", branch="main")
    state_file = tmp_path / "persisted_tier.json"

    persisted_payload = {
        "tier": "ultra",
        "branch": "ultra",
        "overrides": {},
        "updated_at": "2026-11-12T12:00:00+00:00",
    }
    state_file.write_text(json.dumps(persisted_payload, indent=2), encoding="utf-8")

    loaded = get_tier_status(repo, state_path=state_file)
    assert loaded.tier == "ultra"
    assert loaded.branch == "ultra"
    assert loaded.transport == ULTRA_TRANSPORT
    assert loaded.station_models["spec_critic"] == "claude-opus-5-5-high"
    assert loaded.station_models["seam_architect"] == "gemini-4-neon-xhigh"
    assert loaded.station_models["spec_writer"] == "gemini-4-neon-high"
    assert loaded.station_models["coder"] == "gemini-helium-high"


# =========================================================================
# 5. Core Tier Switching Engine
# =========================================================================


def test_switch_tier_to_ultra_creates_branch_and_updates_state(tmp_path):
    """Validates branchless default (checkout=False) and opt-in legacy checkout (checkout=True) for Ultra."""
    assert tier is not None, "tools.brigade.tier module must be implemented"
    import inspect

    sig = inspect.signature(switch_tier)
    assert "checkout" in sig.parameters, "switch_tier must accept checkout: bool = False"
    assert sig.parameters["checkout"].default is False

    # 1. Default branchless mode (checkout=False): preserves active branch 'main'
    repo = create_mock_git_repo(tmp_path / "repo_switch", branch="main")
    state_file = tmp_path / "edge_tier.json"

    ok, card, state = switch_tier(repo, "ultra", state_path=state_file)

    assert ok is True
    assert "Edge Execution Tier: ULTRA" in card
    assert state.tier == "ultra"
    assert state.branch == "main"
    assert state.transport == "swarm"
    assert state.station_models == ULTRA_STATION_MODELS
    assert get_current_branch(repo) == "main"

    assert state_file.is_file()
    disk_data = json.loads(state_file.read_text(encoding="utf-8"))
    assert set(disk_data.keys()) == {"tier", "branch", "overrides", "updated_at"}
    assert disk_data["tier"] == "ultra"
    assert disk_data["branch"] == "main"
    assert disk_data["overrides"] == {}
    assert "station_models" not in disk_data
    assert "transport" not in disk_data

    # 2. Opt-in legacy checkout=True: creates and checks out 'ultra' branch
    repo_legacy = create_mock_git_repo(tmp_path / "repo_switch_legacy", branch="main")
    state_file_legacy = tmp_path / "edge_tier_legacy.json"
    ok_leg, _, state_leg = switch_tier(repo_legacy, "ultra", state_path=state_file_legacy, checkout=True)
    assert ok_leg is True
    assert state_leg.tier == "ultra"
    assert state_leg.branch == "ultra"
    assert get_current_branch(repo_legacy) == "ultra"


def test_switch_tier_to_pro_switches_to_main_and_updates_state(tmp_path):
    """Validates branchless Pro switch and opt-in checkout=True back to main."""
    assert tier is not None, "tools.brigade.tier module must be implemented"
    import inspect

    sig = inspect.signature(switch_tier)
    assert "checkout" in sig.parameters, "switch_tier must accept checkout: bool = False"

    # 1. Default branchless mode preserves current feature branch
    repo = create_mock_git_repo(tmp_path / "repo_switch_back", branch="feat/my-work")
    state_file = tmp_path / "edge_tier.json"

    ok1, _, _ = switch_tier(repo, "ultra", state_path=state_file)
    assert ok1 is True
    assert get_current_branch(repo) == "feat/my-work"

    ok2, card, state = switch_tier(repo, "pro", state_path=state_file)
    assert ok2 is True
    assert "Edge Execution Tier: PRO" in card
    assert state.tier == "pro"
    assert state.branch == "feat/my-work"
    assert state.transport == "swarm"
    assert state.station_models == PRO_STATION_MODELS
    assert get_current_branch(repo) == "feat/my-work"

    disk_data = json.loads(state_file.read_text(encoding="utf-8"))
    assert set(disk_data.keys()) == {"tier", "branch", "overrides", "updated_at"}
    assert disk_data["tier"] == "pro"
    assert disk_data["branch"] == "feat/my-work"
    assert "station_models" not in disk_data
    assert "transport" not in disk_data

    # 2. Opt-in checkout=True switches ultra -> main
    repo_leg = create_mock_git_repo(tmp_path / "repo_switch_back_legacy", branch="main")
    state_leg = tmp_path / "edge_tier_back_legacy.json"
    ok_u, _, _ = switch_tier(repo_leg, "ultra", state_path=state_leg, checkout=True)
    assert ok_u is True
    assert get_current_branch(repo_leg) == "ultra"

    ok_p, _, state_p = switch_tier(repo_leg, "pro", state_path=state_leg, checkout=True)
    assert ok_p is True
    assert state_p.tier == "pro"
    assert state_p.branch == "main"
    assert get_current_branch(repo_leg) == "main"


def test_switch_tier_blocked_by_dirty_tracked_files(tmp_path):
    """
    Branchless mode (checkout=False) succeeds even with dirty tracked files and NEVER calls git checkout;
    explicit checkout=True still enforces Clean Working Tree Invariant.
    """
    assert tier is not None, "tools.brigade.tier module must be implemented"
    import inspect
    from unittest.mock import patch

    sig = inspect.signature(switch_tier)
    assert "checkout" in sig.parameters, "switch_tier must accept checkout: bool = False"

    repo = create_mock_git_repo(tmp_path / "repo_dirty", branch="main")
    state_file = tmp_path / "edge_tier.json"

    readme = repo / "README.md"
    readme.write_text("# Mock Repository - Modified!\n", encoding="utf-8")

    # 1. Default branchless mode: succeeds on dirty working tree without calling git checkout
    with patch.object(tier, "_checkout_git_branch", side_effect=AssertionError("git checkout must not be called")) as _:
        ok_bl, _, state_bl = switch_tier(repo, "ultra", state_path=state_file)
    assert ok_bl is True
    assert state_bl.tier == "ultra"
    assert get_current_branch(repo) == "main"

    # 2. Explicit checkout=True: blocked by dirty tracked file
    state_file_leg = tmp_path / "edge_tier_dirty_leg.json"
    ok, err_msg, _ = switch_tier(repo, "ultra", state_path=state_file_leg, checkout=True)
    assert ok is False
    assert "README.md" in err_msg or "uncommitted tracked changes" in err_msg.lower()
    assert get_current_branch(repo) == "main"
    assert not state_file_leg.is_file()


def test_switch_tier_allows_dirty_edge_and_untracked_files(tmp_path):
    """
    Dirty Tolerance Invariant:
    Modifications inside .edge/ and untracked files (??) succeed in both branchless and checkout=True modes.
    """
    assert tier is not None, "tools.brigade.tier module must be implemented"
    import inspect

    sig = inspect.signature(switch_tier)
    assert "checkout" in sig.parameters, "switch_tier must accept checkout: bool = False"

    repo = create_mock_git_repo(tmp_path / "repo_edge_dirty", branch="main")
    state_file = tmp_path / "edge_tier.json"

    edge_dir = repo / ".edge"
    edge_dir.mkdir(parents=True, exist_ok=True)
    brigade_json = edge_dir / "brigade.json"
    brigade_json.write_text('{"state": "DIRTY_TEST"}\n', encoding="utf-8")
    subprocess.run(["git", "add", ".edge/brigade.json"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "Add .edge state"], cwd=str(repo), check=True, capture_output=True)

    brigade_json.write_text('{"state": "MUTATED_UNCOMMITTED"}\n', encoding="utf-8")
    scratch = repo / "scratch_notes.txt"
    scratch.write_text("temporary scratch notes\n", encoding="utf-8")

    ok_bl, _, state_bl = switch_tier(repo, "ultra", state_path=state_file)
    assert ok_bl is True
    assert state_bl.tier == "ultra"
    assert get_current_branch(repo) == "main"

    ok, _, state = switch_tier(repo, "ultra", state_path=state_file, checkout=True)
    assert ok is True
    assert state.tier == "ultra"
    assert get_current_branch(repo) == "ultra"


def test_switch_tier_rejects_invalid_tier_mode(tmp_path):
    """Validates rejection of unsupported tier names."""
    assert tier is not None, "tools.brigade.tier module must be implemented"

    repo = create_mock_git_repo(tmp_path / "repo_invalid", branch="main")
    state_file = tmp_path / "edge_tier.json"

    for invalid in ["turbo", "super", "", "123", "extreme"]:
        ok, err_msg, state = switch_tier(repo, invalid, state_path=state_file)
        assert ok is False
        assert "invalid tier" in err_msg.lower()


def test_atomic_write_leaves_no_temporary_cruft(tmp_path):
    """
    Atomic Persistence Invariant:
    Writing state files must leave zero residual .tmp.<pid> files.
    """
    assert tier is not None, "tools.brigade.tier module must be implemented"

    repo = create_mock_git_repo(tmp_path / "repo_atomic", branch="main")
    state_dir = tmp_path / "state_dir"
    state_file = state_dir / "edge_tier.json"

    ok, _, _ = switch_tier(repo, "ultra", state_path=state_file)
    assert ok is True
    assert state_file.is_file()

    leftover_tmp_files = list(state_dir.glob("*.tmp.*"))
    assert leftover_tmp_files == [], f"Found residual atomic temporary files: {leftover_tmp_files}"


# =========================================================================
# 6. Markdown Visualizer Presentation
# =========================================================================


def test_format_tier_card_renders_all_eight_stations():
    """Validates markdown status card generation with table layout."""
    assert tier is not None, "tools.brigade.tier module must be implemented"

    ultra_state = TierState(
        tier="ultra",
        branch="ultra",
        transport="swarm",
        station_models=dict(ULTRA_STATION_MODELS),
        updated_at="2026-11-12T23:59:59+00:00",
    )
    card = format_tier_card(ultra_state)

    assert "### 🚀 Edge Execution Tier: ULTRA" in card
    assert "- **Tier:** `ultra`" in card
    assert "- **Active Branch:** `ultra`" in card
    assert "swarm (Shared message board)" in card
    assert "| Station Role | Model | Description |" in card

    # All 8 canonical stations must appear
    for role in [
        "spec_writer",
        "researcher",
        "spec_critic",
        "seam_architect",
        "coder",
        "surgeon",
        "examiner",
        "qa_engineer",
    ]:
        assert f"| `{role}` |" in card

    assert "`claude-opus-5-5-high`" in card
    assert "`gemini-4-neon-xhigh`" in card
    assert "`gemini-helium-high`" in card

    # Pro card test
    pro_state = TierState(
        tier="pro",
        branch="main",
        transport=PRO_TRANSPORT,
        station_models=dict(PRO_STATION_MODELS),
        updated_at="2026-11-12T23:59:59+00:00",
    )
    pro_card = format_tier_card(pro_state)
    assert "### ⚡ Edge Execution Tier: PRO" in pro_card
    assert "swarm (Shared message board)" in pro_card
    assert "`gemini-4-neon-high`" in pro_card
    assert "`gemini-helium-medium`" in pro_card
    assert "gemini-3.8-flash" not in pro_card


# =========================================================================
# 7. CLI Subcommand Integrations
# =========================================================================


def test_standalone_tier_cli(tmp_path):
    """Validates standalone CLI: python3 tools/brigade/tier.py status|switch."""
    tier_script = REPO_ROOT / "tools" / "brigade" / "tier.py"
    assert tier_script.is_file(), "tools/brigade/tier.py must exist"

    repo = create_mock_git_repo(tmp_path / "repo_tier_cli", branch="main")
    env = {**os.environ, "EDGE_TIER_STATE_PATH": str(tmp_path / "cli_tier.json")}

    # 1. status
    proc = subprocess.run(
        [sys.executable, str(tier_script), "status", str(repo)],
        capture_output=True,
        text=True,
        env=env,
    )
    assert proc.returncode == 0
    assert "Edge Execution Tier" in proc.stdout

    # 2. switch ultra
    proc = subprocess.run(
        [sys.executable, str(tier_script), "switch", "ultra", str(repo)],
        capture_output=True,
        text=True,
        env=env,
    )
    assert proc.returncode == 0
    assert "Edge Execution Tier: ULTRA" in proc.stdout

    # 3. switch invalid
    proc = subprocess.run(
        [sys.executable, str(tier_script), "switch", "turbo", str(repo)],
        capture_output=True,
        text=True,
        env=env,
    )
    assert proc.returncode != 0
    assert "Invalid tier" in proc.stdout or "Invalid tier" in proc.stderr


def test_brigade_cli_tier_subcommand(tmp_path):
    """Validates brigade CLI integration: brigade tier <repo> --action status|switch."""
    cli_script = REPO_ROOT / "tools" / "brigade" / "cli.py"
    assert cli_script.is_file(), "tools/brigade/cli.py must exist"

    repo = create_mock_git_repo(tmp_path / "repo_brigade_cli", branch="main")
    env = {**os.environ, "EDGE_TIER_STATE_PATH": str(tmp_path / "brigade_cli_tier.json")}

    # 1. status
    proc = subprocess.run(
        [sys.executable, str(cli_script), "tier", str(repo), "--action", "status"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert proc.returncode == 0
    assert "Edge Execution Tier" in proc.stdout

    # 2. switch ultra with --json
    proc = subprocess.run(
        [sys.executable, str(cli_script), "tier", str(repo), "--action", "switch", "--target", "ultra", "--json"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    assert data["success"] is True
    assert data["state"]["tier"] == "ultra"
    assert data["state"]["transport"] == "swarm"

    # 3. switch missing --target
    proc = subprocess.run(
        [sys.executable, str(cli_script), "tier", str(repo), "--action", "switch"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert proc.returncode != 0


# =========================================================================
# 8. Skill Manifest Verification
# =========================================================================


def test_skills_edge_pro_and_ultra_definitions():
    """Validates presence and frontmatter contracts for /edge-pro and /edge-ultra skills."""
    skills_dir = REPO_ROOT / "skills"

    pro_skill = skills_dir / "edge-pro" / "SKILL.md"
    ultra_skill = skills_dir / "edge-ultra" / "SKILL.md"

    assert pro_skill.is_file(), f"Expected skill manifest at {pro_skill}"
    assert ultra_skill.is_file(), f"Expected skill manifest at {ultra_skill}"

    pro_content = pro_skill.read_text(encoding="utf-8")
    assert "name: edge-pro" in pro_content
    assert "description:" in pro_content
    assert "switch pro" in pro_content
    assert "swarm" in pro_content.lower()
    assert "gemini-4-neon" in pro_content
    assert "gemini-helium" in pro_content
    assert "gemini-4-hydrogen" not in pro_content
    assert "gemini-3.8-flash" not in pro_content
    assert "Agent Transport:** `invoke_subagent`" not in pro_content

    ultra_content = ultra_skill.read_text(encoding="utf-8")
    assert "name: edge-ultra" in ultra_content
    assert "description:" in ultra_content
    assert "switch ultra" in ultra_content
    assert "swarm" in ultra_content.lower()
    assert "gemini-4-neon" in ultra_content
    assert "gemini-helium" in ultra_content
    assert "gemini-4-hydrogen" not in ultra_content
    assert "gemini-4-helium" not in ultra_content
    assert "station_models.json" in ultra_content
    assert "--checkout" in ultra_content
    assert "set-model" in ultra_content

    assert "station_models.json" in pro_content
    assert "--checkout" in pro_content


# =========================================================================
# 9. Slice 1 (#9): Neon/Hydrogen SSOT station_models.json & apply_effort_to_model
# =========================================================================


def test_station_models_ssot_load_and_apply_effort(tmp_path):
    """Validates Neon/Hydrogen station_models.json SSOT schema, fallbacks, and apply_effort_to_model."""
    assert tier is not None, "tools.brigade.tier module must be implemented"

    ssot_file = REPO_ROOT / "tools" / "brigade" / "station_models.json"
    assert ssot_file.is_file(), "tools/brigade/station_models.json SSOT must exist"

    raw_ssot_text = ssot_file.read_text(encoding="utf-8")
    assert "gemini-3.8-flash" not in raw_ssot_text, "Retired gemini-3.8-flash must not appear in station_models.json"
    assert "gemini-4-argon" not in raw_ssot_text, "Retired standalone gemini-4-argon must not appear in station_models.json"

    ssot_data = json.loads(raw_ssot_text)
    assert ssot_data.get("default_tier") == "pro"
    assert ssot_data["tiers"]["ultra"]["branch"] == "main"
    assert ssot_data["tiers"]["ultra"]["transport"] == "swarm"
    assert ssot_data["tiers"]["pro"]["branch"] == "main"
    assert ssot_data["tiers"]["pro"]["transport"] == "swarm"

    expected_ultra_spec = {
        "spec_writer": ("gemini-4-neon-high", "high", None),
        "seam_architect": ("gemini-4-neon-xhigh", "xhigh", None),
        "examiner": ("gemini-4-neon-high", "high", "spec_writer"),
        "spec_critic": ("claude-opus-5-5-high", "high", None),
        "coder": ("gemini-helium-high", "high", None),
        "surgeon": ("gemini-helium-high", "high", None),
        "researcher": ("gemini-helium-high", "high", None),
        "qa_engineer": ("gemini-helium-medium", "medium", None),
    }
    expected_pro_spec = {
        "spec_writer": ("gemini-4-neon-medium", "medium", None),
        "seam_architect": ("gemini-4-neon-high", "high", None),
        "examiner": ("gemini-4-neon-medium", "medium", "spec_writer"),
        "spec_critic": ("gemini-4-neon-high", "high", None),
        "coder": ("gemini-helium-medium", "medium", None),
        "surgeon": ("gemini-helium-medium", "medium", None),
        "researcher": ("gemini-helium-medium", "medium", None),
        "qa_engineer": ("gemini-helium-medium", "medium", None),
    }

    for role, (exp_model, exp_effort, exp_fork) in expected_ultra_spec.items():
        entry = ssot_data["tiers"]["ultra"]["stations"][role]
        assert entry["model"] == exp_model, f"ultra.{role}.model mismatch"
        assert entry["effort"] == exp_effort, f"ultra.{role}.effort mismatch"
        assert entry["fork"] == exp_fork, f"ultra.{role}.fork mismatch"

    for role, (exp_model, exp_effort, exp_fork) in expected_pro_spec.items():
        entry = ssot_data["tiers"]["pro"]["stations"][role]
        assert entry["model"] == exp_model, f"pro.{role}.model mismatch"
        assert entry["effort"] == exp_effort, f"pro.{role}.effort mismatch"
        assert entry["fork"] == exp_fork, f"pro.{role}.fork mismatch"

    load_fn = getattr(tier, "load_ssot_station_config", None)
    apply_fn = getattr(tier, "apply_effort_to_model", None)
    assert load_fn is not None, "tools.brigade.tier must define load_ssot_station_config"
    assert apply_fn is not None, "tools.brigade.tier must define apply_effort_to_model"

    ultra_cfg = load_fn("ultra", ssot_path=ssot_file)
    assert ultra_cfg["seam_architect"]["model"] == "gemini-4-neon-xhigh"
    assert ultra_cfg["spec_writer"]["model"] == "gemini-4-neon-high"
    assert ultra_cfg["examiner"]["model"] == "gemini-4-neon-high"
    assert ultra_cfg["examiner"]["fork"] == "spec_writer"
    assert ultra_cfg["spec_critic"]["model"] == "claude-opus-5-5-high"
    assert ultra_cfg["coder"]["model"] == "gemini-helium-high"
    assert ultra_cfg["qa_engineer"]["model"] == "gemini-helium-medium"

    pro_cfg = load_fn("pro", ssot_path=ssot_file)
    assert pro_cfg["spec_writer"]["model"] == "gemini-4-neon-medium"
    assert pro_cfg["seam_architect"]["model"] == "gemini-4-neon-high"
    assert pro_cfg["examiner"]["model"] == "gemini-4-neon-medium"
    assert pro_cfg["examiner"]["fork"] == "spec_writer"
    assert pro_cfg["spec_critic"]["model"] == "gemini-4-neon-high"
    assert pro_cfg["coder"]["model"] == "gemini-helium-medium"
    assert pro_cfg["qa_engineer"]["model"] == "gemini-helium-medium"

    # Hardcoded fallback when SSOT file does not exist
    missing_ssot = tmp_path / "nonexistent_station_models.json"
    fb_ultra = load_fn("ultra", ssot_path=missing_ssot)
    fb_pro = load_fn("pro", ssot_path=missing_ssot)
    assert {r: cfg["model"] for r, cfg in fb_ultra.items()} == ULTRA_STATION_MODELS
    assert {r: cfg["model"] for r, cfg in fb_pro.items()} == PRO_STATION_MODELS

    # apply_effort_to_model: Neon & Hydrogen effort-capable; retired 3.8-flash & standalone 4-argon excluded
    assert apply_fn("gemini-4-neon", "xhigh") == "gemini-4-neon-xhigh"
    assert apply_fn("gemini-4-neon-medium", "high") == "gemini-4-neon-high"
    assert apply_fn("gemini-4-hydrogen", "xhigh") == "gemini-4-hydrogen-xhigh"
    assert apply_fn("gemini-4-hydrogen-high", "xhigh") == "gemini-4-hydrogen-xhigh"
    assert apply_fn("gemini-3.8-flash", "high") == "gemini-3.8-flash"
    assert apply_fn("gemini-4-argon", "high") == "gemini-4-argon"
    assert apply_fn("flash", "high") == "flash"
    assert apply_fn("gemini-4-neon-high", None) == "gemini-4-neon-high"


# =========================================================================
# 10. Slice 1 (#9): Multi-Machine Live Tier Sync, Overrides & Split-Brain Fix
# =========================================================================


def test_live_ssot_sync_reflects_station_models_updates_without_reswitch(tmp_path, monkeypatch):
    """Updating station_models.json immediately reflects on next get_tier_status() without re-running switch."""
    assert tier is not None, "tools.brigade.tier module must be implemented"

    ssot_src = REPO_ROOT / "tools" / "brigade" / "station_models.json"
    ssot_copy = tmp_path / "live_station_models.json"
    ssot_copy.write_text(ssot_src.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setenv("EDGE_STATION_MODELS_PATH", str(ssot_copy))

    repo = create_mock_git_repo(tmp_path / "repo_live_sync", branch="main")
    state_file = tmp_path / "edge_tier.json"

    ok, _, initial = switch_tier(repo, "ultra", state_path=state_file)
    assert ok is True
    assert initial.tier == "ultra"

    # Disk snapshot must NOT freeze station_models or redundant transport
    disk_data = json.loads(state_file.read_text(encoding="utf-8"))
    assert set(disk_data.keys()) == {"tier", "branch", "overrides", "updated_at"}
    assert "station_models" not in disk_data
    assert "transport" not in disk_data

    # Simulate git pull updating station_models.json on disk without touching edge_tier.json
    updated_ssot = json.loads(ssot_copy.read_text(encoding="utf-8"))
    updated_ssot["tiers"]["ultra"]["stations"]["spec_writer"]["model"] = "gemini-4-neon-xhigh"
    updated_ssot["tiers"]["ultra"]["stations"]["spec_writer"]["effort"] = "xhigh"
    updated_ssot["tiers"]["ultra"]["stations"]["coder"]["model"] = "gemini-4-hydrogen-xhigh"
    updated_ssot["tiers"]["ultra"]["stations"]["coder"]["effort"] = "xhigh"
    ssot_copy.write_text(json.dumps(updated_ssot, indent=2), encoding="utf-8")

    # Next get_tier_status() immediately picks up the updated SSOT
    refreshed = get_tier_status(repo, state_path=state_file)
    assert refreshed.tier == "ultra"
    assert refreshed.station_models["spec_writer"] == "gemini-4-neon-xhigh"
    assert refreshed.station_models["coder"] == "gemini-4-hydrogen-xhigh"


def test_legacy_edge_tier_json_ignores_stale_frozen_station_models(tmp_path):
    """Legacy edge_tier.json containing frozen station_models is loaded gracefully while ignoring stale models."""
    assert tier is not None, "tools.brigade.tier module must be implemented"

    repo = create_mock_git_repo(tmp_path / "repo_legacy_state", branch="main")
    state_file = tmp_path / "legacy_edge_tier.json"

    # 1. Legacy Pro file with retired gemini-3.8-flash-high and 'flash' snapshots
    legacy_pro = {
        "tier": "pro",
        "branch": "main",
        "transport": "invoke_subagent",
        "station_models": {
            "spec_writer": "flash",
            "researcher": "flash",
            "spec_critic": "gemini-3.8-flash-high",
            "seam_architect": "flash",
            "coder": "flash",
            "surgeon": "flash",
            "examiner": "flash",
            "qa_engineer": "flash",
        },
        "updated_at": "2026-11-12T12:00:00+00:00",
    }
    state_file.write_text(json.dumps(legacy_pro, indent=2), encoding="utf-8")

    loaded_pro = get_tier_status(repo, state_path=state_file)
    assert loaded_pro.tier == "pro"
    assert loaded_pro.branch == "main"
    assert loaded_pro.transport == "swarm", "Legacy invoke_subagent transport must upgrade live to swarm"
    assert loaded_pro.station_models["spec_critic"] == "gemini-4-neon-high"
    assert loaded_pro.station_models["spec_writer"] == "gemini-4-neon-medium"
    assert loaded_pro.station_models["seam_architect"] == "gemini-4-neon-high"
    assert loaded_pro.station_models["coder"] == "gemini-helium-medium"
    assert getattr(loaded_pro, "overrides", None) == {}

    # 2. Legacy Ultra file with stale Hydrogen thinking-station models
    legacy_ultra = {
        "tier": "ultra",
        "branch": "main",
        "transport": "swarm",
        "station_models": {
            "spec_writer": "gemini-4-hydrogen-high",
            "seam_architect": "gemini-4-hydrogen-xhigh",
            "examiner": "gemini-4-hydrogen-high",
            "spec_critic": "claude-opus-5-5-high",
            "coder": "gemini-4-hydrogen-high",
            "surgeon": "gemini-4-hydrogen-high",
            "researcher": "gemini-4-hydrogen-high",
            "qa_engineer": "gemini-4-hydrogen-medium",
        },
        "updated_at": "2026-11-12T12:00:00+00:00",
    }
    state_file.write_text(json.dumps(legacy_ultra, indent=2), encoding="utf-8")

    loaded_ultra = get_tier_status(repo, state_path=state_file)
    assert loaded_ultra.tier == "ultra"
    assert loaded_ultra.station_models["spec_writer"] == "gemini-4-neon-high"
    assert loaded_ultra.station_models["seam_architect"] == "gemini-4-neon-xhigh"
    assert loaded_ultra.station_models["examiner"] == "gemini-4-neon-high"
    assert getattr(loaded_ultra, "overrides", None) == {}


def test_set_station_model_defaults_to_per_tier_overrides_leaving_ssot_untouched(tmp_path, monkeypatch):
    """set_station_model writes per-tier overrides to edge_tier.json by default without dirtying station_models.json."""
    import inspect

    assert tier is not None, "tools.brigade.tier module must be implemented"

    set_fn = getattr(tier, "set_station_model", None)
    assert set_fn is not None, "tools.brigade.tier must define set_station_model"
    sig = inspect.signature(set_fn)
    assert "write_ssot" in sig.parameters, "set_station_model must accept write_ssot: bool = False"
    assert sig.parameters["write_ssot"].default is False

    ssot_src = REPO_ROOT / "tools" / "brigade" / "station_models.json"
    ssot_copy = tmp_path / "station_models.json"
    before_ssot_text = ssot_src.read_text(encoding="utf-8")
    ssot_copy.write_text(before_ssot_text, encoding="utf-8")
    monkeypatch.setenv("EDGE_STATION_MODELS_PATH", str(ssot_copy))

    repo = create_mock_git_repo(tmp_path / "repo_overrides", branch="main")
    state_file = tmp_path / "edge_tier.json"
    ok_init, _, _ = switch_tier(repo, "pro", state_path=state_file)
    assert ok_init is True

    # 1. Configure an ultra override while active tier is pro -> SSOT stays untouched, pro tier unaffected
    ok_u, _ = set_fn("coder", "gemini-4-neon", effort="xhigh", tier="ultra", state_path=state_file)
    assert ok_u is True
    assert ssot_copy.read_text(encoding="utf-8") == before_ssot_text, "Default set_station_model must NOT mutate station_models.json"

    disk_data = json.loads(state_file.read_text(encoding="utf-8"))
    assert set(disk_data.keys()) == {"tier", "branch", "overrides", "updated_at"}
    assert disk_data["tier"] == "pro"
    assert disk_data["overrides"]["ultra"]["coder"] == "gemini-4-neon-xhigh"

    # Active pro tier must NOT leak ultra override
    pro_status = get_tier_status(repo, state_path=state_file)
    assert pro_status.tier == "pro"
    assert pro_status.station_models["coder"] == "gemini-helium-medium"

    # 2. Configure a pro override -> merges dynamically with live Pro SSOT
    ok_p, _ = set_fn("coder", "gemini-4-neon", effort="medium", tier="pro", state_path=state_file)
    assert ok_p is True
    assert ssot_copy.read_text(encoding="utf-8") == before_ssot_text
    pro_after = get_tier_status(repo, state_path=state_file)
    assert pro_after.station_models["coder"] == "gemini-4-neon-medium"
    assert pro_after.station_models["spec_writer"] == "gemini-4-neon-medium"

    # 3. Switching to ultra preserves overrides and activates ultra's override without leaking pro's
    ok_sw, _, ultra_after = switch_tier(repo, "ultra", state_path=state_file)
    assert ok_sw is True
    assert ultra_after.station_models["coder"] == "gemini-4-neon-xhigh"
    assert ultra_after.station_models["spec_writer"] == "gemini-4-neon-high"

    persisted_after_switch = json.loads(state_file.read_text(encoding="utf-8"))
    assert persisted_after_switch["overrides"]["pro"]["coder"] == "gemini-4-neon-medium"
    assert persisted_after_switch["overrides"]["ultra"]["coder"] == "gemini-4-neon-xhigh"


def test_set_station_model_explicit_write_ssot_and_cli_flag(tmp_path, monkeypatch):
    """Explicit write_ssot=True (and CLI --ssot) persists changes to station_models.json."""
    import inspect

    assert tier is not None, "tools.brigade.tier module must be implemented"

    set_fn = getattr(tier, "set_station_model", None)
    assert set_fn is not None, "tools.brigade.tier must define set_station_model"
    sig = inspect.signature(set_fn)
    assert "write_ssot" in sig.parameters, "set_station_model must accept write_ssot: bool = False"

    ssot_src = REPO_ROOT / "tools" / "brigade" / "station_models.json"
    ssot_copy = tmp_path / "station_models_ssot_flag.json"
    ssot_copy.write_text(ssot_src.read_text(encoding="utf-8"), encoding="utf-8")
    state_file = tmp_path / "edge_tier_ssot_flag.json"
    monkeypatch.setenv("EDGE_STATION_MODELS_PATH", str(ssot_copy))
    monkeypatch.setenv("EDGE_TIER_STATE_PATH", str(state_file))

    # 1. Python API with explicit write_ssot=True updates station_models.json
    ok_ssot, _ = set_fn(
        "coder",
        "gemini-4-hydrogen",
        effort="xhigh",
        tier="ultra",
        ssot_path=ssot_copy,
        state_path=state_file,
        write_ssot=True,
    )
    assert ok_ssot is True
    updated_ssot = json.loads(ssot_copy.read_text(encoding="utf-8"))
    assert updated_ssot["tiers"]["ultra"]["stations"]["coder"]["model"] == "gemini-4-hydrogen-xhigh"
    assert updated_ssot["tiers"]["ultra"]["stations"]["coder"]["effort"] == "xhigh"

    # 2. Standalone CLI without --ssot writes only to edge_tier.json overrides
    tier_script = REPO_ROOT / "tools" / "brigade" / "tier.py"
    env = {
        **os.environ,
        "EDGE_STATION_MODELS_PATH": str(ssot_copy),
        "EDGE_TIER_STATE_PATH": str(state_file),
    }
    before_cli_ssot = ssot_copy.read_text(encoding="utf-8")

    proc_local = subprocess.run(
        [sys.executable, str(tier_script), "set-model", "surgeon", "gemini-4-neon", "--effort", "high", "--tier", "ultra"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert proc_local.returncode == 0, proc_local.stderr or proc_local.stdout
    assert ssot_copy.read_text(encoding="utf-8") == before_cli_ssot
    disk_local = json.loads(state_file.read_text(encoding="utf-8"))
    assert set(disk_local.keys()) == {"tier", "branch", "overrides", "updated_at"}
    assert disk_local["overrides"]["ultra"]["surgeon"] == "gemini-4-neon-high"

    # 3. Standalone CLI with --ssot updates station_models.json
    proc_ssot = subprocess.run(
        [sys.executable, str(tier_script), "set-model", "surgeon", "gemini-4-neon", "--effort", "high", "--tier", "ultra", "--ssot"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert proc_ssot.returncode == 0, proc_ssot.stderr or proc_ssot.stdout
    ssot_after_cli = json.loads(ssot_copy.read_text(encoding="utf-8"))
    assert ssot_after_cli["tiers"]["ultra"]["stations"]["surgeon"]["model"] == "gemini-4-neon-high"


def test_get_tier_status_missing_state_allow_git_fallback_false_zero_subprocesses(tmp_path, monkeypatch):
    """Missing edge_tier.json with allow_git_fallback=False defaults to SSOT default_tier with zero git calls."""
    import inspect

    assert tier is not None, "tools.brigade.tier module must be implemented"

    sig = inspect.signature(get_tier_status)
    assert "allow_git_fallback" in sig.parameters, "get_tier_status must accept allow_git_fallback: bool = True"
    assert sig.parameters["allow_git_fallback"].default is True

    # Repo is on 'ultra' branch so git fallback would return 'ultra', proving git is bypassed
    repo = create_mock_git_repo(tmp_path / "repo_no_git", branch="ultra")
    missing_state = tmp_path / "absent_edge_tier.json"

    def _forbid_git(*args, **kwargs):
        raise AssertionError("git subprocess must NOT run when allow_git_fallback=False")

    monkeypatch.setattr(tier, "get_current_git_branch", _forbid_git)
    monkeypatch.setattr(subprocess, "run", _forbid_git)

    state = get_tier_status(repo, state_path=missing_state, allow_git_fallback=False)
    assert state.tier == "pro"
    assert state.transport == PRO_TRANSPORT
    assert state.station_models == PRO_STATION_MODELS

    # Also respects custom default_tier in station_models.json
    ssot_src = REPO_ROOT / "tools" / "brigade" / "station_models.json"
    custom_ssot = json.loads(ssot_src.read_text(encoding="utf-8"))
    custom_ssot["default_tier"] = "ultra"
    custom_ssot_path = tmp_path / "custom_default_ssot.json"
    custom_ssot_path.write_text(json.dumps(custom_ssot, indent=2), encoding="utf-8")
    monkeypatch.setenv("EDGE_STATION_MODELS_PATH", str(custom_ssot_path))

    ultra_default = get_tier_status(repo, state_path=missing_state, allow_git_fallback=False)
    assert ultra_default.tier == "ultra"
    assert ultra_default.transport == ULTRA_TRANSPORT
    assert ultra_default.station_models == ULTRA_STATION_MODELS


def test_resolve_swarm_default_model_uses_neon_hydrogen_matrix(tmp_path, monkeypatch):
    """resolve_swarm_default_model resolves Neon thinking / Hydrogen execution models with zero retired IDs."""
    from tools.brigade.guard.swarm_ssot import resolve_swarm_default_model

    state_file = tmp_path / "swarm_ultra_tier.json"
    state_file.write_text(
        json.dumps({"tier": "ultra", "branch": "main", "overrides": {}, "updated_at": "2026-12-01T00:00:00+00:00"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("EDGE_TIER_STATE_PATH", str(state_file))

    assert resolve_swarm_default_model("spec_writer") == "gemini-4-neon-high"
    assert resolve_swarm_default_model("seam_architect") == "gemini-4-neon-xhigh"
    assert resolve_swarm_default_model("examiner") == "gemini-4-neon-high"
    assert resolve_swarm_default_model("spec_critic") == "claude-opus-5-5-high"
    assert resolve_swarm_default_model("coder") == "gemini-helium-high"
    assert resolve_swarm_default_model("coder-1") == "gemini-helium-high"
    assert resolve_swarm_default_model("surgeon") == "gemini-helium-high"
    assert resolve_swarm_default_model("researcher") == "gemini-helium-high"
    assert resolve_swarm_default_model("qa_engineer") == "gemini-helium-medium"

    unknown_fallback = resolve_swarm_default_model("unregistered_helper")
    assert unknown_fallback == "gemini-helium-high"
    assert "gemini-3.8-flash" not in unknown_fallback
    assert "gemini-4-argon" not in unknown_fallback


def test_active_tier_swarm_ssot_preload_overrides_and_zero_subprocess_default(tmp_path, monkeypatch):
    """Slice 2 (#10): swarm_ssot resolves active tier (pro/ultra) + overrides with zero subprocesses and preserves load_ultra_ssot_config."""
    import tools.brigade.guard.swarm_ssot as swarm_ssot

    load_active = getattr(swarm_ssot, "load_active_ssot_config", None)
    assert callable(load_active), "tools.brigade.guard.swarm_ssot must define load_active_ssot_config()"
    assert callable(getattr(swarm_ssot, "load_ultra_ssot_config", None)), "load_ultra_ssot_config() alias must be preserved"

    # 1. Active tier == 'pro': preloads Pro Neon/Hydrogen models & fork
    state_file = tmp_path / "active_pro_tier.json"
    state_file.write_text(
        json.dumps({"tier": "pro", "branch": "main", "overrides": {}, "updated_at": "2026-12-01T00:00:00+00:00"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("EDGE_TIER_STATE_PATH", str(state_file))

    pro_cfg = load_active()
    assert pro_cfg["seam_architect"]["model"] == "gemini-4-neon-high"
    assert pro_cfg["examiner"]["model"] == "gemini-4-neon-medium"
    assert pro_cfg["examiner"]["fork"] == "spec_writer"
    assert pro_cfg["coder"]["model"] == "gemini-helium-medium"
    assert pro_cfg["spec_critic"]["model"] == "gemini-4-neon-high"

    preload_pro_ex = swarm_ssot.resolve_swarm_ssot_preload("examiner", {"action": "add", "name": "examiner", "brief": "Audit"})
    assert preload_pro_ex is not None
    assert preload_pro_ex["model"] == "gemini-4-neon-medium"
    assert preload_pro_ex["fork"] == "spec_writer"

    assert swarm_ssot.resolve_swarm_default_model("coder") == "gemini-helium-medium"
    assert swarm_ssot.resolve_swarm_default_model("unregistered_helper") == "gemini-helium-medium"

    # Backward-compat load_ultra_ssot_config() still loads Ultra SSOT even while active tier is Pro
    ultra_alias_cfg = swarm_ssot.load_ultra_ssot_config()
    assert ultra_alias_cfg["seam_architect"]["model"] == "gemini-4-neon-xhigh"
    assert ultra_alias_cfg["spec_critic"]["model"] == "claude-opus-5-5-high"

    # 2. Per-tier overrides merged dynamically into active-tier preload and default model
    state_file.write_text(
        json.dumps(
            {
                "tier": "pro",
                "branch": "main",
                "overrides": {"pro": {"coder": "gemini-4-neon-high"}, "ultra": {"coder": "claude-opus-5-5-high"}},
                "updated_at": "2026-12-01T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    assert load_active()["coder"]["model"] == "gemini-4-neon-high"
    preload_override = swarm_ssot.resolve_swarm_ssot_preload("coder", {"action": "add", "name": "coder", "brief": "Implement"})
    assert preload_override is not None
    assert preload_override["model"] == "gemini-4-neon-high"
    assert swarm_ssot.resolve_swarm_default_model("coder") == "gemini-4-neon-high"

    # 3. Missing edge_tier.json -> zero git subprocesses (allow_git_fallback=False) and defaults to SSOT default_tier ('pro')
    missing_state = tmp_path / "missing_tier_state.json"
    monkeypatch.setenv("EDGE_TIER_STATE_PATH", str(missing_state))

    def _forbid_subprocess(*args, **kwargs):
        raise AssertionError("swarm_ssot must NOT spawn git subprocesses (must use allow_git_fallback=False)")

    monkeypatch.setattr(subprocess, "run", _forbid_subprocess)
    monkeypatch.setattr(tier, "get_current_git_branch", _forbid_subprocess)

    default_cfg = load_active()
    assert default_cfg["coder"]["model"] == "gemini-helium-medium"
    assert swarm_ssot.resolve_swarm_default_model("coder") == "gemini-helium-medium"
    preload_default = swarm_ssot.resolve_swarm_ssot_preload("spec_writer", {"action": "add", "name": "spec_writer", "brief": "Spec"})
    assert preload_default is not None
    assert preload_default["model"] == "gemini-4-neon-medium"
