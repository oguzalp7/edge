"""Planning station prompt builders (spec-writer, researcher, seam-architect)."""

from pathlib import Path
from typing import Optional

from tools.brigade.models import Ticket
from tools.brigade.slice_store import derive_slice_id
from tools.brigade.station_dispatch import _resolve_target_label
from tools.brigade.station_rubric import _with_navigation_context, load_station_rubric

def build_spec_writer_prompt(ticket: Ticket, user_story: str, repo_path: Optional[Path] = None) -> str:
    """Constructs a prompt for the SPEC_WRITER station."""
    rubric = load_station_rubric("spec-writer", repo_path=repo_path)
    q3 = chr(34) * 3
    prompt = f"""You are the SPEC_WRITER station worker in Edge Brigade.

MISSION:
Take the raw user story / requirements and author an INVEST-compliant vertical slice specification.

INPUT USER STORY:
{q3}
{user_story}
{q3}

STATION DIRECTIVES:
1. Ubiquitous Language: Identify core domain vocabulary and clarify any ambiguous terms.
2. Plain English Summary & Density Budgets: Keep specs <= 150 lines, <= 1,000 words, <= 25-word table cells, and a crisp 1-line summary.
3. Single Brain Artifact, P2P Critic Loop & Approval Gate:
   - Draft the entire spec in ONE Brain Artifact (NEVER write new `.edge/specs/*.md` files).
   - Run silent `spec_writer <-> spec_critic` P2P review and embed findings in a `<details>` Critic Audit block.
   - Present the Brain Artifact with `RequestFeedback: true`; only AFTER human approval create GitHub `spec` + `ticket` issues (`gh-axi` -> `gh` -> `github-mcp-server`).
4. Visual-First & Conditional Rules:
   - Always include a File-Tree diff and `mermaid` workflow (`flowchart` or `stateDiagram-v2`).
   - DB Only: Include `mermaid` `erDiagram` with FK blast radius only when DB schemas/migrations change.
   - UI Only: Author `.lavish/<feature>.html` and run `lavish-axi` (`session_ended: true`) only when UI is touched; when `serve` returns both `local_url` and `[PUBLIC PREVIEW]` `public_url`, present both (or `local_url` if tunnel is unavailable); omit otherwise.
5. Vertical Slice Invariant (Pocock/Dexter Horthy Doctrine):
   - A feature spec CANNOT leave any tier dangling. It must address data, core logic, API endpoints, and user touchpoints.
   - If UI was not mentioned by the human, DO NOT guess: flag the gap for user interview (/grill-me).

---

{rubric}
"""
    return _with_navigation_context(prompt, repo_path, ticket)


def build_researcher_prompt(ticket: Ticket, research_topic: str, repo_path: Optional[Path] = None) -> str:
    """Constructs a prompt for the RESEARCHER station."""
    rubric = load_station_rubric("researcher", repo_path=repo_path)
    prompt = f"""You are the RESEARCHER station worker in Edge Brigade.

MISSION:
Investigate and resolve the technical ambiguity or root cause for ticket `{ticket.ticket_id}`.

RESEARCH TOPIC:
{research_topic}

DIRECTIVES:
1. Hermetic Exploration: Traverse the codebase to map call trees, affected flows, and dependencies.
2. Root Cause Analysis (RCA): Pinpoint exact file locations, function symbols, and edge-case triggers.
3. External Grounding: If 3rd-party APIs or libraries are involved, verify against authoritative documentation.
4. Output: Provide an evidence-backed summary with exact file paths, line numbers, and proposed seams. Do NOT mutate production code.

---

{rubric}
"""
    return _with_navigation_context(prompt, repo_path, ticket)


def build_seam_architect_prompt(ticket: Ticket, spec_summary: str, repo_path: Optional[Path] = None) -> str:
    """Constructs a prompt for the SEAM_ARCHITECT station."""
    rubric = load_station_rubric("seam-architect", repo_path=repo_path)
    target_label = _resolve_target_label(ticket)
    slice_flag = f" --slice {derive_slice_id(ticket)}"
    prompt = f"""You are the SEAM_ARCHITECT station worker in Edge Brigade.

MISSION:
Architect the Michael Feathers seams, declare interface contracts, and write RED unit/contract tests for ticket `{ticket.ticket_id}`.

SPECIFICATION:
{spec_summary}

DIRECTIVES:
1. Identify Seams: Determine clean sensing/enabling seams (interfaces, repository abstractions, DTO contracts) in '{target_label}'.
2. Declare Contracts: Define explicit interfaces and type signatures.
3. Write RED Unit/Contract Tests (TDD Anchor):
   - Author hermetic tests in `tests/` covering the acceptance criteria.
   - Run the test suite: verify that the newly written tests FAIL cleanly (RED baseline).
   - If the tests pass before any implementation code is written, the test is invalid!
4. Hand-off: Commit the red tests and interface declarations, run `brigade advance <repo>{slice_flag}` to advance to `SURGERY`, and execute the printed `SWARM_RELAY` `post_message(text="@coder ...")` directive (never guess the next station).

---

{rubric}
"""
    return _with_navigation_context(prompt, repo_path, ticket)


def build_seam_prompt(ticket: Ticket, spec_summary: str, repo_path: Optional[Path] = None) -> str:
    """Alias for build_seam_architect_prompt."""
    return build_seam_architect_prompt(ticket, spec_summary, repo_path=repo_path)
