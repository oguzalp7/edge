"""
Privacy tier enforcement, deterministic node anonymization, and PII/secret scrubbing.
@intent Enforce raw-compact vs redacted-packet boundaries before writing federated telemetry
@concepts privacy-scrubber, zero-pii
"""

import hashlib
import re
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

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]+")
_GH_TOKEN_RE = re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{10,}\b")
_SK_TOKEN_RE = re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{10,}\b")
_ENV_SECRET_RE = re.compile(
    r"(?i)\b(?:GITHUB_TOKEN|GH_TOKEN|OPENAI_API_KEY|API_KEY|SECRET_KEY)\s*=\s*[^\s,;\"']+"
)
_WIN_HOME_RE = re.compile(r"(?i)[A-Z]:\\+Users\\+[^\\\s\"',;]+")
_UNIX_HOME_RE = re.compile(r"/(?:Users|home)/[^/\s\"',;]+")


def _validate_privacy_tier(privacy_tier: str) -> None:
    """Ensure `privacy_tier` is one of the supported contract tiers."""
    if privacy_tier not in PRIVACY_TIERS:
        raise ValueError(f"Unknown privacy_tier: {privacy_tier!r}")


def anonymize_node_id(node_id: str) -> str:
    """Return deterministic `node-<sha256(node_id)[:8]>` identifier without leaking PII."""
    digest = hashlib.sha256(node_id.encode("utf-8")).hexdigest()[:8]
    return f"node-{digest}"


def scrub_text(text: str, privacy_tier: str = "redacted-packet") -> str:
    """Scrub emails, secrets/tokens, and OS home paths according to `privacy_tier`."""
    _validate_privacy_tier(privacy_tier)
    if privacy_tier == "raw-compact":
        return text

    scrubbed = _EMAIL_RE.sub("[EMAIL]", text)
    scrubbed = _BEARER_RE.sub("Bearer [REDACTED]", scrubbed)
    scrubbed = _GH_TOKEN_RE.sub("[SECRET]", scrubbed)
    scrubbed = _SK_TOKEN_RE.sub("[SECRET]", scrubbed)
    scrubbed = _ENV_SECRET_RE.sub("[SECRET]", scrubbed)
    scrubbed = _WIN_HOME_RE.sub("[USER_PATH]", scrubbed)
    scrubbed = _UNIX_HOME_RE.sub("[USER_PATH]", scrubbed)
    return scrubbed


def _scrub_value(value: Any, privacy_tier: str) -> Any:
    """Recursively copy and scrub JSON-compatible values without mutating inputs."""
    if isinstance(value, str):
        return scrub_text(value, privacy_tier=privacy_tier)
    if isinstance(value, list):
        return [_scrub_value(item, privacy_tier) for item in value]
    if isinstance(value, dict):
        return {str(k): _scrub_value(v, privacy_tier) for k, v in value.items()}
    return value


def scrub_record(
    record: Dict[str, Any],
    privacy_tier: str = "redacted-packet",
    *,
    node_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Return a sanitized copy of a JSONL telemetry record for the requested `privacy_tier`."""
    _validate_privacy_tier(privacy_tier)
    out = _scrub_value(record, privacy_tier)
    if not isinstance(out, dict):
        raise ValueError("scrub_record input must be a dictionary")

    effective_node_id = node_id if node_id is not None else record.get("node_id")
    if isinstance(effective_node_id, str) and effective_node_id:
        if privacy_tier == "redacted-packet":
            out["node_id"] = anonymize_node_id(effective_node_id)
        else:
            out.setdefault("node_id", effective_node_id)
    return out
