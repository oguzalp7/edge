"""
Newline-aligned cursor delta sync with chunk caps, truncation reset, and atomic `.jsonl.gz` output.
@intent Synchronize incremental JSONL deltas to the local holding bus idempotently and safely
@concepts delta-sync, pagination, atomic-state-store
@invariants [INV-BRIGADE-ATOMIC-STATE]
"""

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from tools.common.env import get_edge_home
from tools.common.fs import atomic_write_json

from .bus import LocalBusTransport
from .config import NodeConfig
from .privacy import scrub_record

MAX_CHUNK_LINES: int = 2000
MAX_CHUNK_BYTES: int = 512 * 1024
HEADER_HASH_BYTES: int = 4096


@dataclass
class FileCursor:
    """Tracked byte offset and header hash for a single JSONL telemetry source."""

    offset: int = 0
    header_sha256: str = ""
    file_size: int = 0

    def to_dict(self) -> Dict[str, Any]:
        """Serialize FileCursor into a JSON-compatible dictionary."""
        return {
            "offset": self.offset,
            "header_sha256": self.header_sha256,
            "file_size": self.file_size,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "FileCursor":
        """Deserialize FileCursor with safe defaults."""
        return cls(
            offset=int(data.get("offset", 0) or 0),
            header_sha256=str(data.get("header_sha256", "")),
            file_size=int(data.get("file_size", 0) or 0),
        )


@dataclass
class SyncResult:
    """Summary of a single `sync_deltas` execution."""

    node_id: str
    chunks_written: int = 0
    records_synced: int = 0
    bytes_written: int = 0
    chunk_paths: List[Path] = field(default_factory=list)
    reset_files: List[str] = field(default_factory=list)
    skipped_incomplete_bytes: int = 0

    def to_dict(self) -> Dict[str, Any]:
        """Serialize SyncResult into a JSON-compatible dictionary."""
        return {
            "node_id": self.node_id,
            "chunks_written": self.chunks_written,
            "records_synced": self.records_synced,
            "bytes_written": self.bytes_written,
            "chunk_paths": [str(p) for p in self.chunk_paths],
            "reset_files": list(self.reset_files),
            "skipped_incomplete_bytes": self.skipped_incomplete_bytes,
        }


def get_cursor_path(edge_home: Optional[Path] = None) -> Path:
    """Return canonical path to `sync_cursor.json` inside `edge_home` or `get_edge_home()`."""
    base = Path(edge_home) if edge_home is not None else get_edge_home()
    return base / "sync_cursor.json"


def load_cursors(cursor_path: Optional[Path] = None) -> Dict[str, FileCursor]:
    """Load persisted per-file sync cursors (keyed by `str(path.resolve())`) from `sync_cursor.json`."""
    target = Path(cursor_path) if cursor_path is not None else get_cursor_path()
    if not target.is_file():
        return {}
    payload = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        return {}
    return {
        key: FileCursor.from_dict(val)
        for key, val in payload.items()
        if isinstance(val, dict)
    }


def save_cursors(cursors: Dict[str, FileCursor], cursor_path: Optional[Path] = None) -> Path:
    """Atomically persist per-file sync cursors to `sync_cursor.json`."""
    target = Path(cursor_path) if cursor_path is not None else get_cursor_path()
    atomic_write_json(target, {key: val.to_dict() for key, val in cursors.items()})
    return target


def _resolve_start_offset(
    src_key: str,
    raw_bytes: bytes,
    header_sha: str,
    cursors: Dict[str, FileCursor],
    result: SyncResult,
) -> int:
    """Determine starting byte offset, resetting to 0 on truncation or header-hash mismatch."""
    cur = cursors.get(src_key)
    if cur is None:
        return 0
    if len(raw_bytes) < cur.offset or (cur.header_sha256 and cur.header_sha256 != header_sha):
        result.reset_files.append(src_key)
        return 0
    return cur.offset


def _scrub_aligned_lines(aligned_bytes: bytes, config: NodeConfig) -> List[str]:
    """Decode newline-aligned JSONL bytes and scrub each record per `config.privacy_tier`."""
    lines_out: List[str] = []
    for raw_line in aligned_bytes.decode("utf-8").splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        record = json.loads(stripped)
        if not isinstance(record, dict):
            continue
        scrubbed = scrub_record(record, privacy_tier=config.privacy_tier, node_id=config.node_id)
        lines_out.append(json.dumps(scrubbed, ensure_ascii=False))
    return lines_out


def _chunk_lines(lines: Sequence[str], max_lines: int, max_bytes: int) -> List[List[str]]:
    """Split serialized JSONL lines into chunks bounded by `max_lines` and `max_bytes`."""
    chunks: List[List[str]] = []
    current: List[str] = []
    current_bytes = 0

    for line in lines:
        line_bytes = len(line.encode("utf-8")) + 1
        would_exceed_lines = len(current) >= max_lines
        would_exceed_bytes = current and (current_bytes + line_bytes > max_bytes)
        if would_exceed_lines or would_exceed_bytes:
            chunks.append(current)
            current = []
            current_bytes = 0
        current.append(line)
        current_bytes += line_bytes

    if current:
        chunks.append(current)
    return chunks


def _compute_header_sha256(raw_bytes: bytes) -> str:
    """Hash the stable file prefix (first line up to HEADER_HASH_BYTES, or HEADER_HASH_BYTES)."""
    head = raw_bytes[:HEADER_HASH_BYTES]
    first_nl = head.find(b"\n")
    prefix = head[: first_nl + 1] if first_nl != -1 else head
    return hashlib.sha256(prefix).hexdigest()


def _sync_single_file(
    src: Path,
    config: NodeConfig,
    bus: LocalBusTransport,
    cursors: Dict[str, FileCursor],
    result: SyncResult,
    limits: Tuple[int, int],
) -> bool:
    """Sync one JSONL source file; return True if cursors changed."""
    if not src.is_file():
        return False
    src_key = str(src.resolve())
    raw_bytes = src.read_bytes()
    header_sha = _compute_header_sha256(raw_bytes)
    offset = _resolve_start_offset(src_key, raw_bytes, header_sha, cursors, result)

    pending = raw_bytes[offset:]
    last_nl = pending.rfind(b"\n")
    if last_nl == -1:
        result.skipped_incomplete_bytes += len(pending)
        return False

    aligned_bytes = pending[: last_nl + 1]
    result.skipped_incomplete_bytes += len(pending) - len(aligned_bytes)
    lines = _scrub_aligned_lines(aligned_bytes, config)
    stamp = time.time_ns()
    for idx, chunk in enumerate(_chunk_lines(lines, limits[0], limits[1])):
        rel_path = Path("nodes") / config.node_id / "deltas" / f"delta-{stamp}-{idx:04d}.jsonl.gz"
        out_path = bus.write_gzip_jsonl_atomic(rel_path, chunk)
        result.chunks_written += 1
        result.records_synced += len(chunk)
        result.bytes_written += out_path.stat().st_size
        result.chunk_paths.append(out_path)

    cursors[src_key] = FileCursor(
        offset=offset + len(aligned_bytes),
        header_sha256=header_sha,
        file_size=len(raw_bytes),
    )
    return True


def sync_deltas(
    config: NodeConfig,
    source_files: Sequence[Path],
    *,
    transport: Optional[LocalBusTransport] = None,
    cursor_path: Optional[Path] = None,
    max_lines: int = MAX_CHUNK_LINES,
    max_bytes: int = MAX_CHUNK_BYTES,
) -> SyncResult:
    """Sync newline-aligned JSONL deltas to the holding bus in bounded atomic `.jsonl.gz` chunks."""
    bus = transport if transport is not None else LocalBusTransport(config.bus_root)
    bus.ensure_online()
    cursors = load_cursors(cursor_path)
    result = SyncResult(node_id=config.node_id)

    cursors_changed = False
    for src in source_files:
        if _sync_single_file(Path(src), config, bus, cursors, result, (max_lines, max_bytes)):
            cursors_changed = True

    if cursors_changed:
        save_cursors(cursors, cursor_path)
    return result
