# Domain: brigade

- **Owner / DRI:** @edge-brigade
- **Concepts:** `zero-touch-worktree`, `native-worktree-fallback`, `exit-code-fsm`, `atomic-state-store`, `bounded-navigation`, `github-issues-ssot`, `fail-fast-tracker-auth`, `ephemeral-spec-cache`, `cross-os-runtime-env`, `doctor-preflight`, `cross-os-visual-bridge`, `cross-os-cli-entrypoints`, `p2p-swarm-relay`, `omit-empty-artifacts`, `managed-lavish-tunnel`, `cache-cold-drop-telemetry`, `per-slice-state-store`, `slice-admission-guard`, `self-healing-file-locks`, `tiered-blast-radius`, `post-research-exit-ramp`

## Living Invariants
- **[INV-BRIGADE-ZERO-TOUCH-TREE]** Production code and test edits occur exclusively inside an isolated leased worktree, never in the primary working tree.
- **[INV-BRIGADE-TEST-IMMUTABLE]** `CODER` and `SURGEON` never modify, delete, or weaken tests authored by `SEAM_ARCHITECT` to force passing runs.
- **[INV-BRIGADE-ATOMIC-STATE]** Brigade state, local tracker issues, and flight-recorder persistence commit atomically via temporary sibling writes and atomic replacement.
- **[INV-BRIGADE-BOUNDED-NAV]** Navigation slicing bounds index rows, scoped glossary terms, domain deeds, and co-change hints to `<= 15` lines with stale-link flagging.
- **[INV-BRIGADE-FAIL-FAST-AUTH]** Remote tracker operations fail fast before git merges when authentication or binaries are missing, while post-merge issue closure degrades with warnings so state machines never split-brain.
- **[INV-BRIGADE-CROSS-OS-ENV]** Host platform detection, guest path translation, and shared runtime state resolution rely purely on standard-library primitives without hardcoded user or distribution defaults.
- **[INV-BRIGADE-WORKTREE-CLEANUP]** Native worktrees resolve outside the target repository, guard branch deletion by ancestry, preserve aborted commits on abort recovery branches, and support deterministic orphan pruning.
- **[INV-BRIGADE-OMIT-EMPTY]** Flight recording omits empty learnings documents whenever no dead-end, escalation, attempt, guard failure, or review finding exists, and `brigade status`/`check-heat` omit empty live heat and cache telemetry blocks without creating an active stations registry file.
- **[INV-BRIGADE-MANAGED-TUNNEL]** Active prototype preview sessions expose a validating loopback proxy and ref-counted quick tunnel that enforces host and origin locking, cleans up on last session exit or target death, and fails open to local preview without erroring.
- **[INV-BRIGADE-SLICE-ISOLATION]** Concurrent slices persist isolated state anchored at the primary repository root, resolve unambiguously by explicit slice flag, environment, or worktree path (failing closed when ambiguous), enforce concurrency caps and unique slice identity under exclusive admission claims, never wipe paused siblings, and compact terminal outcomes into shared transition history without leaving active slice residue.
- **[INV-BRIGADE-LOCK-HYGIENE]** Cross-session merge and live QA locks rely on exclusive stdlib lockfiles with owner-checked release; heavy rebase and verification execute outside the short merge critical section with bounded retries, dead-process or expired merge locks self-heal deterministically, and slice-owned QA locks auto-reclaim when holders leave QA and release automatically on every exit transition from QA.
- **[INV-BRIGADE-TIERED-FAST-TRACK]** Slices classified as trivial bypass pre-surgery red tests and may fast-track past review only after static gates pass and the actual non-empty diff stays strictly within trivial bounds; empty, oversized, or sensitive diffs escalate automatically to standard or critical review paths.
- **[INV-BRIGADE-EXIT-RAMP]** Post-research or pre-surgery fast closure releases locks, claims, and leased worktrees cleanly without review or merge ceremony while preserving unmerged commits on recovery branches.

## Adopted Patterns
- **[PAT-BRIGADE-EXITCODE-FSM]** Every state transition advances strictly via deterministic exit codes across verification gates.
- **[PAT-BRIGADE-BOUNDED-NAV]** Domain deeds and scoped concept glossaries are sliced on demand without loading full specifications into worker context.
- **[PAT-BRIGADE-ISSUES-SSOT]** Slice specifications and execution tickets resolve through the unified tracker chain (`gh-axi -> gh -> local`) with parent specifications cached ephemerally at the primary repository root.
- **[PAT-BRIGADE-DOCTOR-PREFLIGHT]** Cross-platform readiness checks probe installed tools non-destructively, classify the capability tier, and initialize machine configuration atomically.
- **[PAT-BRIGADE-NATIVE-FALLBACKS]** Cross-OS workflows degrade gracefully from optional external tools to native worktrees, direct interpreter wrappers, and artifact or browser subagent fallbacks without shell injection.
- **[PAT-BRIGADE-LIVE-TELEMETRY]** `brigade status` and `check-heat` compute live JSONL token heat and cache telemetry strictly read-only across promoted real CIDs and synthetic `swarm:*` entries while omitting empty blocks.

```mermaid
stateDiagram-v2
  [*] --> IDLE
  IDLE --> TRIAGE
  IDLE --> SURGERY
  TRIAGE --> SURGERY
  IDLE --> RED_TEST
  RED_TEST --> SURGERY
  SURGERY --> VERIFY
  VERIFY --> GATE
  GATE --> QA
  GATE --> REVIEW
  GATE --> STAGING
  QA --> REVIEW
  QA --> POLISH
  REVIEW --> POLISH
  REVIEW --> STAGING
  POLISH --> GATE
  STAGING --> COMPLETED
  STAGING --> AWAITING_MERGE
  COMPLETED --> IDLE
  AWAITING_MERGE --> IDLE
```
