"""RED contract tests for Slice 1 Unconditional Diff-Scoped Observability Hygiene and Python Type-Annotation Gates ([AC-04], [AC-05])."""

import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools.common import run_command
from tools.gate import EdgeVerificationGate


def _git(repo: Path, *args: str) -> None:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr}"


def _init_git_repo(repo: Path, files: dict[str, str]) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Edge Test")
    for rel, content in files.items():
        fp = repo / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "--no-gpg-sign", "-m", "chore: baseline")


def _commit_files(repo: Path, files: dict[str, str], msg: str) -> None:
    for rel, content in files.items():
        fp = repo / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "--no-gpg-sign", "-m", msg)


# =============================================================================
# [AC-05] Shared Diff-Line Helper (tools/gate_git.py)
# =============================================================================


def test_ac05_get_changed_lines_by_file_parses_diff_hunks_and_untracked_files(tmp_path: Path) -> None:
    from tools import gate_git

    assert hasattr(gate_git, "get_changed_lines_by_file"), (
        "tools.gate_git must export get_changed_lines_by_file"
    )

    repo = tmp_path / "diff_lines_repo"
    _init_git_repo(
        repo,
        {
            "tools/mod.py": (
                "def old_a(x):\n"
                "    return x\n\n"
                "def old_b(y):\n"
                "    return y\n"
            ),
        },
    )
    # Modify only lines 4-5 in tools/mod.py and create an untracked brand-new file tools/new_file.py
    (repo / "tools" / "mod.py").write_text(
        "def old_a(x):\n"
        "    return x\n\n"
        "def old_b(y: int) -> int:\n"
        "    return y + 1\n",
        encoding="utf-8",
    )
    (repo / "tools" / "new_file.py").write_text(
        "def brand_new(z):\n    return z\n",
        encoding="utf-8",
    )

    def _run(cmd: list[str]):
        return run_command(cmd, cwd=repo, timeout=30)

    changed = gate_git.get_changed_lines_by_file(repo, _run, base_ref="HEAD")
    assert isinstance(changed, dict)
    assert "tools/mod.py" in changed
    assert changed["tools/mod.py"] == {4, 5}, f"Expected lines {{4, 5}}, got {changed['tools/mod.py']}"
    assert "tools/new_file.py" in changed
    new_lines = changed["tools/new_file.py"]
    assert new_lines is None or {1, 2}.issubset(new_lines), (
        f"Untracked new file must map to None or all lines, got {new_lines!r}"
    )


# =============================================================================
# [AC-04] Observability Hygiene Pure Scanner (TS/JS + Python)
# =============================================================================


def test_ac04_rules_exports_observability_hygiene_pattern_in_core_pack() -> None:
    from tools import rules as rules_mod

    assert hasattr(rules_mod, "EMPTY_CATCH_PATTERN"), (
        "tools.rules must export EMPTY_CATCH_PATTERN for TS/JS empty catch detection"
    )
    assert "EMPTY_CATCH_PATTERN" in rules_mod.RULE_PACKS["core"]


def test_ac04_find_observability_hygiene_violations_ts_js_cases() -> None:
    from tools import gate_static

    assert hasattr(gate_static, "find_observability_hygiene_violations"), (
        "tools.gate_static must export find_observability_hygiene_violations"
    )
    scan = gate_static.find_observability_hygiene_violations

    # 1. Empty catch (e) {} and catch {} on changed lines FAIL
    bad_ts = (
        "export async function load() {\n"
        "  try {\n"
        "    await fetch('/api');\n"
        "  } catch (e) {}\n"
        "}\n"
        "export function parse() {\n"
        "  try {\n"
        "    JSON.parse('{}');\n"
        "  } catch {\n"
        "    // just ignore\n"
        "  }\n"
        "}\n"
    )
    hits_all = scan("src/client.ts", bad_ts, changed_lines=None)
    assert len(hits_all) == 2, f"Expected 2 empty/comment-only catch violations, got: {hits_all}"

    # 2. Diff-scoped: only line 4 changed -> only 1 violation; untouched lines -> 0 violations
    hits_line4 = scan("src/client.ts", bad_ts, changed_lines={4})
    assert len(hits_line4) == 1, f"Expected 1 violation on changed line 4, got: {hits_line4}"
    assert scan("src/client.ts", bad_ts, changed_lines={1, 2}) == []

    # 3. Logged, rethrown, or explicitly ignored catch blocks PASS
    good_ts = (
        "export async function handled() {\n"
        "  try {\n"
        "    await fetch('/a');\n"
        "  } catch (e) {\n"
        "    logger.error('failed', e);\n"
        "  }\n"
        "  try {\n"
        "    await fetch('/b');\n"
        "  } catch (err) {\n"
        "    throw err;\n"
        "  }\n"
        "  try {\n"
        "    await fetch('/c');\n"
        "  } catch (e) {\n"
        "    // edge-ignore-empty-catch: intentional best-effort cleanup\n"
        "  }\n"
        "}\n"
    )
    assert scan("src/client.ts", good_ts, changed_lines=None) == []


def test_ac04_find_observability_hygiene_violations_python_ast_cases() -> None:
    from tools.gate_static import find_observability_hygiene_violations as scan

    bad_py = (
        "def f1() -> None:\n"
        "    try:\n"
        "        do_work()\n"
        "    except:\n"
        "        pass\n\n"
        "def f2() -> None:\n"
        "    try:\n"
        "        do_work()\n"
        "    except Exception:\n"
        "        pass\n\n"
        "def f3() -> None:\n"
        "    try:\n"
        "        do_work()\n"
        "    except Exception:\n"
        "        ...\n\n"
        "def f4() -> None:\n"
        "    try:\n"
        "        do_work()\n"
        "    except BaseException:\n"
        "        pass\n"
    )
    hits_all = scan("tools/worker.py", bad_py, changed_lines=None)
    assert len(hits_all) == 4, f"Expected 4 silent Python except violations, got: {hits_all}"

    # Diff-scoped: touching only line 10 flags f2 only; touching line 1 flags nothing
    hits_f2 = scan("tools/worker.py", bad_py, changed_lines={10, 11})
    assert len(hits_f2) == 1, f"Expected 1 violation for lines 10-11, got: {hits_f2}"
    assert scan("tools/worker.py", bad_py, changed_lines={1}) == []

    # Allowed handlers: logging, re-raise, sentinel return, narrow exception return, explicit ignore comment
    good_py = (
        "import logging\n\n"
        "def ok_log() -> None:\n"
        "    try:\n"
        "        do_work()\n"
        "    except Exception as e:\n"
        "        logging.warning('failed: %s', e)\n\n"
        "def ok_reraise() -> None:\n"
        "    try:\n"
        "        do_work()\n"
        "    except Exception:\n"
        "        raise\n\n"
        "def ok_return() -> object:\n"
        "    try:\n"
        "        return parse()\n"
        "    except ValueError:\n"
        "        return None\n\n"
        "def ok_ignored() -> None:\n"
        "    try:\n"
        "        cleanup()\n"
        "    except Exception:  # edge-ignore-silent-except: fallback during shutdown\n"
        "        pass\n"
    )
    assert scan("tools/worker.py", good_py, changed_lines=None) == []

    # SyntaxError must never crash the scanner
    syntax_res = scan("tools/broken.py", "def broken(:\n    except:\n        pass\n", changed_lines=None)
    assert isinstance(syntax_res, list)


# =============================================================================
# [AC-05] Python AST Type-Annotation Pure Scanner
# =============================================================================


def test_ac05_find_python_annotation_violations_public_private_dunder_multiline_and_diff() -> None:
    from tools import gate_static

    assert hasattr(gate_static, "find_python_annotation_violations"), (
        "tools.gate_static must export find_python_annotation_violations"
    )
    scan = gate_static.find_python_annotation_violations

    # 1. Eligible path filtering: only tools/ and src/ non-test .py files
    untyped_snippet = "def public_fn(x):\n    return x\n"
    assert scan("tests/test_sample.py", untyped_snippet, changed_lines=None) == []
    assert scan("src/sample_test.py", untyped_snippet, changed_lines=None) == []
    assert scan("scripts/helper.py", untyped_snippet, changed_lines=None) == []
    assert len(scan("tools/mod.py", untyped_snippet, changed_lines=None)) >= 1
    assert len(scan("src/mod.py", untyped_snippet, changed_lines=None)) >= 1

    # 2. Private, dunder, and fully annotated functions/methods PASS
    clean_py = (
        "def _private_helper(a, b):\n"
        "    return a + b\n\n"
        "def typed_top(x: int, y: str = 'ok') -> str:\n"
        "    return f'{x}:{y}'\n\n"
        "async def typed_async(url: str) -> bytes:\n"
        "    return url.encode()\n\n"
        "class Service:\n"
        "    def __init__(self, cfg):\n"
        "        self.cfg = cfg\n\n"
        "    def __repr__(self):\n"
        "        return 'Service'\n\n"
        "    def _internal(self, item):\n"
        "        return item\n\n"
        "    def handle(self, req: str) -> bool:\n"
        "        return bool(req)\n\n"
        "    @classmethod\n"
        "    def create(cls, name: str) -> 'Service':\n"
        "        return cls(name)\n"
    )
    assert scan("tools/service.py", clean_py, changed_lines=None) == []

    # 3. Missing return annotation or missing param annotation on public function/method FAILS
    bad_py = (
        "def legacy_untyped(x):\n"             # lines 1-2 (untouched in diff test)
        "    return x\n\n"
        "def missing_return(x: int):\n"        # lines 4-5
        "    return x + 1\n\n"
        "def missing_param(\n"                 # lines 7-10 (multiline signature!)
        "    a: int,\n"
        "    b,\n"
        ") -> int:\n"
        "    return a + b\n\n"
        "class Worker:\n"
        "    async def run(self, task):\n"     # line 14
        "        return task\n"
    )
    hits_all = scan("tools/worker.py", bad_py, changed_lines=None)
    assert len(hits_all) == 4, f"Expected 4 untyped public functions/methods, got: {hits_all}"

    # Diff-scoped: touching line 9 (middle of multiline def header) MUST catch missing_param
    # and MUST NOT flag untouched legacy_untyped (line 1) or missing_return (line 4)!
    hits_multiline = scan("tools/worker.py", bad_py, changed_lines={9})
    assert len(hits_multiline) == 1, f"Expected 1 violation for multiline def line 9, got: {hits_multiline}"
    assert "missing_param" in hits_multiline[0]

    # Diff-scoped: touching only body line 2 of legacy_untyped? Wait — signature range is line 1;
    # touching an unrelated comment/line or clean function must NOT flag legacy_untyped.
    assert scan("tools/worker.py", bad_py, changed_lines=set()) == []

    # 4. SyntaxError must never crash the scanner
    broken_hits = scan("tools/broken.py", "def broken(x:\n    return x\n", changed_lines=None)
    assert isinstance(broken_hits, list)


# =============================================================================
# [AC-04] & [AC-05] Unconditional Gate Integration in EdgeVerificationGate
# =============================================================================


def test_ac04_ac05_gates_run_unconditionally_in_pure_core_repo_and_respect_diff_scoping(tmp_path: Path) -> None:
    repo = tmp_path / "pure_core_gate_repo"
    # No package.json, no tsconfig.json, no profile.json -> pure core_default profile!
    _init_git_repo(
        repo,
        {
            "tools/legacy.py": (
                "def legacy_untyped(x):\n"
                "    try:\n"
                "        return int(x)\n"
                "    except Exception:\n"
                "        pass\n"
            ),
            "src/legacy.ts": (
                "export function legacyTs() {\n"
                "  try { work(); } catch (e) {}\n"
                "}\n"
            ),
        },
    )

    gate = EdgeVerificationGate(repo)
    assert hasattr(gate, "check_observability_hygiene"), (
        "EdgeVerificationGate must expose check_observability_hygiene"
    )
    assert hasattr(gate, "check_python_type_annotations"), (
        "EdgeVerificationGate must expose check_python_type_annotations"
    )

    # 1. Clean commit touching ONLY new clean lines in files containing legacy debt -> MUST PASS!
    _commit_files(
        repo,
        {
            "tools/legacy.py": (
                "def legacy_untyped(x):\n"
                "    try:\n"
                "        return int(x)\n"
                "    except Exception:\n"
                "        pass\n\n"
                "def added_clean(val: int) -> int:\n"
                "    return val + 1\n"
            ),
            "src/legacy.ts": (
                "export function legacyTs() {\n"
                "  try { work(); } catch (e) {}\n"
                "}\n\n"
                "export function addedClean(n: number): number {\n"
                "  return n + 1;\n"
                "}\n"
            ),
            # Excluded test files with silent except & untyped functions must NOT fail gate
            "tests/test_ignored.py": (
                "def untyped_test_helper(x):\n"
                "    try:\n"
                "        return x\n"
                "    except Exception:\n"
                "        pass\n"
            ),
        },
        "feat: add clean typed code beside untouched legacy debt",
    )

    payload_clean = gate.run_all_structured(
        base_ref="HEAD~1",
        is_refactor=False,
        skip_verification=True,
        track="feature",
    )
    assert payload_clean["all_passed"] is True, f"Clean diff beside legacy debt must pass: {payload_clean}"
    stage_names = [s["name"] for s in payload_clean["stages"]]
    assert any("observability" in n.lower() for n in stage_names), (
        f"Observability Hygiene stage missing from unconditional stages: {stage_names}"
    )
    assert any("type" in n.lower() and "python" in n.lower() for n in stage_names), (
        f"Python Type-Annotation stage missing from unconditional stages: {stage_names}"
    )
    # Neither new gate may be skipped as inactive profile in a pure-core repo
    for s in payload_clean["stages"]:
        low_name = s["name"].lower()
        if "observability" in low_name or ("python" in low_name and "type" in low_name):
            assert s["message"] != "Skipped (inactive profile)", (
                f"Unconditional gate '{s['name']}' must not be profile-skipped!"
            )

    # 2. Commit introducing silent except + untyped public Python function -> MUST FAIL both gates!
    _commit_files(
        repo,
        {
            "tools/new_bad.py": (
                "def bad_public(item):\n"
                "    try:\n"
                "        return item\n"
                "    except Exception:\n"
                "        pass\n"
            ),
            "src/new_bad.ts": (
                "export function badTs() {\n"
                "  try { run(); } catch (e) {}\n"
                "}\n"
            ),
        },
        "feat: introduce bad observability and untyped python function",
    )

    obs_res = gate.check_observability_hygiene(base_ref="HEAD~1")
    assert obs_res.passed is False, f"Expected check_observability_hygiene to FAIL, got: {obs_res}"
    obs_details = "\n".join(obs_res.details)
    assert "tools/new_bad.py" in obs_details
    assert "src/new_bad.ts" in obs_details

    type_res = gate.check_python_type_annotations(base_ref="HEAD~1")
    assert type_res.passed is False, f"Expected check_python_type_annotations to FAIL, got: {type_res}"
    assert "tools/new_bad.py" in "\n".join(type_res.details)

    payload_bad = gate.run_all_structured(
        base_ref="HEAD~1",
        is_refactor=False,
        skip_verification=True,
        track="feature",
    )
    assert payload_bad["all_passed"] is False, (
        "EdgeVerificationGate.run_all_structured must fail unconditionally when new obs/type gates fail"
    )

    # 3. Clean HEAD commit + brand-new UNTRACKED file with bad except & untyped public fn MUST FAIL!
    _commit_files(
        repo,
        {
            "tools/new_bad.py": "def good_public(item: int) -> int:\n    return item\n",
            "src/new_bad.ts": "export function goodTs(n: number): number { return n; }\n",
        },
        "fix: clean previous violations",
    )
    (repo / "tools" / "untracked_bad.py").write_text(
        "def untracked_fn(x):\n"
        "    try:\n"
        "        return x\n"
        "    except:\n"
        "        pass\n",
        encoding="utf-8",
    )
    obs_untracked = gate.check_observability_hygiene(base_ref="HEAD")
    assert obs_untracked.passed is False, "Untracked .py file with bare except: pass must fail"
    assert "tools/untracked_bad.py" in "\n".join(obs_untracked.details)

    type_untracked = gate.check_python_type_annotations(base_ref="HEAD")
    assert type_untracked.passed is False, "Untracked .py file with untyped public def must fail"
    assert "tools/untracked_bad.py" in "\n".join(type_untracked.details)
