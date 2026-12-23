"""Unified role-tiered context heat thresholds SSOT (stdlib-only seam stub)."""

from dataclasses import dataclass
from typing import Optional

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


def resolve_heat_thresholds(role: str = "") -> HeatThresholds:
    """Resolve role-tiered heat thresholds (env > machine.json > defaults)."""
    raise NotImplementedError("Slice 1 seam stub: resolve_heat_thresholds not yet implemented")


def classify_heat_zone(
    tokens: int,
    role: str = "",
    thresholds: Optional[HeatThresholds] = None,
) -> str:
    """Classify token count into GREEN, YELLOW, or RED using half-open intervals."""
    raise NotImplementedError("Slice 1 seam stub: classify_heat_zone not yet implemented")
