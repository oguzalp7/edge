"""Atomic cross-project factory inbox persistence and noise pruning."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional, Set, Tuple

from tools.distill.inbox_filter import (
    PRUNE_REASONS,
    _classify_noise_reason,
    classify_prune_reason,
    compute_signal_fingerprint,
    match_project_scope,
)
from tools.distill.state_io import (
    _default_factory_inbox_path,
    _is_ephemeral_test_path,
    _save_json_atomic,
    _strip_control_and_ansi,
)


def _matches_resolve_selector(
    rec: Dict[str, Any],
    id_set: Set[str],
    project: Optional[str],
    resolve_all: bool,
) -> bool:
    if rec.get("resolved", False):
        return False
    if resolve_all:
        return True
    if id_set and str(rec.get("signal_id", "")) in id_set:
        return True
    clean_project = (project or "").strip()
    return bool(clean_project and match_project_scope(str(rec.get("source_project", "")), clean_project))


class FactoryInbox:
    """Silent inbox queueing harness signals during PROJECT_MODE runs."""

    def __init__(self, inbox_file_override: Optional[Path] = None):
        if inbox_file_override:
            self.inbox_file = Path(inbox_file_override).resolve()
        else:
            facade = sys.modules.get("tools.distill.state")
            path_fn = getattr(facade, "_default_factory_inbox_path", _default_factory_inbox_path) if facade else _default_factory_inbox_path
            self.inbox_file = path_fn()

    def load_signals(self) -> List[Dict[str, Any]]:
        if not self.inbox_file.exists():
            return []
        try:
            signals = json.loads(self.inbox_file.read_text(encoding="utf-8")).get("signals", [])
            for rec in signals:
                if isinstance(rec, dict):
                    rec.setdefault("affected_nodes", [])
                    rec.setdefault("priority", "normal")
            return signals
        except Exception:
            return []

    def _build_signal_record(self, raw: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
        kind = str(raw.get("kind", "HARNESS_FRICTION"))
        role_or_tool = str(raw.get("role_or_tool", ""))
        summary = _strip_control_and_ansi(str(raw.get("summary", "")))
        fp = compute_signal_fingerprint(kind, role_or_tool, summary)
        nodes = list(raw.get("affected_nodes") or [])
        node_id = str(raw.get("node_id") or "").strip()
        if node_id and node_id not in nodes:
            nodes.append(node_id)
        priority = "high" if len(nodes) >= 2 else str(raw.get("priority") or "normal")
        record = {
            "signal_id": raw.get("signal_id") or f"SIG-INBOX-{fp[:8].upper()}",
            "fingerprint": fp,
            "kind": kind,
            "source_project": str(raw.get("source_project", "")),
            "role_or_tool": role_or_tool,
            "summary": summary,
            "created_at": raw.get("created_at") or datetime.now(timezone.utc).isoformat(),
            "resolved": bool(raw.get("resolved", False)),
            "affected_nodes": nodes,
            "priority": priority,
        }
        return record, fp

    def _is_default_prod_inbox(self) -> bool:
        facade = sys.modules.get("tools.distill.state")
        path_fn = getattr(facade, "_default_factory_inbox_path", _default_factory_inbox_path) if facade else _default_factory_inbox_path
        is_prod = hasattr(path_fn, "assert_called") or ("EDGE_DISTILL_FACTORY_INBOX_FILE" not in os.environ)
        return is_prod and (self.inbox_file.resolve() == path_fn().resolve())

    def _should_drop_on_ingest(self, raw: Dict[str, Any], is_default_prod: bool) -> bool:
        if is_default_prod and _is_ephemeral_test_path(str(raw.get("source_project", ""))):
            return True
        kind = str(raw.get("kind", "HARNESS_FRICTION"))
        role_or_tool = str(raw.get("role_or_tool", ""))
        summary = str(raw.get("summary", ""))
        return _classify_noise_reason(
            kind,
            role_or_tool,
            summary,
            drop_exit_zero=True,
            drop_benign_tools=True,
            drop_project_stack=False,
        ) is not None

    def _merge_existing_signal(self, existing_rec: Dict[str, Any], new_rec: Dict[str, Any]) -> bool:
        nodes = existing_rec.setdefault("affected_nodes", [])
        changed = False
        for node in new_rec.get("affected_nodes", []):
            if node and node not in nodes:
                nodes.append(node)
                changed = True
        if len(nodes) >= 2 and existing_rec.get("priority") != "high":
            existing_rec["priority"] = "high"
            changed = True
        return changed

    def append_signals(self, raw_signals: List[Dict[str, Any]]) -> int:
        existing = self.load_signals()
        existing_by_fp = {s.get("fingerprint"): s for s in existing if s.get("fingerprint")}
        is_default_prod = self._is_default_prod_inbox()
        added, modified = 0, False
        for raw in raw_signals:
            if self._should_drop_on_ingest(raw, is_default_prod):
                continue
            record, fp = self._build_signal_record(raw)
            if fp not in existing_by_fp:
                existing.append(record)
                existing_by_fp[fp] = record
                added += 1
            elif self._merge_existing_signal(existing_by_fp[fp], record):
                modified = True
        if added > 0 or modified or not self.inbox_file.exists():
            _save_json_atomic(self.inbox_file, {"signals": existing})
        return added

    def load_pending(self) -> List[Dict[str, Any]]:
        return [s for s in self.load_signals() if not s.get("resolved", False)]

    def clear(self) -> None:
        _save_json_atomic(self.inbox_file, {"signals": []})

    def resolve_all(self) -> None:
        signals = self.load_signals()
        for s in signals:
            s["resolved"] = True
        _save_json_atomic(self.inbox_file, {"signals": signals})

    def resolve_signals(
        self,
        signal_ids: Optional[List[str]] = None,
        project: Optional[str] = None,
        resolve_all: bool = False,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        records = self.load_signals()
        id_set = {str(sid).strip() for sid in (signal_ids or []) if sid}
        matched_ids: List[str] = []
        for rec in records:
            if _matches_resolve_selector(rec, id_set, project, resolve_all):
                matched_ids.append(str(rec.get("signal_id", "")))
                if not dry_run:
                    rec["resolved"] = True
        remaining = sum(1 for rec in records if not rec.get("resolved", False))
        if dry_run:
            remaining -= len(matched_ids)
        elif matched_ids:
            _save_json_atomic(self.inbox_file, {"signals": records})
        return {
            "dry_run": dry_run,
            "resolved": len(matched_ids),
            "remaining_pending": remaining,
            "signal_ids": matched_ids,
        }

    def prune(
        self,
        drop_exit_zero: bool = True,
        drop_benign_tools: bool = True,
        drop_ephemeral: bool = True,
        drop_project_stack: bool = False,
        deduplicate: bool = True,
        project: Optional[str] = None,
        resolved_only: bool = False,
        max_age_days: Optional[int] = None,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        records, counts = self.load_signals(), {reason: 0 for reason in PRUNE_REASONS}
        opts = {
            "drop_exit_zero": drop_exit_zero,
            "drop_benign_tools": drop_benign_tools,
            "drop_ephemeral": drop_ephemeral,
            "drop_project_stack": drop_project_stack,
            "deduplicate": deduplicate,
            "resolved_only": resolved_only,
            "max_age_days": max_age_days,
        }
        now, kept, seen_fps = datetime.now(timezone.utc), [], set()
        for rec in records:
            fp = compute_signal_fingerprint(str(rec.get("kind", "HARNESS_FRICTION")), str(rec.get("role_or_tool", "")), str(rec.get("summary", "")))
            if project is not None and not match_project_scope(str(rec.get("source_project", "")), project):
                kept.append(rec)
                seen_fps.add(fp)
                continue
            reason = classify_prune_reason(rec, fp, seen_fps, opts, now)
            if reason:
                counts[reason] += 1
            else:
                kept.append(rec)
                seen_fps.add(fp)
        removed = len(records) - len(kept)
        if not dry_run and removed > 0:
            _save_json_atomic(self.inbox_file, {"signals": kept})
        return {"before": len(records), "after": len(kept), "removed": removed, "removed_by_reason": counts, "dry_run": dry_run}
