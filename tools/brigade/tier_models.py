"""Tier constants, TierState dataclass, and atomic JSON helpers (stdlib-only)."""

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any, Dict, Literal, Tuple

TierMode = Literal["pro", "ultra"]
VALID_TIERS: Tuple[str, str] = ("pro", "ultra")
VALID_EFFORT_LEVELS: Tuple[str, ...] = ("low", "medium", "high", "xhigh")
EFFORT_CAPABLE_FAMILIES: Tuple[str, ...] = (
    "gemini-4-neon",
    "gemini-4-hydrogen",
    "gemini-4-carbon",
    "claude-opus-5-5",
    "claude-sonnet-5-5",
)
PRO_BRANCH: str = "main"
ULTRA_BRANCH: str = "ultra"
PRO_TRANSPORT: str = "invoke_subagent"
ULTRA_TRANSPORT: str = "swarm"

PRO_STATION_MODELS: Dict[str, str] = {
    "spec_writer": "gemini-4-neon-medium",
    "researcher": "gemini-4-hydrogen-medium",
    "spec_critic": "gemini-4-neon-high",
    "seam_architect": "gemini-4-neon-high",
    "coder": "gemini-4-hydrogen-medium",
    "surgeon": "gemini-4-hydrogen-medium",
    "examiner": "gemini-4-neon-medium",
    "qa_engineer": "gemini-4-hydrogen-medium",
}
ULTRA_STATION_MODELS: Dict[str, str] = {
    "spec_writer": "gemini-4-neon-high",
    "researcher": "gemini-4-hydrogen-high",
    "spec_critic": "claude-opus-5-5-high",
    "seam_architect": "gemini-4-neon-xhigh",
    "coder": "gemini-4-hydrogen-high",
    "surgeon": "gemini-4-hydrogen-high",
    "examiner": "gemini-4-neon-high",
    "qa_engineer": "gemini-4-hydrogen-medium",
}
STATION_DESCRIPTIONS: Dict[str, str] = {
    "spec_writer": "Specification Author & Slicer",
    "researcher": "Root Cause & Deep Explorer",
    "spec_critic": "Cross-Provider Spec Reviewer",
    "seam_architect": "Contract & RED Test Author",
    "coder": "GREEN Implementation Coder",
    "surgeon": "Refactoring Specialist",
    "examiner": "Standards & Invariants Examiner",
    "qa_engineer": "Visual & E2E Quality Assurance",
}


def default_branch(tier: str) -> str:
    """Return default git branch name for the given tier."""
    return ULTRA_BRANCH if tier == "ultra" else PRO_BRANCH


def default_transport(tier: str) -> str:
    """Return default agent transport for the given tier."""
    return ULTRA_TRANSPORT if tier == "ultra" else PRO_TRANSPORT


def parse_models(raw_models: Any, tier: str) -> Dict[str, str]:
    """Resolve station models dictionary with fallback to tier defaults."""
    if isinstance(raw_models, dict):
        return dict(raw_models)
    return dict(ULTRA_STATION_MODELS if tier == "ultra" else PRO_STATION_MODELS)


def _clean_tier_override_map(tier_map: Any) -> Dict[str, str]:
    if not isinstance(tier_map, dict):
        return {}
    return {
        str(role).strip().lower(): model.strip()
        for role, model in tier_map.items()
        if str(role).strip() and isinstance(model, str) and model.strip()
    }


def parse_overrides(raw_overrides: Any) -> Dict[str, Dict[str, str]]:
    """Normalize per-tier station model overrides mapping {tier: {role: model}}."""
    if not isinstance(raw_overrides, dict):
        return {}
    parsed: Dict[str, Dict[str, str]] = {}
    for tier_key, tier_map in raw_overrides.items():
        clean_tier = str(tier_key).strip().lower()
        clean_map = _clean_tier_override_map(tier_map)
        if clean_tier in VALID_TIERS and clean_map:
            parsed[clean_tier] = clean_map
    return parsed


@dataclass
class TierState:
    """Serialized state snapshot for the active Edge execution tier."""

    tier: str
    branch: str
    transport: str
    station_models: Dict[str, str]
    updated_at: str
    overrides: Dict[str, Dict[str, str]] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def to_persisted_dict(self) -> Dict[str, Any]:
        """Return minimal persisted schema without frozen station_models or redundant transport."""
        return {
            "tier": self.tier,
            "branch": self.branch,
            "overrides": parse_overrides(self.overrides),
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TierState":
        tier = str(data.get("tier") or "pro")
        return cls(
            tier=tier,
            branch=str(data.get("branch") or default_branch(tier)),
            transport=str(data.get("transport") or default_transport(tier)),
            station_models=parse_models(data.get("station_models"), tier),
            updated_at=str(data.get("updated_at") or datetime.now(timezone.utc).isoformat()),
            overrides=parse_overrides(data.get("overrides")),
        )


def create_tier_state(tier: str, branch: str) -> TierState:
    """Construct a fresh TierState for tier and branch."""
    eff_tier = "ultra" if tier == "ultra" else "pro"
    return TierState(
        tier=eff_tier,
        branch=branch,
        transport=default_transport(eff_tier),
        station_models=parse_models(None, eff_tier),
        updated_at=datetime.now(timezone.utc).isoformat(),
    )


def get_tier_state_path() -> Path:
    """Resolve persistent tier state path (supports EDGE_TIER_STATE_PATH and shared Antigravity dir)."""
    env_override = os.environ.get("EDGE_TIER_STATE_PATH", "").strip()
    if env_override:
        return Path(env_override)
    from tools.common.env import get_antigravity_data_dir

    return get_antigravity_data_dir() / "edge_tier.json"


def atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
    """Atomically write JSON dict using <path>.tmp.<pid> + fsync + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    finally:
        if tmp_path.is_file():
            try:
                tmp_path.unlink()
            except OSError:
                pass
