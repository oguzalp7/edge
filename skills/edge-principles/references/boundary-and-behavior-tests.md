# Boundary Discipline & Behavior Tests

Good tests pin what callers rely on, not how internals happen to be wired today. `SEAM_ARCHITECT` applies both rules below when writing RED or characterization tests.

## Boundary Discipline

- **Parse and validate once at the perimeter** (HTTP routes, Server Actions, CLI args, DB reads, external webhooks).
- Convert raw/untrusted shapes into strongly typed domain values right at the edge.
- Inside core/lib modules, trust the validated internal types — avoid redundant null-checks or duplicate defensive parsing at every internal hop.

## Test Behavior, Not Implementation (2-Edit Litmus Test)

Before committing a test, run the **2-edit litmus test** mentally or on paper:

1. **Edit 1 — Break the Behavior:** Intentionally alter the externally observable output, state change, or error contract. The test **must FAIL**.
2. **Edit 2 — Refactor the Internals:** Rename private helpers, split/inline internal functions, or swap internal data structures while preserving exact observable behavior. The test **must PASS**.

If Edit 2 breaks the test, it is coupled to implementation details (mock call order, private helper names, internal state shape). Rewrite the assertion against the public boundary before handing off to `CODER` or `SURGEON`.
