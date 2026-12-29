"""QA engineer (Sommelier) browser prompt builder."""

from pathlib import Path
from typing import List, Optional

from tools.brigade.models import Ticket
from tools.brigade.slice_store import derive_slice_id
from tools.brigade.station_qa_params import _build_qa_assertions, _build_qa_lavish_section, _resolve_qa_prompt_params
from tools.brigade.station_rubric import load_station_rubric


def _qa_protocol_section(target_route: str, eff_slug: str, eff_lavish: Optional[str], slice_flag: str = "") -> str:
    return f"""EXECUTION PROTOCOL: 4-STEP BEHAVIORAL PROOF CHAIN:
1. Step 1: Reference Ingestion & Stage Preparation:
   - If an approved Lavish prototype exists ({eff_lavish or "none"}), copy it to:
     `<Artifact Directory>/browser_sandbox/references/{eff_slug}.html`
   - When referencing active Lavish prototype sessions, surface both `local_url` and any `[PUBLIC PREVIEW]` `public_url`.
   - If scenario mutates data, query baseline database/API state via shell (`run_command`).

2. Step 2: Playwright E2E & Smoke Execution (System Chrome):
   - Primary engine: `@playwright/test` (`npx playwright test` with `CHROME_BIN` and `PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1`, watchable `--headed`/`--ui`, `trace: 'retain-on-failure'`) plus `tools/brigade/smoke_routes.py`.
   - In Swarm QA, do NOT mandate unavailable `TypeName="browser"` / `Model="flash"` subagents; execute Playwright directly via `run_command` against {target_route}, read the staged Lavish reference, and capture screenshots.
   - Optional ad-hoc inspection: `chrome-devtools-axi` / `chrome-devtools-mcp` (only when available for visual/Fiber/Lighthouse inspection), never a hard blocker.
   - On completion, cross-verify visited URLs and screenshot paths against host-injected `BROWSER_HOST_FACTS`.

3. Step 3: State Persistence & Reload Verification:
   - Perform a physical page reload (`page.reload`) in Playwright and confirm user state persists in the DOM post-reload.
   - Run shell command (`run_command`) to verify persistent database records (DB Cross-Check).
   - Both DOM reload and DB check MUST pass for `persistence_verified: true`.

4. Step 4: Proof Receipt Synthesis & Relay:
   - If non-blocking UX/visual defects are found, log them via:
     `brigade qa-inspect "<query>" . --issue "<desc>" --category <category> --frontier`
   - Write `.edge/qa/proofs/{eff_slug}.json` adhering to ProofVerifier schema:
     `visited_urls`, `user_actions_executed`, `persistence_verified: true`, `console_clean: true`, `screenshot_paths`, `host_facts_verified: true`, `db_crosscheck: {{...}}`.
   - Run `brigade advance .{slice_flag}` (or `brigade advance <repo>{slice_flag}`) to transition to `REVIEW`, then execute the printed `SWARM_RELAY` `post_message(text="@coordinator ...")` directive so Coordinator spawns a fresh Goldfish `EXAMINER`.
   - If critical bugs exist, record a CRITICAL review finding (`--axis qa`), run `brigade advance <repo>{slice_flag}`, and execute the printed `SWARM_RELAY` `post_message` directive to route to `POLISH`."""


def _build_e2e_trigger_section(ticket: Optional[Ticket]) -> str:
    if not ticket or not getattr(ticket, "e2e_required", False):
        return ""
    triggers = ", ".join(getattr(ticket, "e2e_triggers", None) or []) or "none"
    e2e_tier = getattr(ticket, "e2e_tier", "PLAYWRIGHT_E2E")
    return (
        f"\nACTIVE E2E VERDICT ({e2e_tier}):\n"
        f"- Matched triggers: {triggers}\n"
        f"- Mandatory engine: `@playwright/test` with `CHROME_BIN` and `trace: 'retain-on-failure'` (rule: `append-to-existing-golden-journey`).\n"
    )


def build_qa_prompt(
    user_scenario_en: str = "",
    target_route: str = "http://localhost:3000",
    assertions: Optional[List[str]] = None,
    scenario_slug: str = "qa_scenario",
    repo_path: Optional[Path] = None,
    ticket: Optional[Ticket] = None,
    lavish_path: Optional[str] = None,
) -> str:
    """Constructs an E2E Browser & Visual QA ticket for the QA_ENGINEER (Sommelier) station."""
    rubric = load_station_rubric("qa-engineer", repo_path=repo_path)
    q3 = chr(34) * 3
    eff_scenario, eff_lavish, eff_slug = _resolve_qa_prompt_params(user_scenario_en, ticket, lavish_path, scenario_slug)
    lavish_section = _build_qa_lavish_section(eff_lavish)
    e2e_section = _build_e2e_trigger_section(ticket)
    assertions_str = _build_qa_assertions(assertions, eff_lavish)
    slice_flag = f" --slice {derive_slice_id(ticket)}" if ticket else ""
    protocol_section = _qa_protocol_section(target_route, eff_slug, eff_lavish, slice_flag=slice_flag)
    return f"""You are the QA_ENGINEER (Sommelier) station worker in Edge Brigade.

MISSION:
Execute end-to-end browser verification and synthesize the physical Behavioral Proof Receipt for the translated user scenario.

TARGET ROUTE:
{target_route}

SCENARIO SLUG:
{eff_slug}
{lavish_section}{e2e_section}
TRANSLATED USER SCENARIO (UBIQUITOUS DOMAIN SPEC):
{q3}
{eff_scenario}
{q3}

VERIFICATION ASSERTIONS (CRITERIA):
{assertions_str}

{protocol_section}

NEGATIVE BOUNDARY (STRICT):
- You CANNOT edit or mutate production code (`src/**`, `app/**`, `lib/**`, `db/**`).

---

{rubric}
"""
