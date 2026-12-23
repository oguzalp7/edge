"""Shared stdlib prompt-cache hit-rate and cold-drop telemetry analyzer (seam stub).

Not imported by orchestrator_guard (zero lifecycle-hook startup impact).
"""

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Union

__all__ = [
    "SessionCacheTelemetry",
    "AggregateCacheTelemetry",
    "analyze_steps_cache_telemetry",
    "analyze_transcript_cache_telemetry",
    "aggregate_cache_telemetry",
]


@dataclass
class SessionCacheTelemetry:
    """Deterministic prompt-cache hit rate and same-model cold-drop summary for one session."""

    session_id: str = ""
    role: str = ""
    turns: int = 0
    latest_tokens: int = 0
    peak_tokens: int = 0
    total_input_tokens: int = 0
    total_cache_read_tokens: int = 0
    cache_hit_rate: float = 0.0
    cold_drop_count: int = 0
    cold_drop_tokens: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "SessionCacheTelemetry":
        if not isinstance(data, dict):
            return cls()
        return cls(
            session_id=str(data.get("session_id", "")),
            role=str(data.get("role", "")),
            turns=int(data.get("turns", 0) or 0),
            latest_tokens=int(data.get("latest_tokens", 0) or 0),
            peak_tokens=int(data.get("peak_tokens", 0) or 0),
            total_input_tokens=int(data.get("total_input_tokens", 0) or 0),
            total_cache_read_tokens=int(data.get("total_cache_read_tokens", 0) or 0),
            cache_hit_rate=float(data.get("cache_hit_rate", 0.0) or 0.0),
            cold_drop_count=int(data.get("cold_drop_count", 0) or 0),
            cold_drop_tokens=int(data.get("cold_drop_tokens", 0) or 0),
        )


@dataclass
class AggregateCacheTelemetry:
    """Aggregated cache-hit and cold-drop telemetry across multiple sessions."""

    sessions_with_telemetry: int = 0
    total_turns: int = 0
    total_input_tokens: int = 0
    total_cache_read_tokens: int = 0
    cache_hit_rate: float = 0.0
    cold_drop_count: int = 0
    cold_drop_tokens: int = 0
    worst_sessions: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            **asdict(self),
            "worst_sessions": [dict(item) for item in self.worst_sessions],
        }

    @classmethod
    def from_dict(cls, data: Any) -> "AggregateCacheTelemetry":
        if not isinstance(data, dict):
            return cls()
        raw_worst = data.get("worst_sessions")
        worst = [dict(item) for item in raw_worst if isinstance(item, dict)] if isinstance(raw_worst, list) else []
        return cls(
            sessions_with_telemetry=int(data.get("sessions_with_telemetry", 0) or 0),
            total_turns=int(data.get("total_turns", 0) or 0),
            total_input_tokens=int(data.get("total_input_tokens", 0) or 0),
            total_cache_read_tokens=int(data.get("total_cache_read_tokens", 0) or 0),
            cache_hit_rate=float(data.get("cache_hit_rate", 0.0) or 0.0),
            cold_drop_count=int(data.get("cold_drop_count", 0) or 0),
            cold_drop_tokens=int(data.get("cold_drop_tokens", 0) or 0),
            worst_sessions=worst,
        )


def analyze_steps_cache_telemetry(
    steps: Iterable[Dict[str, Any]],
    session_id: str = "",
    role: str = "",
) -> SessionCacheTelemetry:
    """Analyze prompt-cache hit rate and same-model cold drops across transcript steps."""
    raise NotImplementedError("Slice 2 seam stub: analyze_steps_cache_telemetry not yet implemented")


def analyze_transcript_cache_telemetry(
    transcript_path: Union[str, Path],
    session_id: str = "",
    role: str = "",
) -> SessionCacheTelemetry:
    """Stream-scan a transcript JSONL file for cache-hit and cold-drop telemetry."""
    raise NotImplementedError("Slice 2 seam stub: analyze_transcript_cache_telemetry not yet implemented")


def aggregate_cache_telemetry(
    items: Sequence[SessionCacheTelemetry],
    *,
    dedup_step_keys: Optional[Any] = None,
) -> AggregateCacheTelemetry:
    """Aggregate session cache telemetry and rank top <= 3 worst sessions."""
    raise NotImplementedError("Slice 2 seam stub: aggregate_cache_telemetry not yet implemented")
