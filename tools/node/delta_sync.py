"""
Newline-aligned cursor delta sync with chunk caps, truncation reset, and atomic `.jsonl.gz` output.
@intent Synchronize incremental JSONL deltas to the local holding bus idempotently and safely
@concepts delta-sync, pagination, atomic-state-store
@invariants [INV-BRIGADE-ATOMIC-STATE]
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .bus import LocalBusTransport
from .config import NodeConfig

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
        raise NotImplementedError("FileCursor.to_dict is not implemented yet")

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "FileCursor":
        """Deserialize FileCursor with safe defaults."""
        raise NotImplementedError("FileCursor.from_dict is not implemented yet")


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
        raise NotImplementedError("SyncResult.to_dict is not implemented yet")


def get_cursor_path(edge_home: Optional[Path] = None) -> Path:
    """Return canonical path to `sync_cursor.json` inside `edge_home` or `get_edge_home()`."""
    raise NotImplementedError("get_cursor_path is not implemented yet")


def load_cursors(cursor_path: Optional[Path] = None) -> Dict[str, FileCursor]:
    """Load persisted per-file sync cursors (keyed by `str(path.resolve())`) from `sync_cursor.json`."""
    raise NotImplementedError("load_cursors is not implemented yet")


def save_cursors(cursors: Dict[str, FileCursor], cursor_path: Optional[Path] = None) -> Path:
    """Atomically persist per-file sync cursors to `sync_cursor.json`."""
    raise NotImplementedError("save_cursors is not implemented yet")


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
    raise NotImplementedError("sync_deltas is not implemented yet")
