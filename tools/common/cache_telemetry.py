"""
Shared stdlib prompt-cache hit-rate and same-model cold-drop telemetry analyzer.
@intent Compute deterministic session and aggregate cache-hit rates and cold-drop telemetry without hook startup impact
@concepts cache-cold-drop-telemetry
@invariants [INV-BRIGADE-OMIT-EMPTY]
"""

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple, Union

__all__ = [
    "SessionCacheTelemetry",
    "AggregateCacheTelemetry",
    "analyze_steps_cache_telemetry",
    "analyze_transcript_cache_telemetry",
    "aggregate_cache_telemetry",
    "analyze_sessions_cache_telemetry",
]

_COLD_DROP_MIN_TOKENS: int = 10_000
_COLD_DROP_CACHE_RATIO: float = 0.1
_COLD_DROP_COMPACT_GUARD_RATIO: float = 0.5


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


def _parse_nonneg_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    return None


def _parse_step_index(raw_idx: Any) -> Optional[int]:
    if raw_idx is None or isinstance(raw_idx, bool):
        return None
    return raw_idx if isinstance(raw_idx, int) else None


def _extract_step_usage(step: Any) -> Optional[Tuple[int, int, str, Optional[int], str]]:
    if not isinstance(step, dict):
        return None
    inp = _parse_nonneg_int(step.get("input_tokens"))
    cache = _parse_nonneg_int(step.get("cache_read_tokens"))
    if inp is None and cache is None:
        return None
    inp_val = inp if inp is not None else 0
    cache_val = cache if cache is not None else 0
    if inp_val + cache_val <= 0:
        return None
    model = str(step.get("model") or "").strip().lower()
    created_at = str(step.get("created_at") or "").strip()
    return inp_val, cache_val, model, _parse_step_index(step.get("step_index")), created_at


def _is_cold_drop(prev_ctx: Optional[int], prev_model: str, model: str, inp: int, cache: int) -> bool:
    if prev_ctx is None or not model or model != prev_model:
        return False
    if prev_ctx <= _COLD_DROP_MIN_TOKENS or inp <= _COLD_DROP_MIN_TOKENS:
        return False
    return cache < (_COLD_DROP_CACHE_RATIO * prev_ctx) and inp >= (_COLD_DROP_COMPACT_GUARD_RATIO * prev_ctx)


def _is_duplicate_fork_step(
    dedup_step_keys: Optional[Set[Tuple[str, str, int, int]]],
    created_at: str,
    model: str,
    inp: int,
    cache: int,
) -> bool:
    if dedup_step_keys is None or not created_at:
        return False
    key = (created_at, model, inp, cache)
    if key in dedup_step_keys:
        return True
    dedup_step_keys.add(key)
    return False


def _compute_hit_rate(total_input: int, total_cache: int) -> float:
    denom = total_input + total_cache
    return round(total_cache / denom, 4) if denom > 0 else 0.0


def analyze_steps_cache_telemetry(
    steps: Iterable[Dict[str, Any]],
    session_id: str = "",
    role: str = "",
    *,
    dedup_step_keys: Optional[Set[Tuple[str, str, int, int]]] = None,
) -> SessionCacheTelemetry:
    """Analyze prompt-cache hit rate and same-model cold drops across transcript steps."""
    seen_indices: Set[int] = set()
    turns = latest_tokens = peak_tokens = total_inp = total_cache = cold_drops = cold_drop_tokens = 0
    prev_ctx: Optional[int] = None
    prev_model = ""
    for step in steps:
        usage = _extract_step_usage(step)
        if usage is None:
            continue
        inp, cache, model, step_idx, created_at = usage
        if step_idx is not None:
            if step_idx in seen_indices:
                continue
            seen_indices.add(step_idx)
        ctx = inp + cache
        if not _is_duplicate_fork_step(dedup_step_keys, created_at, model, inp, cache):
            if _is_cold_drop(prev_ctx, prev_model, model, inp, cache):
                cold_drops += 1
                cold_drop_tokens += inp
            turns += 1
            latest_tokens = ctx
            peak_tokens = max(peak_tokens, ctx)
            total_inp += inp
            total_cache += cache
        prev_ctx, prev_model = ctx, model
    return SessionCacheTelemetry(
        session_id=session_id,
        role=role,
        turns=turns,
        latest_tokens=latest_tokens,
        peak_tokens=peak_tokens,
        total_input_tokens=total_inp,
        total_cache_read_tokens=total_cache,
        cache_hit_rate=_compute_hit_rate(total_inp, total_cache),
        cold_drop_count=cold_drops,
        cold_drop_tokens=cold_drop_tokens,
    )


def _iter_token_steps_from_file(path: Path) -> Iterator[Dict[str, Any]]:
    try:
        with open(path, "r", encoding="utf-8-sig", errors="ignore") as fh:
            for line in fh:
                if "input_tokens" not in line and "cache_read_tokens" not in line:
                    continue
                try:
                    parsed = json.loads(line)
                except Exception:
                    continue
                if isinstance(parsed, dict):
                    yield parsed
    except OSError:
        return


def analyze_transcript_cache_telemetry(
    transcript_path: Union[str, Path],
    session_id: str = "",
    role: str = "",
) -> SessionCacheTelemetry:
    """Stream-scan a transcript JSONL file for cache-hit and cold-drop telemetry."""
    path = Path(transcript_path)
    if not path.is_file():
        return SessionCacheTelemetry(session_id=session_id, role=role)
    return analyze_steps_cache_telemetry(_iter_token_steps_from_file(path), session_id=session_id, role=role)


def _worst_session_entry(item: SessionCacheTelemetry) -> Dict[str, Any]:
    return {
        "session_id": item.session_id,
        "role": item.role,
        "turns": item.turns,
        "latest_tokens": item.latest_tokens,
        "cache_hit_rate": item.cache_hit_rate,
        "cold_drop_count": item.cold_drop_count,
        "cold_drop_tokens": item.cold_drop_tokens,
    }


def aggregate_cache_telemetry(
    items: Sequence[SessionCacheTelemetry],
    *,
    dedup_step_keys: Optional[Any] = None,
) -> AggregateCacheTelemetry:
    """Aggregate session cache telemetry and rank top <= 3 worst sessions."""
    _ = dedup_step_keys
    active = [item for item in items if item.turns > 0]
    total_turns = sum(i.turns for i in active)
    total_inp = sum(i.total_input_tokens for i in active)
    total_cache = sum(i.total_cache_read_tokens for i in active)
    cold_drops = sum(i.cold_drop_count for i in active)
    cold_tokens = sum(i.cold_drop_tokens for i in active)
    ranked = sorted(active, key=lambda i: (-i.cold_drop_tokens, i.cache_hit_rate, i.session_id))
    return AggregateCacheTelemetry(
        sessions_with_telemetry=len(active),
        total_turns=total_turns,
        total_input_tokens=total_inp,
        total_cache_read_tokens=total_cache,
        cache_hit_rate=_compute_hit_rate(total_inp, total_cache),
        cold_drop_count=cold_drops,
        cold_drop_tokens=cold_tokens,
        worst_sessions=[_worst_session_entry(i) for i in ranked[:3]],
    )


def analyze_sessions_cache_telemetry(
    session_ids: Sequence[str],
    sessions_steps: Dict[str, List[Dict[str, Any]]],
    session_roles: Optional[Dict[str, str]] = None,
) -> AggregateCacheTelemetry:
    """Analyze multiple in-memory sessions with cross-session fork-prefix deduplication."""
    seen_fork_keys: Set[Tuple[str, str, int, int]] = set()
    roles_map = session_roles or {}
    items = [
        analyze_steps_cache_telemetry(
            sessions_steps.get(sid, []),
            session_id=sid,
            role=str(roles_map.get(sid) or ""),
            dedup_step_keys=seen_fork_keys,
        )
        for sid in session_ids
    ]
    return aggregate_cache_telemetry(items, dedup_step_keys=seen_fork_keys)
