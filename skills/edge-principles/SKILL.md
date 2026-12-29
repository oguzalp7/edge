---
name: edge-principles
description: Progressive-disclosure engineering principles hub for Edge stations (CODER, SURGEON, SEAM_ARCHITECT, EXAMINER). Load only the specific reference leaf needed for the active task.
---

# Edge Engineering Principles Hub

Load **only** the leaf reference that matches the problem in front of you. Keep station context lean; do not read all nine leaves at once.

## Routing Table

| Principle Leaf | Load When | Core Mechanism |
| --- | --- | --- |
| [explain-the-number.md](references/explain-the-number.md) | Before optimizing, benchmarking, or looping on a metric | Ground workload, sensitivity proof, noise floor, bottleneck/limiter |
| [subtract-and-laziness.md](references/subtract-and-laziness.md) | Refactoring, cleaning up, or tuning existing code | `subtract-before-you-add` + `laziness-protocol` revert rule |
| [reader-load.md](references/reader-load.md) | Judging PR readability or structural simplicity | Hop Delta `<= 0` & Mutable State Scope Delta `<= 0` (no wall-clock timers) |
| [build-the-lever.md](references/build-the-lever.md) | Repeating the same edit across 3+ files or units | 1 manual unit -> small rerunnable script -> prove -> apply |
| [attack-the-premise.md](references/attack-the-premise.md) | After 2 consecutive failures/rejects on the same approach | Stop before attempt 3, state hidden premise in 1 sentence, test directly |
| [blast-radius.md](references/blast-radius.md) | Changing contracts, schemas, state lifecycles, or shared APIs | Beyond grep (DB/wire/hydration/consumers) + 5-Level Proof Ladder |
| [show-me-your-work.md](references/show-me-your-work.md) | Running iterative loops or preparing Goldfish `EXAMINER` review | Append-only `decision.tsv`, transcript cross-check, `Attention` section |
| [boundary-and-behavior-tests.md](references/boundary-and-behavior-tests.md) | Writing `SEAM_ARCHITECT` tests or validating external inputs | Parse once at perimeter + 2-edit behavior-vs-implementation litmus |
| [migrate-then-delete.md](references/migrate-then-delete.md) | Replacing an API, helper, or pattern with a new one | Migrate all callers and delete legacy APIs in the same wave; zero shims |

## Related Playbooks

- **Recipe 1 — Bounded Hillclimb** (smooth single-metric optimization): [`../../rules/playbooks/hillclimb.md`](../../rules/playbooks/hillclimb.md)
- **Recipe 2 — Contract-Pinned Refactor** (structural decomposition): [`../../rules/refactor.md`](../../rules/refactor.md)
