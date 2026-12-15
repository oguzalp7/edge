# Edge Plugin Context

Authoritative self-ontology for the `edge` plugin repository.

## Domain Map

| Domain | Paths | Owner |
| :--- | :--- | :--- |
| `orchestration` | `skills/edge-orchestrator/**`, `skills/edge-pro/**`, `skills/edge-ultra/**`, `profiles/**`, `skills/edge-agentecho/**`, `skills/edge-technical-writing/**`, `skills/edge-gnhf/**`, `rules/**`, `agents/orchestrator.md`, `agents/spec-writer.md`, `agents/spec-critic.md`, `agents/researcher.md`, `tools/brigade/orchestrator_guard.py`, `tools/brigade/guard/**`, `tools/brigade/stations.py`, `tools/brigade/station_*.py`, `tools/brigade/spec_critic.py`, `tools/brigade/tier.py`, `tools/gnhf/**`, `hooks/**`, `hooks.json` | @edge-orchestration |
| `brigade` | `tools/brigade/cli.py`, `tools/brigade/cli_ops/**`, `tools/brigade/fsm.py`, `tools/brigade/fsm_ops/**`, `tools/brigade/proof_verifier.py`, `tools/brigade/models.py`, `tools/brigade/worktree.py`, `tools/brigade/worktree_git.py`, `tools/brigade/prototype.py`, `tools/brigade/prototype_tunnel.py`, `tools/brigade/tunnel*.py`, `tools/brigade/flight_recorder.py`, `tools/brigade/flight_*.py`, `tools/brigade/navigation.py`, `tools/brigade/nav/**`, `tools/brigade/tasks_bridge.py`, `tools/brigade/tracker_hooks.py`, `tools/brigade/tier_*.py`, `tools/brigade/refactor_receipt.py`, `tools/brigade/receipt_*.py`, `tools/tracker/**`, `tools/common/**`, `tools/doctor/**`, `bin/**`, `pyproject.toml`, `skills/edge-brigade/**`, `skills/edge-core-refactor/**`, `skills/edge-ui-refactor/**`, `agents/seam-architect.md`, `agents/coder.md`, `agents/surgeon.md` | @edge-brigade |
| `distill` | `tools/distill/**`, `tools/brigade/distill.py`, `skills/edge-distill/**` | @edge-distill |
| `drift` | `tools/drift/**`, `skills/edge-drift/**` | @edge-drift |
| `quality-gates` | `tools/gate.py`, `tools/gate_*.py`, `tools/rules.py`, `tools/audit/**`, `tools/ui_audit/**`, `tools/test_audit/**`, `tools/radar/**`, `tools/mutator/**`, `tools/brigade/qa_fiber.py`, `tools/brigade/qa_fiber_*.py`, `tools/brigade/security_audit.py`, `tools/brigade/security/**`, `tools/brigade/smoke_routes.py`, `tools/brigade/smoke/**`, `skills/edge-audit/**`, `skills/edge-ui-audit/**`, `skills/edge-tests-audit-typescript/**`, `skills/edge-radar/**`, `skills/edge-mutator/**`, `skills/edge-security-audit/**`, `agents/examiner.md`, `agents/qa-engineer.md` | @edge-quality |
| `delivery` | `tools/brigade/ship_prep.py`, `tools/brigade/ship/**`, `tools/brigade/ship_tracker.py`, `skills/edge-ship/**`, `skills/edge-no-mistakes/**` | @edge-delivery |

## Closed Concept Glossary

| Concept | Code Symbol / File | Meaning |
| :--- | :--- | :--- |
| `zero-handoff-guard` | `handle_pre_tool`, `handle_pre_invocation` (`tools/brigade/orchestrator_guard.py`) | Hard hook gate blocking orchestrator source/test mutations and unsealed transitions |
| `session-gated-hooks` | `should_enforce_hooks`, `main` (`hooks/dispatch.py`) | Gating lifecycle hooks strictly to activated orchestrator or station sessions |
| `fail-open-dispatch` | `_fail_open_response`, `_read_stdin_payload` (`hooks/dispatch.py`) | Emitting safe allow/empty responses with exit zero on missing runtime or internal errors |
| `cross-os-runtime-env` | `detect_os_mode`, `resolve_host_path`, `get_antigravity_data_dir` (`tools/common/env.py`) | Stdlib OS detection, host/guest path normalization, and split-brain-free data dir resolution |
| `doctor-preflight` | `probe_binary`, `check_hooks_health`, `build_capability_matrix` (`tools/doctor/checks.py`, `tools/doctor/cli.py`) | Read-only cross-OS toolchain probe, hook integrity check, and atomic machine config init |
| `elephant-station-reuse` | `StationStore`, `find_active_station` (`tools/brigade/orchestrator_guard.py`) | Persistent role reuse via `send_message` in the green token zone |
| `goldfish-ephemeral-review` | `run_spec_critique`, `StationRegistry` (`tools/brigade/spec_critic.py`, `tools/brigade/stations.py`) | Fresh zero-history spawn for `SPEC_CRITIC` and `EXAMINER` to prevent bias |
| `strategic-context-fork` | `build_swarm_dispatch_directive` (`tools/brigade/stations.py`) | Forking reviewer context from `spec_writer` or `researcher`, never `coder`/`surgeon` |
| `zero-touch-worktree` | `acquire_worktree`, `return_worktree` (`tools/brigade/worktree.py`) | Mandatory Treehouse worktree isolation before code or test edits |
| `exit-code-fsm` | `BrigadeFSM`, `ProofVerifier` (`tools/brigade/fsm.py`) | Deterministic phase transition state machine driven by CLI exit codes |
| `atomic-state-store` | `DriftStateStore.save`, `FlightRecorder` (`tools/drift/models.py`, `tools/brigade/flight_recorder.py`) | Crash-safe temp-write and `os.replace` persistence for `.edge/` state |
| `bounded-navigation` | `build_navigation_context` (`tools/brigade/navigation.py`) | Bounded <=15-line domain/index/glossary context slice with `[STALE]` checking |
| `github-issues-ssot` | `resolve_backend`, `GhAxiBackend`, `LocalTrackerBackend` (`tools/tracker/backends.py`, `tools/tracker/gh_axi_backend.py`, `tools/tracker/local_backend.py`) | GitHub Issues and native sub-issues SSOT (`gh-axi -> gh -> local`) with offline/no-remote fallback |
| `fail-fast-tracker-auth` | `TrackerAuthError`, `preflight_ticket_tracker` (`tools/tracker/models.py`, `tools/brigade/tracker_hooks.py`) | Fail-fast exit code 2 preflight on missing binary or auth/network failure before git mutations |
| `ephemeral-spec-cache` | `cache_issue_spec`, `resolve_slice_issue_spec` (`tools/tracker/cache.py`, `tools/brigade/tracker_hooks.py`) | Non-archived primary-root local cache of tracker issue specifications |
| `watermark-harvest` | `TranscriptGraphHarvester`, `DistillWatermarkState` (`tools/distill/harvester.py`, `tools/distill/models.py`) | Incremental zero-token session harvesting keyed by conversation watermark |
| `lexical-stack-gate` | `LexicalStackGate`, `CandidatePool` (`tools/distill/state.py`) | Deterministic classification between `REPO_LOCAL` overlays and `PLUGIN_CANDIDATE` rules |
| `line-budget-ceiling` | `check_line_budget`, `collect_budget_targets` (`tools/distill/state.py`) | Hard physical line caps on agent rubrics (`<=60`L) and station overlays (`<=40`L) |
| `zero-token-drift-gate` | `check_drift`, `validate_ontology` (`tools/drift/scanner.py`) | SHA and `tracked_paths` diff gate plus deterministic ontology validator |
| `domain-deed` | `CanonicalDomainDoc`, `parse_canonical_domain_doc` (`tools/drift/models.py`) | Authoritative in-place `docs/<domain>/DOMAIN.md` contract ("Tapu") |
| `deterministic-quality-gate` | `EdgeVerificationGate`, `check_differential_mutation_gate` (`tools/gate.py`) | Pre-LLM static gate enforcing migration lock, layer purity, and differential checks |
| `complexity-ceiling` | `analyze_file_crap`, `compute_crap` (`tools/audit/crapper.py`) | Cyclomatic complexity non-regression and `CC <= 10` ceiling on clean/new files |
| `two-tier-delivery` | `prepare_ship_payload`, `validate_branch_topology` (`tools/brigade/ship_prep.py`) | Enforced `worktree -> development -> staging` split-PR and release-PR chain |
| `refactor-receipt-binding` | `RefactorReceipt`, `RefactorReceiptVerifier` (`tools/brigade/refactor_receipt.py`) | Commit-SHA and file-hash bound receipt sealing zero-behavior-change refactors |
| `one-way-door-brake` | `classify_merge_danger` (`tools/brigade/ship_prep.py`) | Automatic merge brake for public API breaks, auth paths, or oversized diffs |
| `stack-profile` | `StackProfile`, `resolve_active_profiles` (`tools/common/profiles.py`) | Composable multi-layer stack overlay (`profile.json`, `agents/*.md`, `PLAYBOOK.md`) with deterministic precedence |
| `profile-gate-routing` | `has_profile_capability`, `is_stack_gate_enabled` (`tools/common/profiles.py`, `tools/gate.py`) | Conditional activation of stack-bound static checks, migration locks, and delivery topology |
| `stdlib-hook-facade` | `handle_pre_tool`, `handle_pre_invocation` (`tools/brigade/orchestrator_guard.py`, `tools/brigade/guard/`) | Zero-external-dep `<50ms` lifecycle hook facade preserving monkeypatch seams over lazy-loaded subpackages |
| `native-worktree-fallback` | `acquire_git_worktree`, `return_git_worktree`, `prune_git_worktrees` (`tools/brigade/worktree_git.py`) | Outside-repo native git worktree pool with ancestry-guarded and commit-preserving cleanup |
| `native-station-critic` | `build_spec_critic_dispatch`, `resolve_subagent_model` (`tools/brigade/station_dispatch.py`, `tools/brigade/tier_ssot.py`) | Cross-OS native Swarm or subagent dispatch for `SPEC_CRITIC` when `agy` CLI is absent |
| `cross-os-visual-bridge` | `execute_prototype_action`, `read_lavish_sessions` (`tools/brigade/prototype.py`) | Windows-safe `lavish-axi`, `npx`, and HTML artifact bridge with pure-Python session state reader |
| `cross-os-cli-entrypoints` | `main` (`tools/brigade/cli.py`, `tools/doctor/cli.py`) | Cross-platform console scripts and shell or batch wrapper entrypoints for Edge CLIs |
| `live-tier-ssot-sync` | `get_tier_status`, `set_station_model` (`tools/brigade/tier.py`, `tools/brigade/tier_ssot.py`) | Persisting minimal `{tier, branch, overrides, updated_at}` in shared `edge_tier.json` and dynamically merging `station_models.json` SSOT |
| `swarm-anti-graveyard` | `_handle_swarm_guard`, `SWARM_STALE_TTL_SECONDS` (`tools/brigade/guard/swarm_guard.py`, `tools/brigade/guard/swarm_ssot.py`) | Enforcing `post_message` elephant reuse on `swarm(action="add")` with stale-TTL recovery, Goldfish rotation, and sharding exemptions |
| `p2p-swarm-relay` | `get_next_station_handoff`, `_handle_brigade_cli_guard` (`tools/brigade/fsm_ops/handoff.py`, `tools/brigade/guard/cli_guard.py`) | Deterministic `brigade advance` `SWARM_RELAY` peer handoffs enforced by role-scoped Brigade CLI ownership guards |
| `artifact-approval-gate` | `build_spec_critic_dispatch`, `build_spec_writer_prompt` (`tools/brigade/station_dispatch.py`, `tools/brigade/station_prompts_plan.py`) | Single Brain Artifact P2P critic loop and human approval gate before GitHub issue creation |
| `human-first-pr-briefing` | `summarize_numstat`, `discover_tracker_spec_candidates` (`tools/brigade/ship/numstat.py`, `tools/brigade/ship_tracker.py`) | Bounded 1-Minute Briefing PRs with numstat split, anchor-only zero-disk discovery, and concrete evidence |
| `omit-empty-artifacts` | `FlightRecorder.save`, `_render_drift_report` (`tools/brigade/flight_recorder.py`, `tools/drift/diff_checks.py`) | Suppressing empty learnings files and clean-only drift detail blocks to eliminate artifact noise |
| `managed-lavish-tunnel` | `ensure_tunnel_for_session`, `TunnelLoopbackProxy` (`tools/brigade/tunnel.py`, `tools/brigade/tunnel_proxy.py`) | Ref-counted validating-rewrite loopback proxy and Cloudflare Quick Tunnel failing open to local preview |
