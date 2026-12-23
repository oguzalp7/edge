"""Transcript scanning, <5ms tail-seek token heat measurement, and repo brigade sync (stdlib-only)."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Tuple, Union

from tools.brigade.guard.heat_policy import classify_heat_zone
from tools.brigade.guard.role_detection import extract_requested_roles, normalize_role, to_wsl_path
from tools.brigade.guard.station_models import TokenHeatRecord

_CID_FALLBACK_RE = re.compile(r'\\?["\']conversation(?:Id|_id)\\?["\']\s*:\s*\\?["\']([a-f0-9\-]+)\\?["\']')
_TOKEN_LINE_MARKERS: Tuple[bytes, ...] = (b"input_tokens", b"cache_read_tokens", b"total_tokens", b'"tokens"')
_STRUCTURED_STEP_KEYS: Tuple[str, ...] = ("step_index", "type", "source")


def _safe_json(line_str: str) -> Dict[str, Any]:
    try:
        obj = json.loads(line_str)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _coerce_nonneg_int(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int) and val >= 0:
        return val
    return None


def _extract_step_tokens(step: Dict[str, Any]) -> Optional[int]:
    inp = _coerce_nonneg_int(step.get("input_tokens"))
    cache = _coerce_nonneg_int(step.get("cache_read_tokens"))
    pair_vals = [v for v in (inp, cache) if v is not None]
    if pair_vals and sum(pair_vals) > 0:
        return sum(pair_vals)
    for key in ("total_tokens", "tokens"):
        tok = _coerce_nonneg_int(step.get(key))
        if tok is not None:
            return tok
    return 0 if pair_vals else None


def _has_token_marker(raw_line: bytes) -> bool:
    return any(marker in raw_line for marker in _TOKEN_LINE_MARKERS)


def _parse_token_bytes(raw_line: bytes) -> Optional[int]:
    step = _safe_json(raw_line.decode("utf-8", errors="ignore"))
    return _extract_step_tokens(step) if step else None


def _is_structured_jsonl_samples(samples: List[bytes]) -> bool:
    for sample in samples:
        obj = _safe_json(sample.decode("utf-8", errors="ignore"))
        if obj and any(key in obj for key in _STRUCTURED_STEP_KEYS):
            return True
    return False


def _scan_lines_for_tokens(
    complete_lines: List[bytes],
    tail_samples: List[bytes],
) -> Tuple[Optional[int], bool]:
    saw_zero = False
    for raw_line in reversed(complete_lines):
        stripped = raw_line.strip()
        if not stripped:
            continue
        if len(tail_samples) < 5:
            tail_samples.append(stripped)
        if not _has_token_marker(stripped):
            continue
        val = _parse_token_bytes(stripped)
        if val is None:
            continue
        if val > 0:
            return val, True
        saw_zero = True
    return None, saw_zero


def _plain_text_token_fallback(transcript: Path, pos: int, file_size: int) -> int:
    if pos == 0:
        try:
            return len(transcript.read_text(encoding="utf-8-sig", errors="ignore")) // 4
        except OSError:
            return file_size // 4
    return file_size // 4


def _resolve_transcript_path(transcript_path: Union[Path, str]) -> Path:
    if isinstance(transcript_path, Path) and transcript_path.exists():
        return transcript_path
    return to_wsl_path(str(transcript_path))


def _tail_seek_chunks(
    fh: Any,
    file_size: int,
    chunk_bytes: int,
    max_scan_bytes: int,
) -> Tuple[Optional[int], bool, int, bytes, List[bytes]]:
    pos, bytes_scanned, carry, saw_zero = file_size, 0, b"", False
    tail_samples: List[bytes] = []
    while pos > 0 and bytes_scanned < max_scan_bytes:
        read_size = min(chunk_bytes, pos, max_scan_bytes - bytes_scanned)
        pos -= read_size
        fh.seek(pos)
        chunk = fh.read(read_size)
        bytes_scanned += len(chunk)
        lines = (chunk + carry).split(b"\n")
        carry = lines[0] if pos > 0 else b""
        complete = lines[1:] if pos > 0 else lines
        found_val, chunk_zero = _scan_lines_for_tokens(complete, tail_samples)
        if found_val is not None:
            return found_val, True, pos, carry, tail_samples
        saw_zero = saw_zero or chunk_zero
    return None, saw_zero, pos, carry, tail_samples


def read_transcript_live_heat(
    transcript_path: Union[Path, str],
    *,
    chunk_bytes: int = 65_536,
    max_scan_bytes: int = 1_048_576,
) -> Tuple[int, bool]:
    """Read live token heat by bounded binary tail-seek from EOF (<5ms on 5MB JSONL)."""
    tp = _resolve_transcript_path(transcript_path)
    try:
        file_size = tp.stat().st_size
    except OSError:
        return 0, False
    if file_size <= 0:
        return 0, False
    try:
        with open(tp, "rb") as fh:
            found_val, saw_zero, pos, carry, tail_samples = _tail_seek_chunks(
                fh, file_size, max(1, chunk_bytes), max(1, max_scan_bytes)
            )
    except OSError:
        return 0, False
    if found_val is not None:
        return found_val, True
    if saw_zero:
        return 0, True
    if not tail_samples and carry.strip():
        tail_samples.append(carry.strip())
    if _is_structured_jsonl_samples(tail_samples):
        return 0, False
    return _plain_text_token_fallback(tp, pos, file_size), False


def _scan_parent_line(line_str: str, pending_roles: List[str], pairs: List[Tuple[str, str]]) -> None:
    if not line_str.strip():
        return
    step = _safe_json(line_str)
    for tc in step.get("tool_calls", []):
        if tc.get("name") == "invoke_subagent":
            pending_roles.extend(normalize_role(r) or r for r in extract_requested_roles(tc.get("args", {})))
    content = step.get("content", "")
    blob = content if ("conversationId" in content or "conversation_id" in content) else line_str
    if "conversationId" in blob or "conversation_id" in blob:
        for cid in _CID_FALLBACK_RE.findall(blob):
            pairs.append((cid, pending_roles.pop(0) if pending_roles else "STATION_WORKER"))


def _sum_transcript_heat(transcript: Path) -> Tuple[int, bool]:
    return read_transcript_live_heat(transcript)


def _is_safe_cid_segment(conversation_id: str) -> bool:
    cid = str(conversation_id or "").strip()
    if not cid or cid in (".", ".."):
        return False
    return not any(bad in cid for bad in (":", "/", "\\", "..", "\x00"))


class TranscriptStationScanner:
    """Scans Antigravity transcripts for station conversation IDs and token heat."""

    def __init__(self, brain_root: Path):
        self.brain_root = to_wsl_path(str(brain_root))

    def discover_session_stations(self, parent_transcript_path: Path) -> List[Tuple[str, str]]:
        parent_path = to_wsl_path(str(parent_transcript_path))
        if not parent_path.exists():
            return []
        pairs: List[Tuple[str, str]] = []
        pending_roles: List[str] = []
        try:
            for line_str in parent_path.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
                _scan_parent_line(line_str, pending_roles, pairs)
        except Exception:
            pass
        return pairs

    def calculate_subagent_heat(
        self,
        conversation_id: str,
        *,
        transcript_path: Optional[Union[Path, str]] = None,
        role: str = "",
    ) -> TokenHeatRecord:
        now_iso = datetime.now(timezone.utc).isoformat()
        if transcript_path:
            transcript = _resolve_transcript_path(transcript_path)
        else:
            if not _is_safe_cid_segment(conversation_id):
                return TokenHeatRecord(tokens=0, heat_zone="GREEN", last_calculated_at=now_iso)
            brain_root = to_wsl_path(str(self.brain_root))
            transcript = brain_root / conversation_id / ".system_generated" / "logs" / "transcript.jsonl"
        if not transcript.exists():
            return TokenHeatRecord(tokens=0, heat_zone="GREEN", last_calculated_at=now_iso)
        total_tokens, _ = read_transcript_live_heat(transcript)
        zone = classify_heat_zone(total_tokens, role=role)
        return TokenHeatRecord(tokens=total_tokens, heat_zone=zone, last_calculated_at=now_iso)


def _load_repo_brigade_data(brigade_json_path: Path) -> Dict[str, Any]:
    data: Dict[str, Any] = {}
    if brigade_json_path.exists():
        loaded = _safe_json(brigade_json_path.read_text(encoding="utf-8"))
        if loaded:
            data = loaded
    if not isinstance(data.get("stations"), dict):
        data["stations"] = {}
    return data


def _build_station_entry(canonical: str, conversation_id: str, now_iso: str, existing: Any = None, model: Optional[str] = None) -> Dict[str, Any]:
    entry: Dict[str, Any] = {"role": canonical, "conversation_id": conversation_id, "conversationId": conversation_id, "updated_at": now_iso}
    eff_model = model or (existing.get("model") if isinstance(existing, dict) else None)
    if eff_model:
        entry["model"] = str(eff_model)
    return entry


def sync_repo_brigade_station(repo_path: Union[Path, str], role: str, conversation_id: str, model: Optional[str] = None) -> bool:
    """Atomically record a persistent station mapping into <repo>/.edge/brigade.json."""
    try:
        edge_dir = Path(repo_path) / ".edge"
        edge_dir.mkdir(parents=True, exist_ok=True)
        brigade_json = edge_dir / "brigade.json"
        data = _load_repo_brigade_data(brigade_json)
        canonical = normalize_role(role) or role.strip().upper()
        data["stations"][canonical] = _build_station_entry(canonical, conversation_id, datetime.now(timezone.utc).isoformat(), data["stations"].get(canonical), model)
        tmp_path = edge_dir / f"brigade.json.tmp.{os.getpid()}"
        tmp_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_path, brigade_json)
        return True
    except Exception:
        return False
