# Edge Plugin Context

Authoritative self-ontology for the `edge` plugin repository.

## Domain Map

| Domain | Paths | Owner | Contracts |
| :--- | :--- | :--- | :--- |
| `orchestration` | `skills/edge-orchestrator/**`, `skills/edge-pro/**`, `skills/edge-ultra/**`, `profiles/**`, `skills/edge-agentecho/**`, `skills/edge-technical-writing/**`, `skills/edge-gnhf/**`, `rules/**`, `agents/orchestrator.md`, `agents/spec-writer.md`, `agents/spec-critic.md`, `agents/researcher.md`, `tools/brigade/orchestrator_guard.py`, `tools/brigade/guard/**`, `tools/brigade/stations.py`, `tools/brigade/station_*.py`, `tools/brigade/spec_critic.py`, `tools/brigade/tier.py`, `tools/gnhf/**`, `hooks/**`, `hooks.json` | @edge-orchestration | `rules/context-system.md` |
| `brigade` | `tools/cli.py`, `tools/node/**`, `scripts/setup-node.*`, `tools/brigade/cli.py`, `tools/brigade/cli_ops/**`, `tools/brigade/fsm.py`, `tools/brigade/fsm_ops/**`, `tools/brigade/slice_store.py`, `tools/brigade/slice_guards.py`, `tools/brigade/locks.py`, `tools/brigade/proof_verifier.py`, `tools/brigade/models.py`, `tools/brigade/worktree.py`, `tools/brigade/worktree_git.py`, `tools/brigade/prototype.py`, `tools/brigade/prototype_tunnel.py`, `tools/brigade/tunnel*.py`, `tools/brigade/flight_recorder.py`, `tools/brigade/flight_*.py`, `tools/brigade/navigation.py`, `tools/brigade/nav/**`, `tools/brigade/tasks_bridge.py`, `tools/brigade/tracker_hooks.py`, `tools/brigade/tier_*.py`, `tools/brigade/refactor_receipt.py`, `tools/brigade/receipt_*.py`, `tools/tracker/**`, `tools/common/**`, `tools/doctor/**`, `bin/**`, `pyproject.toml`, `skills/edge-brigade/**`, `skills/edge-core-refactor/**`, `skills/edge-ui-refactor/**`, `agents/seam-architect.md`, `agents/coder.md`, `agents/surgeon.md` | @edge-brigade | - |
| `distill` | `tools/distill/**`, `tools/brigade/distill.py`, `skills/edge-distill/**` | @edge-distill | - |
| `drift` | `tools/drift/**`, `skills/edge-drift/**` | @edge-drift | `rules/context-system.md` |
| `quality-gates` | `tools/gate.py`, `tools/gate_*.py`, `tools/rules.py`, `tools/audit/**`, `tools/ui_audit/**`, `tools/test_audit/**`, `tools/radar/**`, `tools/mutator/**`, `tools/brigade/qa_fiber.py`, `tools/brigade/qa_fiber_*.py`, `tools/brigade/security_audit.py`, `tools/brigade/security/**`, `tools/brigade/smoke_routes.py`, `tools/brigade/smoke/**`, `skills/edge-audit/**`, `skills/edge-ui-audit/**`, `skills/edge-tests-audit-typescript/**`, `skills/edge-radar/**`, `skills/edge-mutator/**`, `skills/edge-security-audit/**`, `agents/examiner.md`, `agents/qa-engineer.md` | @edge-quality | - |
| `delivery` | `tools/brigade/ship_prep.py`, `tools/brigade/ship/**`, `tools/brigade/ship_tracker.py`, `skills/edge-ship/**`, `skills/edge-no-mistakes/**` | @edge-delivery | - |

## Observability Surface

| Surface | Location / Command | Notes |
| :--- | :--- | :--- |
| `Flight Recorder` | `tools/brigade/flight_recorder.py` | Bounded per-slice telemetry and learnings journal |
| `Heat Sentinel` | `tools/brigade/guard/transcript_scanner.py` | Live context-heat zone tracking and debounced warnings |
| `Gate CLI` | `uv run --no-project python tools/gate.py . --base main` | Deterministic static, complexity, observability, and type gates |
| `Drift CLI` | `uv run --no-project python tools/drift/cli.py check .` | Zero-token ontology and tracked-path drift verification |
| `Doctor Preflight` | `uv run --no-project python tools/doctor/cli.py check` | Cross-OS toolchain, hook integrity, and machine config diagnostics |
| `Brigade Status` | `uv run --no-project python tools/brigade/cli.py status` | Active slice FSM state, locks, and cache-hit telemetry |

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
| `federated-bus` | `LocalBusTransport`, `BusOfflineError` (`tools/node/bus.py`) | Stdlib-only local-folder holding bus transport with offline fail-closed detection |
| `delta-sync` | `sync_deltas`, `FileCursor` (`tools/node/delta_sync.py`) | Newline-aligned cursor delta sync with truncation/header-hash reset and atomic `.jsonl.gz` chunks |
| `zero-token-harvest` | `harvest_bus`, `materialize_bus_roots` (`tools/distill/bus_adapter.py`) | Zero-token federated bus harvest unpacking `<node_id>/<sid>` sessions without local cap/path filters |
| `2d-signal-weight` | `score_2d_signal_weight`, `CandidatePool.record_candidate` (`tools/distill/bus_adapter.py`, `tools/distill/candidate_pool.py`) | Two-dimensional project vs node weighting raising multi-node local priority without false core graduation |
| `cli-router` | `main` (`tools/cli.py`) | Top-level `edge` CLI dispatcher routing `node` and `doctor` subcommands |
| `node-cli` | `main` (`tools/node/cli.py`) | Subcommand CLI for `edge node init`, `sync`, `update`, and `repo-init` |
| `node-identity` | `build_node_id`, `parse_node_id`, `lock_brain_owner` (`tools/node/config.py`) | Deterministic `hostname__email_local__os` identity and fail-closed `.edge-node-owner` lock |
| `abac` | `validate_node_id`, `validate_shared_repo_branch_guard` (`tools/node/config.py`, `tools/brigade/worktree.py`) | Attribute-based access and naming guards across node IDs, bus ACLs, and shared-repo branches |
| `privacy-scrubber` | `scrub_record`, `scrub_text`, `anonymize_node_id` (`tools/node/privacy.py`) | Privacy tier boundary enforcement scrubbing PII, secrets, and home paths |
| `zero-pii` | `anonymize_node_id`, `scrub_record` (`tools/node/privacy.py`) | Deterministic `node-<sha256[:8]>` anonymization preventing PII leakage in shared packets |
| `ontology-registry` | `write_context_diff`, `detect_context_status` (`tools/node/bus.py`) | LF-normalized SHA-256 `CONTEXT.md` diff registry flagging `STALE_CONTEXT` and `CONTEXT_CONFLICT` |
| `pagination` | `_chunk_lines` (`tools/node/delta_sync.py`) | Bounded `<=2000` line and `<=512KB` delta chunking aligned to newline boundaries |
| `release-updater` | `apply_release`, `load_current_pointer` (`tools/node/updater.py`) | Channel-aware SHA-256 verified release swap with preflight gate and `previous_dir` rollback |
| `repo-init` | `init_repo`, `normalize_repo_url`, `aggregate_shared_projects` (`tools/node/repo_init.py`) | Fail-fast private GitHub repo bootstrap, guarded `CODEOWNERS`, and canonical `projects.json` registry |
| `role-tiered-heat-ssot` | `HeatThresholds`, `resolve_heat_thresholds`, `classify_heat_zone` (`tools/brigade/guard/heat_policy.py`) | Unified stdlib-only Worker/Orchestrator context-heat thresholds with env and `machine.json` overrides and half-open zone boundaries |
| `tail-seek-heat-sentinel` | `read_transcript_live_heat`, `bind_and_refresh_station`, `evaluate_self_heat_sentinel` (`tools/brigade/guard/transcript_scanner.py`, `tools/brigade/guard/station_store.py`, `tools/brigade/guard/pre_invocation.py`) | Bounded `<=64KB`-chunk `<5ms` EOF heat scanning, fork-safe real-CID promotion of `swarm:<name>` entries, and debounced `systemMessage` notices |
| `bloated-elephant-guard` | `_handle_message_heat_guard` (`tools/brigade/guard/swarm_guard.py`, `tools/brigade/guard/pre_tool.py`) | Pre-tool `post_message`/`send_message` heat gate advising on YELLOW and denying+marking EXHAUSTED on RED while keeping Orchestrator non-blocking |
| `cache-cold-drop-telemetry` | `analyze_steps_cache_telemetry`, `analyze_transcript_cache_telemetry`, `CacheTelemetrySummary` (`tools/common/cache_telemetry.py`, `tools/distill/models_economy.py`) | Zero-token stdlib session cache-hit % and same-model cold-drop detection surfaced in `brigade status` and `edge-distill` |
| `per-slice-state-store` | `resolve_slice_ref`, `finalize_slice_record`, `migrate_legacy_brigade_if_needed` (`tools/brigade/slice_store.py`) | Primary-root isolated per-slice state and checkpoint storage with 3-tier `--slice` resolution, legacy migration, and locked terminal history compaction |
| `slice-admission-guard` | `admit_and_claim_slice`, `release_slice_claim`, `AdmissionResult` (`tools/brigade/slice_guards.py`) | Locked atomic admission enforcing concurrency cap, unconditional identity uniqueness, normalized file-overlap checks, and undeclared-scope warnings |
| `self-healing-file-locks` | `acquire_merge_lock`, `acquire_qa_lock`, `read_active_locks` (`tools/brigade/locks.py`) | Stdlib exclusive lockfiles with dead-process/TTL merge reclaim, slice-owned QA slot locking, and deterministic auto-release on state exit |
| `observability-surface` | `parse_context_v1_2`, `ContextV12Meta` (`tools/drift/domain_doc.py`, `tools/brigade/nav/docs.py`) | Optional v1.2 pointer table indexing runtime logs, telemetry, health probes, and diagnostic commands inside bounded navigation |
| `observability-hygiene-gate` | `find_observability_hygiene_violations`, `check_observability_hygiene` (`tools/gate_static.py`, `tools/gate_checks.py`) | Unconditional diff-scoped gate rejecting empty TS/JS catch blocks, silent Python broad except handlers, and newly added legacy Puppeteer imports |
| `python-type-annotation-gate` | `find_python_annotation_violations`, `check_python_type_annotations` (`tools/gate_static.py`, `tools/gate_checks.py`) | Unconditional diff-scoped stdlib AST gate requiring explicit param and return annotations on changed public Python functions |
| `determinize-first-classifier` | `classify_determinizability` (`tools/distill/lexical_gate.py`, `tools/distill/candidate_pool.py`) | Zero-token regex classifier routing mechanically enforceable rule candidates to `gate_rule`, `linter`, `hook`, or `test` channels |
| `prose-demotion` | `cmd_candidates`, `CandidateRule` (`tools/distill/cli_cmds.py`, `tools/distill/models_candidates.py`) | Decision-card workflow demoting deterministically checkable prose rules out of agent rubrics into executable enforcement channels |
| `system-chrome-playwright` | `resolve_system_chrome`, `_playwright_node_probe` (`tools/brigade/smoke/probe.py`, `tools/doctor/checks.py`) | Cross-OS `CHROME_BIN` and system Chrome resolution powering `@playwright/test` probes with `PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1` |
| `e2e-trigger-rubric` | `evaluate_e2e_rubric`, `cmd_triage_e2e` (`tools/brigade/e2e_rubric.py`, `tools/brigade/cli_ops/qa_tier_cmds.py`) | Deterministic 6-trigger E2E triage auto-persisted in `start-slice` returning `PLAYWRIGHT_E2E`, `STATIC_VISUAL_ONLY`, or `UNIT_ONLY` and enforcing Golden Journey append |
| `tiered-blast-radius` | `classify_slice_tier`, `check_trivial_diff_bounds` (`tools/brigade/slice_tier.py`, `tools/brigade/fsm_ops/advance_dispatch.py`) | Deterministic 3-tier slice routing (`trivial`, `standard`, `critical`) with diff-verified `GATE -> STAGING` fast-track and auto-escalation |
| `post-research-exit-ramp` | `fast_close`, `cmd_fast_close` (`tools/brigade/fsm_ops/ship_finish.py`, `tools/brigade/cli_ops/slice_cmds.py`) | Clean post-research/pre-surgery slice exit ramp releasing locks, claims, and worktrees while preserving unmerged commits |
| `goldfish-unique-handle` | `allocate_goldfish_handle`, `_rewrite_colliding_goldfish_name` (`tools/brigade/guard/swarm_guard.py`, `tools/brigade/station_dispatch.py`) | Monotonic collision-free handle allocation for ephemeral Goldfish roles avoiding all non-terminated Swarm handles |
