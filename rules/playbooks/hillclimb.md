# Playbook: Bounded Hillclimb (Recipe 1)

Use this playbook for iterative, measurable optimization loops where progress is tracked by a single deterministic number.

## Scope Guard (When NOT to Use)

- **ONLY for:** Smooth, deterministic, single-metric optimization (e.g., latency p95, query count, bundle bytes, allocation count, solver score).
- **NOT for structural God-file refactoring:** Never use hillclimb loops for structural decomposition, layer extraction, or UI primitive migration. Route structural refactoring to [`rules/refactor.md`](../refactor.md) (Recipe 2 — Contract-Pinned Refactor).

## 5-Step Bounded Loop

### Step 1 — Explain & Freeze the Metric
Load [`skills/edge-principles/references/explain-the-number.md`](../../skills/edge-principles/references/explain-the-number.md).
- Freeze **one single smooth metric** and its exact harness command before any edit.
- Run a **sensitivity proof** (1 clean sample vs 1 intentionally degraded sample) to prove the harness reacts.
- Measure the **noise floor** and set a strict **stop predicate** (target reached, plateau limit, or iteration cap).
- Lock **counter-metrics** that must never regress: `tsc`/typecheck `== 0`, tests green, zero new `as` / `@ts-ignore`, and `gate.py` passing.

### Step 2 — Initialize the Append-Only Trail
Load [`skills/edge-principles/references/show-me-your-work.md`](../../skills/edge-principles/references/show-me-your-work.md).
- Create `.edge/hillclimb/<slug>/decision.tsv` with header:
  `ts	iter	hypothesis	files	before	after	delta	gate	verdict	evidence`
- Never edit or erase prior rows; append a new `supersede` row if a prior decision changes.

### Step 3 — 1-Hypothesis Keep/Revert Loop (Isolated Worktree)
Execute strictly inside the leased isolated worktree (`SURGEON` or `CODER`). Never touch the primary checkout.
- Propose **one hypothesis** targeting the active bottleneck/limiter.
- Apply the minimal change and measure both the frozen metric and all counter-metrics.
- **Keep + atomic commit** only if `delta` beats the noise floor **and** every counter-metric passes.
- Otherwise **full revert** immediately (`laziness-protocol`) — do not keep speculative "might help" tweaks.
- Append the exact row (`keep` or `revert`) to `.edge/hillclimb/<slug>/decision.tsv`.

### Step 4 — Circuit Breaker & Plateau Pivot
Load [`skills/edge-principles/references/attack-the-premise.md`](../../skills/edge-principles/references/attack-the-premise.md) and [`build-the-lever.md`](../../skills/edge-principles/references/build-the-lever.md).
- After **2 consecutive rejects/failures** sharing a premise: **STOP** before attempt 3, write the hidden premise in 1 plain sentence, and test it directly.
- After **3 consecutive rejects** on a plateau: switch optimization category or build a rerunnable lever/profiler script before continuing.

### Step 5 — Goldfish `EXAMINER` Cross-Model Trail Audit
- Dispatch a fresh, cross-model Goldfish `EXAMINER` (zero prior `CODER`/`SURGEON` context) to inspect the diff, transcript, and `.edge/hillclimb/<slug>/decision.tsv`.
- The audit must verify numbers match executed output and emit an **`Attention`** section flagging borderline deltas, untested premises, or skipped counter-metrics.
