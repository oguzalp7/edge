"""Navigation economy, guardrail gap, and rule inventory dataclasses."""

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class NavigationFrictionSignal:
    """Deterministic navigation friction and token-economy signal."""

    signal_type: str
    session_id: str
    role: str = "unknown"
    step_index: int = 0
    file_paths: List[str] = field(default_factory=list)
    count: int = 0
    metric_value: int = 0
    summary: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "NavigationFrictionSignal":
        return cls(
            signal_type=str(data["signal_type"]), session_id=str(data["session_id"]),
            role=str(data.get("role", "unknown")), step_index=int(data.get("step_index", 0)),
            file_paths=list(data.get("file_paths") or []), count=int(data.get("count", 0)),
            metric_value=int(data.get("metric_value", 0)), summary=str(data.get("summary", "")),
        )

    def to_toon(self) -> str:
        sid = self.session_id[:8] if self.session_id else "unknown"
        clean_summary = " ".join(self.summary.split())
        return f"- [NAV:{self.signal_type}] session={sid} role={self.role} step={self.step_index} count={self.count} metric={self.metric_value}: {clean_summary}"


@dataclass
class GuardrailGapSignal:
    """Deterministic unwired or missing CI/pre-commit guardrail signal."""

    gap_type: str
    source_file: str
    script_or_check: str
    summary: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "GuardrailGapSignal":
        return cls(
            gap_type=str(data["gap_type"]), source_file=str(data.get("source_file", "")),
            script_or_check=str(data.get("script_or_check", "")), summary=str(data.get("summary", "")),
        )

    def to_toon(self) -> str:
        return f"- [GUARDRAIL:{self.gap_type}] {self.source_file} ({self.script_or_check}): {self.summary}"


@dataclass
class RuleInventoryItem:
    """Line budget and session citation telemetry for a station/agent rubric file."""

    file_path: str
    line_count: int
    budget_limit: Optional[int] = None
    citation_count: int = 0
    status: str = "OK"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "RuleInventoryItem":
        return cls(
            file_path=str(data["file_path"]), line_count=int(data.get("line_count", 0)),
            budget_limit=data.get("budget_limit"), citation_count=int(data.get("citation_count", 0)),
            status=str(data.get("status", "OK")),
        )

    def to_toon(self) -> str:
        lim = str(self.budget_limit) if self.budget_limit is not None else "none"
        return f"- [RULE:{self.status}] {self.file_path} lines={self.line_count}/{lim} citations={self.citation_count}"


@dataclass
class CacheTelemetrySummary:
    """Zero-token prompt-cache hit-rate and same-model cold-drop summary for a FrictionDigest."""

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
    def from_dict(cls, data: Any) -> "CacheTelemetrySummary":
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

    @classmethod
    def from_aggregate(cls, agg: Any) -> "CacheTelemetrySummary":
        return cls.from_dict(agg.to_dict() if hasattr(agg, "to_dict") else agg)

    def to_toon(self) -> str:
        pct = self.cache_hit_rate * 100.0
        lines = [
            f"- [CACHE] sessions={self.sessions_with_telemetry} turns={self.total_turns} "
            f"hit={pct:.1f}% cache={self.total_cache_read_tokens:,} inp={self.total_input_tokens:,} "
            f"cold_drops={self.cold_drop_count} ({self.cold_drop_tokens:,} tok)"
        ]
        for item in self.worst_sessions[:3]:
            sid = str(item.get("session_id") or "")[:8] or "unknown"
            role = str(item.get("role") or "unknown")
            wpct = float(item.get("cache_hit_rate", 0.0) or 0.0) * 100.0
            cd = int(item.get("cold_drop_count", 0) or 0)
            ctok = int(item.get("cold_drop_tokens", 0) or 0)
            lines.append(f"- [CACHE:WORST] session={sid} role={role} hit={wpct:.1f}% cold_drops={cd} ({ctok:,} tok)")
        return "\n".join(lines)
