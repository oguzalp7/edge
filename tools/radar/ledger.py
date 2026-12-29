import json
import math
from pathlib import Path
from typing import List, Dict, Any, Optional, Set
from datetime import datetime, timezone
from collections import defaultdict

from .models import LedgerItem, ChannelSummary, Track, FindingStatus, FindingSeverity


class LedgerEngine:
    def __init__(self, repo_path: Path):
        self.repo_path = repo_path
        self.ledger_dir = repo_path / ".edge" / "ledger"
        self.ledger_dir.mkdir(parents=True, exist_ok=True)

    def _channel_file(self, track: str) -> Path:
        return self.ledger_dir / f"{track}.json"

    def load_channel(self, track: str) -> List[LedgerItem]:
        file_path = self._channel_file(track)
        if not file_path.exists():
            return []
        try:
            data = json.loads(file_path.read_text(encoding="utf-8"))
            return [LedgerItem.from_dict(item) for item in data.get("items", [])]
        except Exception:
            return []

    def sync_channel(
        self,
        track: str,
        detected_items: List[LedgerItem],
        scanned_files: Optional[List[str]] = None
    ) -> ChannelSummary:
        """
        Idempotently merges newly detected items into the track ledger.
        - Existing open items found again -> updates last_seen_at
        - New items -> added with status=OPEN, first_seen_at=now
        - Items belonging to scanned_files that are NO LONGER detected -> status=RESOLVED
        """
        existing_items = {item.fingerprint: item for item in self.load_channel(track)}
        now_iso = datetime.now(timezone.utc).isoformat()

        # Update or add current detected items
        detected_fps = set()
        for item in detected_items:
            fp = item.fingerprint
            detected_fps.add(fp)
            if fp in existing_items:
                existing = existing_items[fp]
                existing.last_seen_at = now_iso
                existing.details = item.details
                existing.line_number = item.line_number
                # If previously resolved/ignored but reappeared, re-open
                if existing.status == FindingStatus.RESOLVED:
                    existing.status = FindingStatus.OPEN
                    existing.resolved_at = None
            else:
                item.first_seen_at = now_iso
                item.last_seen_at = now_iso
                existing_items[fp] = item

        # Auto-resolve items in scanned files or pointing to files deleted from disk
        self._auto_resolve_stale(existing_items, detected_fps, scanned_files, now_iso)

        all_items = list(existing_items.values())

        # Sort: OPEN first (by severity: CRITICAL > WARNING > ADVISORY), then RESOLVED
        sev_rank = {FindingSeverity.CRITICAL: 0, FindingSeverity.WARNING: 1, FindingSeverity.ADVISORY: 2}
        all_items.sort(key=lambda x: (0 if x.status == FindingStatus.OPEN else 1, sev_rank.get(x.severity, 3), x.file_path))

        # Calculate metrics
        open_items = [i for i in all_items if i.status == FindingStatus.OPEN]
        crit_count = sum(1 for i in open_items if i.severity == FindingSeverity.CRITICAL)
        warn_count = sum(1 for i in open_items if i.severity == FindingSeverity.WARNING)
        adv_count = sum(1 for i in open_items if i.severity == FindingSeverity.ADVISORY)
        res_count = sum(1 for i in all_items if i.status == FindingStatus.RESOLVED)

        # Smooth exponential debt curve preserves monotonic sensitivity at high debt without a 10.0 floor
        debt_points = round((crit_count * 6.0) + (warn_count * 2.5) + (adv_count * 0.5), 1)
        health_score = 100.0 if debt_points <= 0.0 else round(100.0 * math.exp(-debt_points / 200.0), 2)

        # Macro pattern detection: group by rule_id
        macro_patterns = self._detect_macro_patterns(open_items)

        summary = ChannelSummary(
            track=track,
            health_score=health_score,
            total_open=len(open_items),
            critical_count=crit_count,
            warning_count=warn_count,
            advisory_count=adv_count,
            resolved_count=res_count,
            debt_points=debt_points,
            macro_patterns=macro_patterns,
            items=all_items,
        )

        # Write channel file
        self._channel_file(track).write_text(json.dumps(summary.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        return summary

    def _auto_resolve_stale(
        self,
        existing_items: Dict[str, LedgerItem],
        detected_fps: Set[str],
        scanned_files: Optional[List[str]],
        now_iso: str,
    ) -> None:
        """Resolve open items whose file was scanned cleanly or deleted from disk."""
        scanned_set = set(scanned_files) if scanned_files else set()
        for fp, item in existing_items.items():
            if fp in detected_fps or item.status != FindingStatus.OPEN:
                continue
            was_scanned = item.file_path in scanned_set
            file_deleted = bool(item.file_path) and not (self.repo_path / item.file_path).exists()
            if was_scanned or file_deleted:
                item.status = FindingStatus.RESOLVED
                item.resolved_at = now_iso

    def _detect_macro_patterns(self, open_items: List[LedgerItem]) -> List[str]:
        """Detects systemic recurring smells across 3+ files."""
        rule_groups = defaultdict(list)
        for item in open_items:
            rule_groups[item.rule_id].append(item.file_path)

        patterns = []
        for rule_id, files in rule_groups.items():
            distinct_files = set(files)
            if len(distinct_files) >= 3:
                patterns.append(
                    f"Macro Pattern [{rule_id}]: {len(distinct_files)} files share this debt. (Candidate for new gate/lint rule or shared primitive)."
                )
        return patterns

    def update_meta_index(self, summaries: Dict[str, ChannelSummary]) -> Dict[str, Any]:
        """Generates unified meta.json dashboard across all channels."""
        now_iso = datetime.now(timezone.utc).isoformat()
        total_open = sum(s.total_open for s in summaries.values())
        total_debt_points = round(sum(s.debt_points for s in summaries.values()), 1)
        avg_health = sum(s.health_score for s in summaries.values()) / max(1, len(summaries))

        meta = {
            "updated_at": now_iso,
            "overall_health_score": round(avg_health, 1),
            "total_open_findings": total_open,
            "total_debt_points": total_debt_points,
            "channels": {
                k: {
                    "health_score": round(v.health_score, 2),
                    "debt_points": round(v.debt_points, 1),
                    "open": v.total_open,
                    "resolved_count": v.resolved_count,
                    "critical": v.critical_count,
                    "warning": v.warning_count,
                    "macro_patterns_count": len(v.macro_patterns),
                }
                for k, v in summaries.items()
            },
            "systemic_macro_patterns": [p for s in summaries.values() for p in s.macro_patterns],
        }

        (self.ledger_dir / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        return meta
