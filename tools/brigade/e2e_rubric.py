"""Deterministic 6-trigger measurable E2E triage rubric for Edge Brigade (stdlib-only)."""

import re
from typing import Any, Dict, List, Tuple

GOLDEN_JOURNEY_RULE = "append-to-existing-golden-journey"

_UI_SUFFIXES: Tuple[str, ...] = (".tsx", ".jsx", ".css", ".scss", ".sass", ".less")
_UI_MARKERS: Tuple[str, ...] = ("components/", "app/", "pages/", "styles/")
_WEB_DIR_NAMES: Tuple[str, ...] = (
    "src",
    "app",
    "pages",
    "components",
    "styles",
    "db",
    "drizzle",
    "prisma",
    "migrations",
    "migration",
)
_NON_WEB_SUFFIXES: Tuple[str, ...] = (
    ".py",
    ".pyi",
    ".md",
    ".toml",
    ".yml",
    ".yaml",
    ".txt",
    ".sh",
    ".bash",
    ".ps1",
    ".psm1",
    ".cfg",
    ".ini",
    ".rst",
)

_TRIGGER_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    (
        "money_ledger_mutation",
        re.compile(
            r"\b(?:money|billing|payment|payments|checkout|ledger|booking|bookings|"
            r"reservation|reservations|inventory|invoice|refund|payout|stripe|wallet)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "multi_actor_handoff",
        re.compile(
            r"\b(?:multi[-_\s]?actor|multi[-_\s]?session|approval\s+workflow|"
            r"webhook|callback|real[-_\s]?time|websocket|socket\.io|handoff)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "auth_abac_boundary",
        re.compile(
            r"\b(?:auth|login|logout|signin|signup|session|rbac|abac|onboarding|"
            r"middleware|permission|permissions|policy|tenant)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "db_schema_migration_tx",
        re.compile(
            r"(?:drizzle/|prisma/|migrations?/|\.sql\b|"
            r"\b(?:schema\s+migration|db\s+migration|multi[-_\s]?table\s+transaction|db\.transaction)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "client_server_state_sync",
        re.compile(
            r"\b(?:state\s+sync|optimistic\s+update|optimistic\s+rollback|cache\s+invalidation|"
            r"revalidatepath|race\s+condition|page[-_\s]?reload|hydration)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "live_production_rca",
        re.compile(
            r"\b(?:live[-_\s]?production[-_\s]?rca|production\s+rca|live\s+rca|prod\s+regression|live\s+regression)\b",
            re.IGNORECASE,
        ),
    ),
)


def _is_ui_path(raw_path: str) -> bool:
    norm = raw_path.strip().replace("\\", "/").lower()
    if any(norm.endswith(ext) for ext in _UI_SUFFIXES):
        return True
    return any(marker in norm for marker in _UI_MARKERS)


def _is_non_web_path(raw_path: str) -> bool:
    norm = raw_path.strip().replace("\\", "/").lstrip("./").lower()
    if not norm or _is_ui_path(norm):
        return False
    parts = [part for part in norm.split("/") if part]
    if any(dir_name in _WEB_DIR_NAMES for dir_name in parts[:-1]):
        return False
    return any(norm.endswith(ext) for ext in _NON_WEB_SUFFIXES)


def _all_non_web_paths(paths: List[str]) -> bool:
    return bool(paths) and all(_is_non_web_path(p) for p in paths)


def evaluate_e2e_rubric(
    paths: List[str],
    spec_text: str = "",
    diff_text: str = "",
    is_live_rca: bool = False,
) -> Dict[str, Any]:
    """Evaluate the 6 measurable E2E triggers and return a deterministic JSON-serializable verdict."""
    if _all_non_web_paths(paths):
        triggers: List[str] = ["live_production_rca"] if is_live_rca else []
    else:
        haystack = "\n".join([*(p.replace("\\", "/") for p in paths), spec_text or "", diff_text or ""])
        triggers = [name for name, pattern in _TRIGGER_PATTERNS if pattern.search(haystack)]
        if is_live_rca and "live_production_rca" not in triggers:
            triggers.append("live_production_rca")

    e2e_required = len(triggers) >= 1
    if e2e_required:
        test_tier = "PLAYWRIGHT_E2E"
    elif any(_is_ui_path(p) for p in paths):
        test_tier = "STATIC_VISUAL_ONLY"
    else:
        test_tier = "UNIT_ONLY"

    return {
        "e2e_required": e2e_required,
        "triggers": triggers,
        "test_tier": test_tier,
        "golden_journey_rule": GOLDEN_JOURNEY_RULE,
    }
