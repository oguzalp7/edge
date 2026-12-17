"""Regression tests for Issue #28: POSIX rel_path normalization on Windows.

Verifies that:
1. FileScanner emits POSIX forward-slash rel_path values (never backslashes).
2. index_test_file stores POSIX forward-slash paths in test_index.
3. RadarScanner.scan_core(file_paths=...) matches scoped paths whether passed
   with POSIX forward slashes or Windows backslashes.
4. RadarScanner.scan_core() detects RULE-ACTION-DB-LEAK in src/actions/*.ts
   without being skipped by Windows backslash path separators.
"""

from collections import defaultdict
from pathlib import Path

from tools.audit.scanner import FileScanner
from tools.audit.scanner_helpers import index_test_file
from tools.radar.scanner import RadarScanner


def test_file_scanner_emits_posix_rel_path(tmp_path: Path) -> None:
    target = tmp_path / "src" / "core" / "a.ts"
    target.parent.mkdir(parents=True)
    target.write_text("export const value = 1;\n", encoding="utf-8")

    summary = FileScanner().scan(tmp_path / "src")

    assert len(summary.file_results) == 1
    rel_path = summary.file_results[0].rel_path
    assert rel_path == "src/core/a.ts"
    assert "\\" not in rel_path


def test_index_test_file_stores_posix_paths(tmp_path: Path) -> None:
    test_file = tmp_path / "tests" / "core" / "alpha.test.ts"
    test_file.parent.mkdir(parents=True)
    test_file.write_text("test('alpha', () => {});\n", encoding="utf-8")

    test_index: dict[str, list[str]] = defaultdict(list)
    index_test_file(test_index, test_file, tmp_path, FileScanner.GENERIC_STEMS)

    assert "alpha" in test_index
    assert "core/alpha" in test_index
    all_indexed_paths = [p for paths in test_index.values() for p in paths]
    assert all_indexed_paths
    assert set(all_indexed_paths) == {"tests/core/alpha.test.ts"}
    assert all("\\" not in p for p in all_indexed_paths)


def test_radar_scan_core_scoped_file_paths_accepts_posix_and_backslash(tmp_path: Path) -> None:
    core_dir = tmp_path / "src" / "core"
    core_dir.mkdir(parents=True)
    (core_dir / "a.ts").write_text(
        "export function getId(u?: { id: string }): string {\n"
        "    return u!.id;\n"
        "}\n",
        encoding="utf-8",
    )
    (core_dir / "b.ts").write_text(
        "export function cast(x: unknown) {\n"
        "    return x as any;\n"
        "}\n",
        encoding="utf-8",
    )

    scanner = RadarScanner(tmp_path)

    posix_items = scanner.scan_core(file_paths=["src/core/a.ts"])
    posix_ts = [i for i in posix_items if i.rule_id.startswith("RULE-TS-")]
    assert len(posix_ts) >= 1
    assert {i.file_path for i in posix_ts} == {"src/core/a.ts"}

    backslash_items = scanner.scan_core(file_paths=["src\\core\\a.ts"])
    backslash_ts = [i for i in backslash_items if i.rule_id.startswith("RULE-TS-")]
    assert len(backslash_ts) >= 1
    assert {i.file_path for i in backslash_ts} == {"src/core/a.ts"}


def test_radar_scan_core_detects_action_sql_leak_with_posix_path(tmp_path: Path) -> None:
    action_file = tmp_path / "src" / "actions" / "users.ts"
    action_file.parent.mkdir(parents=True)
    action_file.write_text(
        '"use server";\n'
        'import { db } from "@/db";\n'
        "\n"
        "export async function createUser(name: string) {\n"
        "    return db.insert({ name });\n"
        "}\n",
        encoding="utf-8",
    )

    items = RadarScanner(tmp_path).scan_core()
    leak_items = [i for i in items if i.rule_id == "RULE-ACTION-DB-LEAK"]

    assert len(leak_items) == 1
    assert leak_items[0].file_path == "src/actions/users.ts"
    assert "\\" not in leak_items[0].file_path
    assert leak_items[0].line_number == 5
