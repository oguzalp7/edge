"""
Privacy tier enforcement, deterministic node anonymization, and PII/secret scrubbing.
@intent Enforce raw-compact vs redacted-packet boundaries before writing federated telemetry
@concepts privacy-scrubber, zero-pii
"""

from typing import Any, Dict, Optional, Tuple

PRIVACY_TIERS: Tuple[str, ...] = ("raw-compact", "redacted-packet")
RAW_COMPACT_ALLOWLIST: Tuple[str, ...] = (
    "node_id",
    "session_id",
    "project_slug",
    "summary",
    "cwd",
    "timestamp",
    "event_type",
    "repo",
    "role",
    "text",
    "tool",
    "status",
)


def anonymize_node_id(node_id: str) -> str:
    """Return deterministic `node-<sha256(node_id)[:8]>` identifier without leaking PII."""
    raise NotImplementedError("anonymize_node_id is not implemented yet")


def scrub_text(text: str, privacy_tier: str = "redacted-packet") -> str:
    """Scrub emails, secrets/tokens, and OS home paths according to `privacy_tier`."""
    raise NotImplementedError("scrub_text is not implemented yet")


def scrub_record(
    record: Dict[str, Any],
    privacy_tier: str = "redacted-packet",
    *,
    node_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Return a sanitized copy of a JSONL telemetry record for the requested `privacy_tier`."""
    raise NotImplementedError("scrub_record is not implemented yet")
