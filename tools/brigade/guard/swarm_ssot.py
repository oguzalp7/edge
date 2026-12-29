"""Active-tier Swarm SSOT model/fork preload configuration helpers (stdlib-only)."""

from pathlib import Path
import re
from typing import Any, Dict, Optional, Tuple

from tools.brigade.guard.role_detection import normalize_role


def _load_active_tier_and_config() -> Tuple[str, Dict[str, Any]]:
    try:
        from tools.brigade.tier import get_tier_status, load_ssot_station_config

        state = get_tier_status(Path.cwd(), allow_git_fallback=False)
        tier_name = state.tier if state.tier in ("pro", "ultra") else "pro"
        cfg = {role: dict(entry) for role, entry in load_ssot_station_config(tier_name).items()}
        for role, model in state.station_models.items():
            if role in cfg and isinstance(cfg[role], dict):
                cfg[role]["model"] = model
            else:
                cfg[role] = {"model": model, "effort": None, "fork": None}
        return tier_name, cfg
    except Exception:
        return "pro", {}


def load_active_ssot_config() -> Dict[str, Any]:
    """Load active-tier (Pro/Ultra) SSOT station defaults merged with per-tier overrides (zero subprocesses)."""
    _, cfg = _load_active_tier_and_config()
    return cfg


def load_ultra_ssot_config() -> Dict[str, Any]:
    """Load ultra-tier SSOT station defaults lazily from tools.brigade.tier (backward-compat alias)."""
    try:
        from tools.brigade.tier import load_ssot_station_config

        return load_ssot_station_config("ultra")
    except Exception:
        return {}


def _resolve_preload_model(current_model: Any, target_effort: Any, entry: Dict[str, Any]) -> Optional[str]:
    from tools.brigade.tier import apply_effort_to_model

    ssot_model = entry.get("model")
    if not current_model and ssot_model:
        return apply_effort_to_model(ssot_model, target_effort) if target_effort else ssot_model
    if current_model and target_effort:
        applied = apply_effort_to_model(str(current_model), target_effort)
        return applied if applied != str(current_model) else None
    return None


def resolve_swarm_canonical_role(raw_name: str) -> str:
    """Normalize shard-suffixed swarm worker names (e.g. coder-1) to canonical roles."""
    base_name = re.sub(r"-\d+$", "", raw_name.strip().lower())
    return normalize_role(base_name) or base_name.upper()


def resolve_swarm_default_model(raw_name: str) -> str:
    """Resolve active-tier SSOT fallback model for a swarm worker name (zero retired IDs)."""
    tier_name, cfg = _load_active_tier_and_config()
    entry = cfg.get(resolve_swarm_canonical_role(raw_name).lower())
    if isinstance(entry, dict) and entry.get("model"):
        return str(entry["model"])
    return "gemini-helium-high" if tier_name == "ultra" else "gemini-helium-medium"


def resolve_swarm_ssot_preload(raw_name: str, args: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Auto-preload active-tier SSOT model, effort, and fork onto swarm add calls when omitted."""
    if not args.get("brief") and not args.get("tasks"):
        return None
    base_name = re.sub(r"-\d+$", "", raw_name.strip().lower())
    entry = load_active_ssot_config().get((normalize_role(base_name) or base_name).lower())
    if not entry:
        return None
    overwritten = dict(args)
    new_model = _resolve_preload_model(args.get("model"), args.get("effort"), entry)
    fork = entry.get("fork")
    modified = False
    if new_model:
        overwritten["model"], modified = new_model, True
    if fork and not args.get("fork"):
        overwritten["fork"], modified = fork, True
    return overwritten if modified else None
