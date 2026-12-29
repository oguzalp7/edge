# Stack Overlay: TypeScript Surgeon (`typescript`)

1. **TypeScript Baseline & Verification:**
   - Run `npx tsc --noEmit` and `npm run test:unit` (Vitest) BEFORE touching code and after every extraction step; both must exit `0`.
2. **Type-Safety & Dead-Code Cleanup:**
   - Eliminate `any`, `as unknown as`, `@ts-*` suppressions, postfix `!`, and production `console.log(...)` in touched files.
   - Delete shallow 1-line pass-through wrappers (`Zero-Wrapper`) and unreferenced exports; consolidate behind deep TypeScript interfaces.
   - **Shape & Micro-Clones (`>=70%`, `Shape Clone Gate` / `gate.py`):** Resolve diff-scoped `RULE-TS-ZOD-INTERFACE-DUP`, `RULE-TS-SIBLING-TYPE`, `RULE-TS-UI-PROPS-CLONE`, and `RULE-TS-MICRO-CLONE` via `z.infer`, `Base & Delta` (`Pick`/`Omit`), or a parameterized helper (`// edge-allow: sibling-shape <reason>` only with justification).
   - **`subtract-before-you-add` & `migrate-callers-then-delete-legacy-apis`:** Delete dead code/wrappers first; migrate all callers and delete legacy APIs in the same wave (zero shims).
   - **`build-the-lever` & `laziness-protocol`:** For repetitive 3+ file swaps, do 1 by hand, write a rerunnable script/codemod, prove on unit 1, and apply; revert speculative tweaks that do not earn their keep.
   - Preserve exported public signatures unless breaking them is explicitly authorized by the refactor ticket.
