"""RED runtime & AST hygiene tests for Slice D3:
- [INV-ORCH-HOOK-LATENCY]: Removing `builtins.MagicMock` and `unittest.mock` from
  `tools/brigade/orchestrator_guard.py` so production hook startup stays lean and clean.
"""

import ast
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools.brigade import orchestrator_guard as guard


def test_d3_clean_subprocess_import_loads_no_unittest_and_no_builtins_magicmock() -> None:
    """Importing tools.brigade.orchestrator_guard in a clean subprocess must not load unittest or patch builtins."""
    probe = (
        "import builtins, json, sys; "
        "import tools.brigade.orchestrator_guard as og; "
        "unittest_mods = sorted(m for m in sys.modules if m == 'unittest' or m.startswith('unittest.')); "
        "print(json.dumps({"
        "'has_unittest': 'unittest' in sys.modules, "
        "'has_unittest_mock': 'unittest.mock' in sys.modules, "
        "'unittest_mods': unittest_mods, "
        "'has_builtin_magicmock': hasattr(builtins, 'MagicMock'), "
        "'exports_ok': all(hasattr(og, n) for n in ('handle_pre_tool', 'handle_post_tool', 'handle_pre_invocation', 'detect_session_role', 'StationStore', 'StationSelector', 'main'))"
        "}))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        check=True,
    )
    data: Dict[str, Any] = json.loads(proc.stdout.strip())

    assert data["has_unittest"] is False, f"unittest must not be imported: {data['unittest_mods']}"
    assert data["has_unittest_mock"] is False, f"unittest.mock must not be imported: {data['unittest_mods']}"
    assert data["unittest_mods"] == [], f"Unexpected unittest submodules loaded: {data['unittest_mods']}"
    assert data["has_builtin_magicmock"] is False, "builtins.MagicMock must not be attached at runtime"
    assert data["exports_ok"] is True, "Core orchestrator_guard exports must remain available"


def test_d3_ast_hygiene_no_unittest_builtins_or_magicmock_in_orchestrator_guard() -> None:
    """Static AST check: orchestrator_guard.py must have zero imports/references to unittest, builtins, or MagicMock."""
    guard_path = ROOT_DIR / "tools" / "brigade" / "orchestrator_guard.py"
    assert guard_path.is_file(), f"Missing guard facade: {guard_path}"

    tree = ast.parse(guard_path.read_text(encoding="utf-8"), filename=str(guard_path))
    forbidden_modules = {"unittest", "builtins"}
    forbidden_symbols = {"MagicMock", "builtins", "unittest"}

    bad_imports: List[str] = []
    bad_refs: List[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".")[0]
                if root_mod in forbidden_modules:
                    bad_imports.append(f"line {node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            root_mod = mod.split(".")[0]
            if root_mod in forbidden_modules:
                bad_imports.append(f"line {node.lineno}: from {mod} import ...")
            for alias in node.names:
                if alias.name in forbidden_symbols or (alias.asname in forbidden_symbols):
                    bad_refs.append(f"line {node.lineno}: import symbol {alias.name}")
        elif isinstance(node, ast.Name) and node.id in forbidden_symbols:
            bad_refs.append(f"line {node.lineno}: name {node.id}")
        elif isinstance(node, ast.Attribute) and node.attr in forbidden_symbols:
            bad_refs.append(f"line {node.lineno}: attr .{node.attr}")

    assert bad_imports == [], f"Forbidden imports in orchestrator_guard.py: {bad_imports}"
    assert bad_refs == [], f"Forbidden symbol references in orchestrator_guard.py: {bad_refs}"


def test_d3_orchestrator_guard_core_entrypoints_and_dispatch_preserved(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Core hook entrypoints and public facade symbols remain callable and intact."""
    expected_callables = (
        "handle_pre_tool",
        "handle_post_tool",
        "handle_pre_invocation",
        "detect_session_role",
        "main",
    )
    for name in expected_callables:
        assert hasattr(guard, name), f"orchestrator_guard missing callable '{name}'"
        assert callable(getattr(guard, name)), f"orchestrator_guard.{name} must be callable"

    monkeypatch.setattr(guard, "ACTIVE_STATIONS_FILE", tmp_path / "edge_active_stations.json")
    monkeypatch.delenv("EDGE_AFK", raising=False)
    monkeypatch.delenv("EDGE_AFK_MODE", raising=False)

    pre_tool_res = guard.handle_pre_tool(
        {
            "conversationId": "d3-check-1",
            "toolCall": {"name": "read_file", "args": {"Path": str(tmp_path / "README.md")}},
        }
    )
    assert isinstance(pre_tool_res, dict)
    assert pre_tool_res.get("decision") == "allow"

    pre_inv_res = guard.handle_pre_invocation(
        {
            "conversationId": "d3-check-1",
            "userMessage": "Review status",
        }
    )
    assert isinstance(pre_inv_res, dict)
