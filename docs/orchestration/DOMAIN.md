# Domain: orchestration

- **Owner / DRI:** @edge-orchestration
- **Concepts:** `zero-handoff-guard`, `elephant-station-reuse`, `goldfish-ephemeral-review`, `strategic-context-fork`, `session-gated-hooks`, `fail-open-dispatch`, `native-station-critic`, `live-tier-ssot-sync`, `swarm-anti-graveyard`, `p2p-swarm-relay`, `artifact-approval-gate`, `role-tiered-heat-ssot`, `tail-seek-heat-sentinel`, `bloated-elephant-guard`, `goldfish-unique-handle`

## Living Invariants
- **[INV-ORCH-HOOK-LATENCY]** Orchestrator guards execute deterministically without model calls and block direct orchestrator source or test edits.
- **[INV-ORCH-SESSION-GATE]** Lifecycle guards remain completely passive in standard conversations until an explicit orchestrator invocation or active station marker arms the session.
- **[INV-ORCH-FAIL-OPEN]** Missing runtimes, disabled kill switches, malformed payloads, or internal dispatcher faults always exit cleanly and permit execution without blocking the host IDE.
- **[INV-ORCH-ELEPHANT-REUSE]** Persistent elephant stations (`SPEC_WRITER`, `RESEARCHER`, `SEAM_ARCHITECT`, `CODER`, `SURGEON`, `QA_ENGINEER`) reuse active non-stale sessions in the green token zone via Swarm board messaging instead of spawning duplicates, while honoring stale-TTL recovery, saturation replacement, explicit shard fan-out exemptions, and post-compact stale-elephant rotation when updated doctrine rules must be reloaded.
- **[INV-ORCH-GOLDFISH-FRESH]** Ephemeral goldfish stations (`SPEC_CRITIC`, `EXAMINER`) always start with zero coder or surgeon history (`ROTATED` prior records) to eliminate confirmation bias, allocating unique monotonic handles whenever prior non-terminated handles remain registered.
- **[INV-ORCH-PARENT-SPEC-SSOT]** Parent specification issues serve as the single source of truth for vertical slice intake and review, while legacy file-based backlog trackers remain soft-deprecated.
- **[INV-ORCH-CLI-OWNERSHIP]** Role-scoped Brigade CLI ownership restricts each station role to its authorized lifecycle subcommands so non-owning roles cannot mutate state machines or invoke premature delivery commands.
- **[INV-ORCH-NO-SWARM-DAEMONS]** Persistent `narrator` and `monitor` daemon workers are strictly banned on the Swarm board so multi-agent collaboration remains bounded, relay-driven, and deterministic.
- **[INV-ORCH-LIVE-HEAT-SENTINEL]** Worker pre-invocation hooks bind real conversation identities and transcript paths over synthetic swarm placeholders without hijacking forked ancestors, refresh live heat via bounded tail-seek (`<5ms`), and emit each `YELLOW`/`RED` system notice once per transition via per-session hook state; board and direct messaging guards advise in `YELLOW` and deny while marking `EXHAUSTED` in `RED` for Elephant stations, whereas `ORCHESTRATOR` remains strictly non-blocking.

## Adopted Patterns
- **[PAT-ORCH-ZERO-HANDOFF]** The orchestrator delegates all code inspection and editing to canonical stations while keeping Phase 0 glossary alignment and intake in the green zone.
- **[PAT-ORCH-STRATEGIC-FORK]** Reviewers (`EXAMINER`) inherit domain vocabulary from `SPEC_WRITER` or `RESEARCHER`, never from `CODER` or `SURGEON`.
- **[PAT-ORCH-NATIVE-DISPATCH]** Station critique and review routing normalize execution model enums and dispatch via unified `swarm` transport across both `pro` and `ultra` tiers with active-tier SSOT preload and per-tier local overrides.
- **[PAT-ORCH-ARTIFACT-APPROVAL]** Specification intake folds peer critic feedback into a single artifact and requires explicit human approval before publishing parent or child tracker issues, preventing unapproved or duplicate disk spec clutter.

```mermaid
flowchart LR
  INTAKE --> SPEC_WRITER --> SPEC_CRITIC
  SPEC_WRITER -. fork vocabulary .-> EXAMINER
  CODER -->|isolated| EXAMINER
```
