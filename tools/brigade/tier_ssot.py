"""Station model SSOT configuration loading and updates (stdlib-only)."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from typing import Any, Dict, Optional, Tuple

from tools.brigade.tier_models import (
    EFFORT_CAPABLE_FAMILIES,
    PRO_STATION_MODELS,
    ULTRA_STATION_MODELS,
    VALID_EFFORT_LEVELS,
    VALID_TIERS,
    atomic_write_json,
    default_branch,
    default_transport,
    get_tier_state_path,
    parse_models,
    parse_overrides,
)


_NATIVE_SUBAGENT_MODELS = frozenset({"inherit", "flash", "flash_lite", "pro"})


def resolve_subagent_model(model_name: str) -> str:
    """Map an arbitrary station or custom model name to Antigravity's invoke_subagent Model enum."""
    clean = (model_name or "").strip().lower()
    if not clean:
        return "flash"
    if clean in _NATIVE_SUBAGENT_MODELS:
        return clean
    if "lite" in clean:
        return "flash_lite"
    if "flash" in clean or "helium" in clean or "hydrogen" in clean:
        return "flash"
    if any(tok in clean for tok in ("neon", "opus", "sonnet", "xhigh", "high", "pro")):
        return "pro"
    return "flash"


def get_station_models_ssot_path() -> Path:
    """Resolve path for station_models.json SSOT template."""
    env_override = os.environ.get("EDGE_STATION_MODELS_PATH")
    return Path(env_override) if env_override else Path(__file__).resolve().parent / "station_models.json"


def apply_effort_to_model(model: str, effort: Optional[str] = None) -> str:
    """Normalize or append reasoning effort suffix on effort-capable model identifiers."""
    if not effort:
        return model
    clean_effort = effort.strip().lower()
    if clean_effort not in VALID_EFFORT_LEVELS:
        return model
    suffix_match = re.search(r"-(low|medium|high|xhigh)$", model)
    if suffix_match:
        return model[: suffix_match.start()] + f"-{clean_effort}"
    return f"{model}-{clean_effort}" if any(fam in model for fam in EFFORT_CAPABLE_FAMILIES) else model


def _infer_effort_from_model(model: str) -> Optional[str]:
    match = re.search(r"-(low|medium|high|xhigh)$", model)
    return match.group(1) if match else None


def _fallback_station_config(tier: str = "ultra") -> Dict[str, Dict[str, Any]]:
    source_models = ULTRA_STATION_MODELS if tier == "ultra" else PRO_STATION_MODELS
    return {
        role: {
            "model": model,
            "effort": _infer_effort_from_model(model),
            "fork": "spec_writer" if role == "examiner" else None,
        }
        for role, model in source_models.items()
    }


def _parse_stations_dict(stations_data: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for role, cfg in stations_data.items():
        if isinstance(cfg, dict):
            effort = cfg.get("effort")
            out[role] = {
                "model": apply_effort_to_model(cfg.get("model", ""), effort),
                "effort": effort,
                "fork": cfg.get("fork"),
            }
    return out


def load_ssot_metadata(ssot_path: Optional[Path] = None) -> Dict[str, Any]:
    """Load raw station_models.json SSOT dictionary safely, returning {} on absence/error."""
    path = ssot_path if ssot_path is not None else get_station_models_ssot_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def resolve_ssot_default_tier(ssot_path: Optional[Path] = None) -> str:
    """Resolve default tier ('pro' or 'ultra') from station_models.json SSOT."""
    raw = str(load_ssot_metadata(ssot_path).get("default_tier") or "").strip().lower()
    return raw if raw in VALID_TIERS else "pro"


def resolve_ssot_transport(tier_clean: str, ssot_path: Optional[Path] = None) -> str:
    """Resolve transport for tier from station_models.json SSOT with static fallback."""
    tiers = load_ssot_metadata(ssot_path).get("tiers")
    tier_entry = tiers.get(tier_clean) if isinstance(tiers, dict) else None
    transport = tier_entry.get("transport") if isinstance(tier_entry, dict) else None
    if isinstance(transport, str) and transport.strip():
        return transport.strip()
    return default_transport(tier_clean)


def _parse_ssot_file_stations(path: Path, tier: str) -> Optional[Dict[str, Dict[str, Any]]]:
    data = load_ssot_metadata(path)
    tiers = data.get("tiers")
    tier_entry = tiers.get(tier) if isinstance(tiers, dict) else None
    stations_data = tier_entry.get("stations") if isinstance(tier_entry, dict) else None
    return _parse_stations_dict(stations_data) if (isinstance(stations_data, dict) and stations_data) else None


def load_ssot_station_config(tier: str = "ultra", ssot_path: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    """Load per-station configuration from station_models.json SSOT with fallback defaults."""
    path = ssot_path if ssot_path is not None else get_station_models_ssot_path()
    parsed = _parse_ssot_file_stations(path, tier) if path.is_file() else None
    return parsed if parsed else _fallback_station_config(tier)


def resolve_ssot_tier_models(tier_clean: str) -> Dict[str, str]:
    """Resolve station -> model mapping from SSOT config with static defaults."""
    ssot_cfg = load_ssot_station_config(tier_clean)
    models = {r: str(cfg["model"]) for r, cfg in ssot_cfg.items() if isinstance(cfg, dict) and cfg.get("model")}
    return models if models else parse_models(None, tier_clean)


def merge_station_overrides(
    base_models: Dict[str, str],
    tier_overrides: Optional[Dict[str, str]],
) -> Dict[str, str]:
    """Overlay valid per-tier station overrides onto live SSOT base models."""
    merged = dict(base_models)
    if not isinstance(tier_overrides, dict):
        return merged
    for role, model in tier_overrides.items():
        if role in PRO_STATION_MODELS and isinstance(model, str) and model.strip():
            merged[role] = model.strip()
    return merged


def _validate_role_and_effort(role: str, effort: Optional[str], tier: str = "ultra") -> Tuple[bool, str]:
    if tier not in VALID_TIERS:
        return False, f"❌ Invalid tier '{tier}'. Supported tiers: {', '.join(VALID_TIERS)}"
    if role not in PRO_STATION_MODELS:
        return False, f"❌ Invalid station role '{role}'. Canonical roles: {', '.join(sorted(PRO_STATION_MODELS.keys()))}"
    if effort and effort.strip().lower() not in VALID_EFFORT_LEVELS:
        return False, f"❌ Invalid effort level '{effort}'. Valid levels: {', '.join(VALID_EFFORT_LEVELS)}"
    return True, ""


def _write_ssot_station_model(
    ssot_file: Path,
    clean_tier: str,
    clean_role: str,
    final_model: str,
    effort: Optional[str],
) -> Tuple[bool, str]:
    ssot_data = load_ssot_metadata(ssot_file)
    tiers = ssot_data.get("tiers")
    tier_entry = tiers.get(clean_tier) if isinstance(tiers, dict) else None
    stations = tier_entry.get("stations") if isinstance(tier_entry, dict) else None
    if not isinstance(stations, dict):
        return False, f"❌ Tier '{clean_tier}' not found in station_models.json"
    entry = stations.setdefault(clean_role, {})
    entry["model"], entry["effort"] = final_model, effort
    atomic_write_json(ssot_file, ssot_data)
    return True, f"✅ Updated SSOT station '{clean_role}' to model '{final_model}' (effort: {effort or 'none'}) for tier '{clean_tier}'"


def _load_persisted_tier_doc(state_file: Path) -> Dict[str, Any]:
    if state_file.is_file():
        try:
            raw = json.loads(state_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                raw_tier = str(raw.get("tier") or "").strip().lower()
                eff_tier = raw_tier if raw_tier in VALID_TIERS else resolve_ssot_default_tier()
                return {
                    "tier": eff_tier,
                    "branch": str(raw.get("branch") or default_branch(eff_tier)),
                    "overrides": parse_overrides(raw.get("overrides")),
                    "updated_at": str(raw.get("updated_at") or datetime.now(timezone.utc).isoformat()),
                }
        except Exception:
            pass
    eff_tier = resolve_ssot_default_tier()
    return {
        "tier": eff_tier,
        "branch": default_branch(eff_tier),
        "overrides": {},
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def _write_tier_override(
    state_file: Path,
    clean_tier: str,
    clean_role: str,
    final_model: str,
    effort: Optional[str],
) -> Tuple[bool, str]:
    doc = _load_persisted_tier_doc(state_file)
    overrides = doc.setdefault("overrides", {})
    tier_map = overrides.setdefault(clean_tier, {})
    tier_map[clean_role] = final_model
    doc["updated_at"] = datetime.now(timezone.utc).isoformat()
    atomic_write_json(state_file, doc)
    return True, f"✅ Updated station '{clean_role}' override to model '{final_model}' (effort: {effort or 'none'}) for tier '{clean_tier}'"


def set_station_model(
    role: str,
    model: str,
    effort: Optional[str] = None,
    tier: str = "ultra",
    ssot_path: Optional[Path] = None,
    state_path: Optional[Path] = None,
    write_ssot: bool = False,
) -> Tuple[bool, str]:
    """Validate and persist a station model override (edge_tier.json by default, or station_models.json when write_ssot=True)."""
    clean_role, clean_tier = role.strip().lower(), tier.strip().lower()
    valid, err_msg = _validate_role_and_effort(clean_role, effort, clean_tier)
    if not valid:
        return False, err_msg
    final_model = apply_effort_to_model(model, effort)
    if write_ssot:
        ssot_file = ssot_path if ssot_path is not None else get_station_models_ssot_path()
        return _write_ssot_station_model(ssot_file, clean_tier, clean_role, final_model, effort)
    state_file = state_path if state_path is not None else get_tier_state_path()
    return _write_tier_override(state_file, clean_tier, clean_role, final_model, effort)
