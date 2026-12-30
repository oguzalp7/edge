"""RED contract tests for Slice 3 System Chrome Resolver, Playwright Probe, Doctor, Swarm QA Prompt & E2E Doctrine ([AC-01], [AC-03], [AC-04])."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import patch

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


# =============================================================================
# [AC-01] Shared System Chrome Resolver & Resilient Playwright Probe
# =============================================================================


def test_ac01_resolve_system_chrome_precedence_cross_platform_and_wsl(monkeypatch: pytest.MonkeyPatch) -> None:
    from tools.brigade.smoke import probe as probe_mod

    assert hasattr(probe_mod, "resolve_system_chrome"), (
        "tools.brigade.smoke.probe must export resolve_system_chrome"
    )
    resolve = probe_mod.resolve_system_chrome

    # 1. Valid CHROME_BIN wins over everything else
    existing_custom = {"/opt/custom/chrome", "/usr/bin/google-chrome"}
    monkeypatch.setattr(os.path, "exists", lambda p: str(p) in existing_custom)
    monkeypatch.setattr(shutil, "which", lambda _n: "/usr/bin/chromium")
    assert resolve(env={"CHROME_BIN": "/opt/custom/chrome"}, platform_name="linux") == "/opt/custom/chrome"

    # 2. Invalid CHROME_BIN falls through to Linux system path
    existing_linux = {"/usr/bin/google-chrome"}
    monkeypatch.setattr(os.path, "exists", lambda p: str(p) in existing_linux)
    monkeypatch.setattr(shutil, "which", lambda _n: None)
    assert resolve(env={"CHROME_BIN": "/missing/chrome"}, platform_name="linux") == "/usr/bin/google-chrome"

    # 3. Linux WSL fallback when native Linux paths are absent
    wsl_chrome = "/mnt/c/Program Files/Google/Chrome/Application/chrome.exe"
    monkeypatch.setattr(os.path, "exists", lambda p: str(p) == wsl_chrome)
    monkeypatch.setattr(shutil, "which", lambda _n: None)
    assert resolve(env={}, platform_name="linux") == wsl_chrome

    # 4. macOS (darwin) system Chrome path
    mac_chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    monkeypatch.setattr(os.path, "exists", lambda p: str(p) == mac_chrome)
    monkeypatch.setattr(shutil, "which", lambda _n: None)
    assert resolve(env={}, platform_name="darwin") == mac_chrome

    # 5. Windows (win32) system Chrome path via PROGRAMFILES
    win_chrome = os.path.join(r"C:\Program Files", "Google", "Chrome", "Application", "chrome.exe")
    expected_win_chrome = win_chrome.replace("/", "\\").lower()
    monkeypatch.setattr(
        os.path,
        "exists",
        lambda p: str(p).replace("/", "\\").lower() == expected_win_chrome,
    )
    monkeypatch.setattr(shutil, "which", lambda _n: None)
    found_win = resolve(
        env={"PROGRAMFILES": r"C:\Program Files", "PROGRAMFILES(X86)": r"C:\Program Files (x86)"},
        platform_name="win32",
    )
    assert found_win is not None and found_win.replace("/", "\\").lower() == expected_win_chrome

    # 6. shutil.which fallback when hardcoded platform paths are absent
    monkeypatch.setattr(os.path, "exists", lambda _p: False)
    monkeypatch.setattr(shutil, "which", lambda n: "/snap/bin/chromium" if n == "chromium" else None)
    assert resolve(env={}, platform_name="linux") == "/snap/bin/chromium"

    # 7. Returns None when no system Chrome/Chromium binary exists anywhere
    monkeypatch.setattr(os.path, "exists", lambda _p: False)
    monkeypatch.setattr(shutil, "which", lambda _n: None)
    assert resolve(env={}, platform_name="linux") is None


def test_ac01_playwright_node_probe_passes_system_chrome_and_skip_download(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tools.brigade.smoke import probe as probe_mod

    recorded_calls: List[Dict[str, Any]] = []
    fake_payload = json.dumps({
        "http_status": 200,
        "final_url": "http://localhost:3000/dashboard",
        "console_errors": [],
        "page_errors": [],
        "failed_requests": [],
        "ttfb_ms": 12,
        "settle_ms": 40,
        "heap_used_mb": 14.5,
        "dom_nodes": 120,
        "spinner_state": "none",
    })

    def _fake_run(cmd: List[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        recorded_calls.append({"cmd": list(cmd), "env": kwargs.get("env")})
        return subprocess.CompletedProcess(cmd, 0, fake_payload + "\n", "")

    monkeypatch.setattr(shutil, "which", lambda n: "/usr/bin/node" if n == "node" else None)
    monkeypatch.setattr(subprocess, "run", _fake_run)

    # 1. With system Chrome resolved -> sets PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 and passes executablePath
    with patch.object(probe_mod, "resolve_system_chrome", return_value="/usr/bin/google-chrome"):
        res_sys = probe_mod._playwright_node_probe("http://localhost:3000/dashboard", None)
    assert res_sys is not None and res_sys["http_status"] == 200
    assert len(recorded_calls) == 1
    call_sys = recorded_calls[0]
    assert call_sys["env"] is not None
    assert call_sys["env"].get("PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD") == "1"
    script_and_args = " ".join(str(x) for x in call_sys["cmd"])
    assert "executablePath" in script_and_args
    assert (
        "/usr/bin/google-chrome" in script_and_args
        or call_sys["env"].get("CHROME_BIN") == "/usr/bin/google-chrome"
    )

    # 2. Without system Chrome (None) -> falls back gracefully without hardcoded chrome path
    recorded_calls.clear()
    with patch.object(probe_mod, "resolve_system_chrome", return_value=None):
        res_bundled = probe_mod._playwright_node_probe("http://localhost:3000/dashboard", None)
    assert res_bundled is not None and res_bundled["http_status"] == 200
    assert len(recorded_calls) == 1
    assert "/usr/bin/google-chrome" not in " ".join(str(x) for x in recorded_calls[0]["cmd"])


def test_ac01_doctor_reports_system_chrome_capability_without_breaking_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tools.doctor import checks as doctor_checks
    from tools.doctor import models as doctor_models

    assert "system_chrome" in doctor_checks.PROBE_BINARIES, (
        "tools.doctor.checks.PROBE_BINARIES must include 'system_chrome'"
    )

    with (
        patch.object(doctor_checks, "resolve_system_chrome", return_value="/usr/bin/google-chrome"),
        patch.object(
            subprocess,
            "run",
            return_value=subprocess.CompletedProcess(["/usr/bin/google-chrome", "--version"], 0, "Google Chrome 131.0\n", ""),
        ),
    ):
        probe_res = doctor_checks.probe_binary("system_chrome")
    assert probe_res.available is True
    assert probe_res.path == "/usr/bin/google-chrome"

    base_probes: Dict[str, Any] = {
        name: doctor_models.ToolProbeResult(name=name, available=True, path=f"/usr/bin/{name}", version="1.0")
        for name in ("python", "git", "node", "uv", "gh", "gh-axi", "treehouse", "lavish-axi", "chrome-devtools-axi")
    }
    base_probes["system_chrome"] = doctor_models.ToolProbeResult(
        name="system_chrome", available=True, path="/usr/bin/google-chrome", version="Google Chrome 131.0"
    )
    entries, profile = doctor_checks.build_capability_matrix(base_probes)
    by_name = {e.name: e for e in entries}
    assert "system_chrome" in by_name
    assert by_name["system_chrome"].status == "native"
    assert profile == "full"


# =============================================================================
# [AC-03] Swarm QA Prompt Fix (tools/brigade/station_prompts_qa.py)
# =============================================================================


def test_ac03_swarm_qa_prompt_uses_playwright_and_never_mandates_browser_subagent() -> None:
    from tools.brigade.station_prompts_qa import build_qa_prompt

    prompt = build_qa_prompt(
        user_scenario_en="Verify checkout flow and reload persistence",
        target_route="http://localhost:3000/checkout",
        scenario_slug="checkout_flow",
    )
    assert 'invoke_subagent(TypeName="browser"' not in prompt, (
        "Swarm QA prompt must NOT mandate unavailable invoke_subagent(TypeName=\"browser\", ...)"
    )
    assert "@playwright/test" in prompt, "QA prompt must declare @playwright/test as primary engine"
    assert "CHROME_BIN" in prompt, "QA prompt must document CHROME_BIN System Chrome usage"
    assert "retain-on-failure" in prompt, "QA prompt must configure trace: 'retain-on-failure'"
    assert "smoke_routes.py" in prompt, "QA prompt must reference tools/brigade/smoke_routes.py"
    assert "puppeteer-core" not in prompt.lower(), "QA prompt must not reference puppeteer-core"


# =============================================================================
# [AC-04] Consolidated Browser & E2E Doctrine Across Agents, Rules & Playbooks
# =============================================================================


def test_ac04_consolidated_playwright_e2e_doctrine_and_agent_line_budgets() -> None:
    from tools.distill.budget import check_line_budget

    qa_agent = ROOT_DIR / "agents" / "qa-engineer.md"
    sw_agent = ROOT_DIR / "agents" / "spec-writer.md"
    rules_agents = ROOT_DIR / "rules" / "AGENTS.md"
    rules_feature = ROOT_DIR / "rules" / "feature.md"
    ts_playbook = ROOT_DIR / "profiles" / "typescript" / "PLAYBOOK.md"
    next_playbook = ROOT_DIR / "profiles" / "nextjs-drizzle-tailwind" / "PLAYBOOK.md"

    # 1. Line budgets (<= 60L for agents/qa-engineer.md and agents/spec-writer.md)
    for agent_file in (qa_agent, sw_agent):
        ok, count, limit = check_line_budget(agent_file)
        assert ok is True and count <= 60, f"{agent_file.name} exceeded 60-line cap ({count}L > {limit}L)"

    # 2. agents/qa-engineer.md: @playwright/test + CHROME_BIN + retain-on-failure + optional chrome-devtools
    qa_text = qa_agent.read_text(encoding="utf-8")
    assert "@playwright/test" in qa_text
    assert "CHROME_BIN" in qa_text
    assert "retain-on-failure" in qa_text
    assert 'invoke_subagent(TypeName="browser"' not in qa_text
    assert "puppeteer-core" not in qa_text.lower()

    # 3. agents/spec-writer.md: 6-trigger E2E rubric / triage-e2e + Golden Journey append rule
    sw_text = sw_agent.read_text(encoding="utf-8")
    sw_low = sw_text.lower()
    assert "triage-e2e" in sw_low or "6-trigger" in sw_low, (
        "agents/spec-writer.md must embed the 6-Trigger E2E Rubric / brigade triage-e2e"
    )
    assert "golden journey" in sw_low or "golden-journey" in sw_low, (
        "agents/spec-writer.md must embed the Golden Journey append-not-proliferate rule"
    )

    # 4. rules/AGENTS.md & rules/feature.md & playbooks consolidate on @playwright/test + System Chrome
    for doc_path in (rules_agents, rules_feature, ts_playbook, next_playbook):
        text = doc_path.read_text(encoding="utf-8")
        low = text.lower()
        assert "@playwright/test" in text, f"{doc_path.relative_to(ROOT_DIR)} must reference @playwright/test"
        assert "chrome_bin" in low or "system chrome" in low, (
            f"{doc_path.relative_to(ROOT_DIR)} must reference System Chrome / CHROME_BIN"
        )
        assert "puppeteer-core" not in low, (
            f"{doc_path.relative_to(ROOT_DIR)} must NOT reference puppeteer-core"
        )
