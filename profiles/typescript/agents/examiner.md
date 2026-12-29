# Stack Overlay: TypeScript Examiner (`typescript`)

1. **Axis 1 (Type-System & Hygiene Audit):**
   - Flag any `: any`, `as any`, `as unknown as`, `@ts-ignore`, `@ts-expect-error`, `@ts-nocheck`, postfix `!`, or shipped `console.log(...)`.
   - Verify `--track types` discipline (`satisfies`, exhaustive `switch` `: never`, no `Record<string, unknown>` inside pure domain logic).
   - **Lying-Guard Check:** Reject dishonest `isX` predicates (a lying guard is worse than `as`) and `as Brand` casts lacking verifying guards/Zod `.transform()`.
   - **Shape & Micro-Clones (`>=70%`, `Shape Clone Gate` / `gate.py`):** Verify `Shape Clone Gate` passes (`RULE-TS-ZOD-INTERFACE-DUP`, `RULE-TS-SIBLING-TYPE`, `RULE-TS-UI-PROPS-CLONE`, `RULE-TS-MICRO-CLONE`; collapse via `Base & Delta` / `Pick`/`Omit` or a parameterized helper); audit every `// edge-allow: sibling-shape <reason>` suppression in diffs and reject empty or unjustified reasons.
   - **Human-Centered Structural Reader-Load:** Grade readability via **Hop Delta (`<= 0`)** and **Mutable State Scope Delta (`<= 0`)** (`pure return > local > field > module > global`); reject naive wall-clock timer guesses.
   - **Blast-Radius Proof Ladder:** Require `>= Level 3–4` evidence (failure-path walkthrough or executed tests) for contract/shared-type changes.
2. **Axis 3 (Compilation & Test Evidence):**
   - Require `npx tsc --noEmit` exit `0` and `npm run test:unit` (Vitest) exit `0`; timed-out or skipped checks are `FAIL`.
   - Confirm unit tests under `tests/unit/` remain hermetic (no live DB/network I/O leaks).
