"""Behavior-focused RED contract tests for Slice 3 (Issue #67, Epic #64):
`ui-audit-parser-barrel-fix` — inline `type` import specifiers, legacy default
`React` import handling, barrel re-export parsing (`extract_reexports`), and
demand-driven transitive `.ts` barrel/helper resolution in `GraphBuilder`.
"""

from pathlib import Path
import sys
from typing import Callable

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.ui_audit import graph_parser
from tools.ui_audit.graph_builder import GraphBuilder


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _get_extract_reexports() -> Callable:
    fn = getattr(graph_parser, "extract_reexports", None)
    assert callable(fn), "tools.ui_audit.graph_parser must expose extract_reexports(content)"
    return fn


# ============================================================================
# AC-1: Inline `type` Import Specifiers & Default `React` Import Handling
# ============================================================================


def test_extract_imports_strips_inline_type_and_aliased_type_specifiers() -> None:
    content = (
        'import { type LoginOutput, type Foo as Bar, realFn } from "./auth";\n\n'
        "export function handle(x: LoginOutput, y: Bar) {\n"
        "  return realFn(x, y);\n"
        "}\n"
    )
    imports = graph_parser.extract_imports(content)
    assert len(imports) == 1
    imp = imports[0]

    assert imp.source_str == "./auth"
    assert imp.imported_symbols == ["LoginOutput", "Bar", "realFn"]
    assert set(imp.used_symbols) == {"LoginOutput", "Bar", "realFn"}
    assert imp.dead_symbols == []


def test_extract_imports_multiline_mixed_type_and_value_specifiers() -> None:
    content = (
        "import {\n"
        "  type SessionUser,\n"
        "  type AuditPayload as Payload,\n"
        "  formatSession,\n"
        '} from "@/lib/auth";\n\n'
        "export function render(user: SessionUser, payload: Payload) {\n"
        "  return formatSession(user, payload);\n"
        "}\n"
    )
    imports = graph_parser.extract_imports(content)
    assert len(imports) == 1
    imp = imports[0]

    assert imp.imported_symbols == ["SessionUser", "Payload", "formatSession"]
    assert set(imp.used_symbols) == {"SessionUser", "Payload", "formatSession"}
    assert imp.dead_symbols == []


def test_extract_imports_still_flags_genuinely_unused_inline_type() -> None:
    content = (
        'import { type UnusedType, type UsedType } from "./types";\n\n'
        "export const value: UsedType = {} as UsedType;\n"
    )
    imports = graph_parser.extract_imports(content)
    assert len(imports) == 1
    imp = imports[0]

    assert imp.imported_symbols == ["UnusedType", "UsedType"]
    assert imp.used_symbols == ["UsedType"]
    assert imp.dead_symbols == ["UnusedType"]


def test_extract_imports_ignores_unused_default_react_but_flags_unused_named_hooks() -> None:
    pure_default = (
        'import React from "react";\n\n'
        "export function Badge() {\n"
        "  return <span>OK</span>;\n"
        "}\n"
    )
    default_imports = graph_parser.extract_imports(pure_default)
    assert len(default_imports) == 1
    assert default_imports[0].dead_symbols == []

    mixed_react = (
        'import React, { UnusedHook, useState } from "react";\n\n'
        "export function Counter() {\n"
        "  const [n] = useState(0);\n"
        "  return <span>{n}</span>;\n"
        "}\n"
    )
    mixed_imports = graph_parser.extract_imports(mixed_react)
    assert len(mixed_imports) == 1
    assert mixed_imports[0].dead_symbols == ["UnusedHook"]
    assert "useState" in mixed_imports[0].used_symbols


# ============================================================================
# AC-2: Barrel Re-Export Parsing (`graph_parser.extract_reexports`)
# ============================================================================


def test_extract_reexports_named_aliased_multiline_and_wildcard() -> None:
    extract_reexports = _get_extract_reexports()
    content = (
        'export { Drawer, type DrawerProps } from "./Drawer";\n'
        'export { Button as PrimaryButton } from "./Button";\n'
        "export {\n"
        "  Card,\n"
        "  type CardProps as CardConfig,\n"
        '} from "./Card";\n'
        'export * from "./EventStatusFilter";\n'
    )
    reexports = extract_reexports(content)
    by_source = {r.source_str: r for r in reexports}

    assert set(by_source.keys()) == {"./Drawer", "./Button", "./Card", "./EventStatusFilter"}

    drawer = by_source["./Drawer"]
    assert drawer.is_wildcard is False
    assert set(drawer.exported_symbols) == {"Drawer", "DrawerProps"}

    button = by_source["./Button"]
    assert button.is_wildcard is False
    assert button.exported_symbols == ["PrimaryButton"]

    card = by_source["./Card"]
    assert card.is_wildcard is False
    assert set(card.exported_symbols) == {"Card", "CardConfig"}

    wildcard = by_source["./EventStatusFilter"]
    assert wildcard.is_wildcard is True


# ============================================================================
# AC-3: Transitive `.ts` Barrel & Helper Resolution (`GraphBuilder`)
# ============================================================================


def test_graph_builder_live_barrel_resolves_named_and_wildcard_components(tmp_path: Path) -> None:
    _write(
        tmp_path / "src" / "components" / "ui" / "Drawer.tsx",
        "export function Drawer() { return <aside>Drawer</aside>; }\n",
    )
    _write(
        tmp_path / "src" / "components" / "ui" / "PhoneInput.tsx",
        "export function PhoneInput() { return <input type='tel' />; }\n",
    )
    _write(
        tmp_path / "src" / "components" / "ui" / "index.ts",
        'export { Drawer } from "./Drawer";\nexport * from "./PhoneInput";\n',
    )
    _write(
        tmp_path / "src" / "app" / "page.tsx",
        'import { Drawer, PhoneInput } from "@/components/ui";\n'
        "export default function Page() { return <><Drawer /><PhoneInput /></>; }\n",
    )

    builder = GraphBuilder(tmp_path)
    builder.build_graph()
    orphan_paths = {o.rel_path for o in builder.find_orphans()}

    assert "src/components/ui/Drawer.tsx" not in orphan_paths
    assert "src/components/ui/PhoneInput.tsx" not in orphan_paths
    assert "src/components/ui/index.ts" not in orphan_paths


def test_graph_builder_selective_named_barrel_keeps_unused_sibling_orphan(tmp_path: Path) -> None:
    _write(
        tmp_path / "src" / "components" / "ui" / "Drawer.tsx",
        "export function Drawer() { return <aside>Drawer</aside>; }\n",
    )
    _write(
        tmp_path / "src" / "components" / "ui" / "UnusedWidget.tsx",
        "export function UnusedWidget() { return <div>Unused</div>; }\n",
    )
    _write(
        tmp_path / "src" / "components" / "ui" / "index.ts",
        'export { Drawer } from "./Drawer";\nexport { UnusedWidget } from "./UnusedWidget";\n',
    )
    _write(
        tmp_path / "src" / "app" / "page.tsx",
        'import { Drawer } from "@/components/ui";\n'
        "export default function Page() { return <Drawer />; }\n",
    )

    builder = GraphBuilder(tmp_path)
    builder.build_graph()
    orphan_paths = {o.rel_path for o in builder.find_orphans()}

    assert "src/components/ui/Drawer.tsx" not in orphan_paths
    assert "src/components/ui/UnusedWidget.tsx" in orphan_paths


def test_graph_builder_unreferenced_barrel_keeps_all_targets_orphan(tmp_path: Path) -> None:
    _write(
        tmp_path / "src" / "components" / "dead" / "DeadCard.tsx",
        "export function DeadCard() { return <div>DeadCard</div>; }\n",
    )
    _write(
        tmp_path / "src" / "components" / "dead" / "DeadBanner.tsx",
        "export function DeadBanner() { return <div>DeadBanner</div>; }\n",
    )
    _write(
        tmp_path / "src" / "components" / "dead" / "index.ts",
        'export { DeadCard } from "./DeadCard";\nexport * from "./DeadBanner";\n',
    )
    _write(
        tmp_path / "src" / "app" / "page.tsx",
        "export default function Page() { return <main>Home</main>; }\n",
    )

    builder = GraphBuilder(tmp_path)
    builder.build_graph()
    orphan_paths = {o.rel_path for o in builder.find_orphans()}

    assert "src/components/dead/DeadCard.tsx" in orphan_paths
    assert "src/components/dead/DeadBanner.tsx" in orphan_paths


def test_graph_builder_multi_hop_nested_barrel_resolution(tmp_path: Path) -> None:
    _write(
        tmp_path / "src" / "components" / "ui" / "forms" / "PhoneInput.tsx",
        "export function PhoneInput() { return <input type='tel' />; }\n",
    )
    _write(
        tmp_path / "src" / "components" / "ui" / "forms" / "index.ts",
        'export { PhoneInput } from "./PhoneInput";\n',
    )
    _write(
        tmp_path / "src" / "components" / "ui" / "index.ts",
        'export * from "./forms";\n',
    )
    _write(
        tmp_path / "src" / "app" / "page.tsx",
        'import { PhoneInput } from "@/components/ui";\n'
        "export default function Page() { return <PhoneInput />; }\n",
    )

    builder = GraphBuilder(tmp_path)
    builder.build_graph()
    orphan_paths = {o.rel_path for o in builder.find_orphans()}

    assert "src/components/ui/forms/PhoneInput.tsx" not in orphan_paths


def test_graph_builder_ts_helper_inside_components_links_imported_tsx(tmp_path: Path) -> None:
    _write(
        tmp_path / "src" / "components" / "widgets" / "LiveWidget.tsx",
        "export function LiveWidget() { return <section>Live</section>; }\n",
    )
    _write(
        tmp_path / "src" / "components" / "widgets" / "registry.ts",
        'import { LiveWidget } from "./LiveWidget";\n'
        "export const WIDGETS = { live: LiveWidget };\n",
    )
    _write(
        tmp_path / "src" / "app" / "page.tsx",
        'import { WIDGETS } from "@/components/widgets/registry";\n'
        "export default function Page() { const W = WIDGETS.live; return <W />; }\n",
    )

    builder = GraphBuilder(tmp_path)
    builder.build_graph()
    orphan_paths = {o.rel_path for o in builder.find_orphans()}

    assert "src/components/widgets/LiveWidget.tsx" not in orphan_paths
    assert "src/components/widgets/registry.ts" not in orphan_paths


def test_graph_builder_cyclic_barrels_terminate_safely_and_resolve_live_leaf(tmp_path: Path) -> None:
    _write(
        tmp_path / "src" / "components" / "cycle" / "a" / "LiveLeaf.tsx",
        "export function LiveLeaf() { return <span>Leaf</span>; }\n",
    )
    _write(
        tmp_path / "src" / "components" / "cycle" / "a" / "index.ts",
        'export * from "../b";\nexport { LiveLeaf } from "./LiveLeaf";\n',
    )
    _write(
        tmp_path / "src" / "components" / "cycle" / "b" / "index.ts",
        'export * from "../a";\n',
    )
    _write(
        tmp_path / "src" / "app" / "page.tsx",
        'import { LiveLeaf } from "@/components/cycle/b";\n'
        "export default function Page() { return <LiveLeaf />; }\n",
    )

    builder = GraphBuilder(tmp_path)
    builder.build_graph()
    orphan_paths = {o.rel_path for o in builder.find_orphans()}

    assert "src/components/cycle/a/LiveLeaf.tsx" not in orphan_paths
