"""Unified role-tiered context heat thresholds SSOT (stdlib-only)."""

from dataclasses import dataclass
import os
from typing import Any, Dict, Optional, Tuple

DEFAULT_WORKER_YELLOW_THRESHOLD: int = 150_000
DEFAULT_WORKER_RED_THRESHOLD: int = 250_000
DEFAULT_ORCHESTRATOR_YELLOW_THRESHOLD: int = 250_000
DEFAULT_ORCHESTRATOR_RED_THRESHOLD: int = 350_000

GREEN_HEAT_THRESHOLD: int = DEFAULT_WORKER_YELLOW_THRESHOLD
YELLOW_HEAT_THRESHOLD: int = DEFAULT_WORKER_RED_THRESHOLD

__all__ = [
    "HeatThresholds",
    "DEFAULT_WORKER_YELLOW_THRESHOLD",
    "DEFAULT_WORKER_RED_THRESHOLD",
    "DEFAULT_ORCHESTRATOR_YELLOW_THRESHOLD",
    "DEFAULT_ORCHESTRATOR_RED_THRESHOLD",
    "GREEN_HEAT_THRESHOLD",
    "YELLOW_HEAT_THRESHOLD",
    "resolve_heat_thresholds",
    "classify_heat_zone",
]


@dataclass(frozen=True)
class HeatThresholds:
    """Strict half-open context heat zone boundaries (0 < yellow < red)."""

    yellow: int
    red: int


def _parse_positive_int(raw: Any) -> Optional[int]:
    """Parse a strict positive int, rejecting bools, zero, negatives, and non-ints."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw > 0 else None
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return None
        try:
            parsed = int(stripped)
            return parsed if parsed > 0 else None
        except ValueError:
            return None
    return None


def _load_machine_heat_thresholds() -> Dict[str, Any]:
    """Lazily load optional heat_thresholds from ~/.edge/machine.json at call time."""
    try:
        from tools.common.env import load_machine_config

        cfg = load_machine_config()
        raw = getattr(cfg, "heat_thresholds", None)
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _merge_valid_pair(
    yellow_override: Optional[int],
    red_override: Optional[int],
    fallback: Tuple[int, int],
) -> Tuple[int, int]:
    """Apply optional overrides onto fallback while enforcing 0 < yellow < red."""
    y = yellow_override if yellow_override is not None else fallback[0]
    r = red_override if red_override is not None else fallback[1]
    if 0 < y < r:
        return y, r
    return fallback


def _tier_spec(role: str) -> Tuple[str, Tuple[int, int]]:
    if role.strip().upper() == "ORCHESTRATOR":
        return "orchestrator", (DEFAULT_ORCHESTRATOR_YELLOW_THRESHOLD, DEFAULT_ORCHESTRATOR_RED_THRESHOLD)
    return "worker", (DEFAULT_WORKER_YELLOW_THRESHOLD, DEFAULT_WORKER_RED_THRESHOLD)


def resolve_heat_thresholds(role: str = "") -> HeatThresholds:
    """Resolve role-tiered heat thresholds (env > machine.json > defaults)."""
    prefix, defaults = _tier_spec(role)
    cfg_map = _load_machine_heat_thresholds()
    cfg_pair = _merge_valid_pair(
        _parse_positive_int(cfg_map.get(f"{prefix}_yellow")),
        _parse_positive_int(cfg_map.get(f"{prefix}_red")),
        defaults,
    )
    env_prefix = f"EDGE_HEAT_{prefix.upper()}"
    final_y, final_r = _merge_valid_pair(
        _parse_positive_int(os.environ.get(f"{env_prefix}_YELLOW")),
        _parse_positive_int(os.environ.get(f"{env_prefix}_RED")),
        cfg_pair,
    )
    return HeatThresholds(yellow=final_y, red=final_r)


def classify_heat_zone(
    tokens: int,
    role: str = "",
    thresholds: Optional[HeatThresholds] = None,
) -> str:
    """Classify token count into GREEN, YELLOW, or RED using half-open intervals."""
    bounds = thresholds if thresholds is not None else resolve_heat_thresholds(role)
    if tokens < bounds.yellow:
        return "GREEN"
    if tokens < bounds.red:
        return "YELLOW"
    return "RED"
