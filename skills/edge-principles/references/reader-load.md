# Human-Centered Structural Reader-Load Rubric

Readability for a human PR reviewer is a structural property, not a guess about minutes on a stopwatch. LLMs misestimate human reading speed badly, so Edge **bans** naive wall-clock timer heuristics.

## Anti-Pattern: Wall-Clock Time Guessing (Banned)

- **Do NOT** use wall-clock time heuristics or reading-time targets such as `<30s` or `30-second` review rules as acceptance criteria.
- **Reject** any review note claiming a diff is "readable because it takes under 30 seconds" — never grade structure by timer guesses.

## Two Structural Axes (Human PR Reviewer Load)

Goldfish `EXAMINER` and `SURGEON` evaluate every refactor or diff along two verifiable structural axes:

### 1. Hop Delta (`<= 0`)

Count the indirection hops a human reviewer must trace from entry point to state mutation or side effect.

- **Target:** `Hop Delta <= 0` — hops must shrink or hold flat while deleting branches or duplication.
- **Reject:** New single-caller wrappers, pass-through helper files, or mechanical `part1.ts` / `part2.ts` splits that raise hop count without isolating a real boundary.

### 2. Mutable State Scope Delta (`<= 0`)

Rank mutable state from smallest (safest) to largest (hardest for a human to track):

`pure return > local > field > module > global`

- **Target:** `Mutable State Scope Delta <= 0` — push state inward toward pure returns and locals; never widen scope from local to module/global just to pass data between helpers.
- **Derive, do not sync:** Compute values from the single owner instead of mirroring state across variables or stores.
- **State invariants once at boundaries:** Validate at the perimeter so inner functions do not repeat defensive checks.
