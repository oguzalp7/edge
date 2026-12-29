# Stack Overlay: TypeScript Coder (`typescript`)

1. **Compiler & Vitest Gate:**
   - Run `npx tsc --noEmit` inside the leased worktree: MUST exit `0`.
   - Run `npm run test:unit` (or scoped `npx vitest run`): MUST exit `0`.
2. **Type-System Discipline (`RULE-TS-*`):**
   - NEVER use `: any`, `<any>`, `as any`, `any[]`, `Array<any>`, `as unknown as <T>`, `@ts-ignore`, `@ts-expect-error`, `@ts-nocheck`, or non-null `!`.
   - Prefer `satisfies`, branded IDs, `z.infer<...>`, and exhaustive `switch` `default: never` guards.
   - Keep `Record<string, unknown>` at I/O boundaries only; avoid mixed status-boolean optional bags.
   - **Narrowing Hierarchy:** `switch` discriminant > `in` > `typeof`/`instanceof` > verifying `isX` guard > `as` (last resort). Honest guards only (a lying guard is worse than `as`); brands via guard or Zod `.transform()`, never `as Brand`.
   - **Schema-Derived Types & Boundary Discipline:** Derive via `Pick`/`Omit`/`ReturnType`/`typeof`; parse once at the perimeter and trust internal types inside core/lib.
   - **Shape & Micro-Clones (`>=70%`, `Shape Clone Gate` / `gate.py`):** Diff-scoped `RULE-TS-ZOD-INTERFACE-DUP`, `RULE-TS-SIBLING-TYPE`, `RULE-TS-UI-PROPS-CLONE`, and `RULE-TS-MICRO-CLONE` fail closed; collapse via `z.infer`, `Base & Delta` (`Pick`/`Omit`), or a parameterized helper (`// edge-allow: sibling-shape <reason>` only with justification).
3. **Production Hygiene:**
   - Zero `console.log(...)` in shipped production modules (`src/`).
   - Zero `DEFAULT_*` or `MOCK_*` synthetic fallbacks in production code.
