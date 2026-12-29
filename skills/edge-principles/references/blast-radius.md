# Blast Radius & 5-Level Proof Ladder

`grep` for direct callers is **not** blast-radius analysis. It finds lexical imports, then misses the contracts that break silently at runtime.

## Look Where `grep` Stops

Always check past immediate edit sites across these hidden impact domains:

- **DB / Schema / Migrations:** Columns, constraints, defaults, indexes, and SQL queries that assume the old shape.
- **Wire / API Contracts:** JSON payloads, serialization formats, status codes, and external client expectations.
- **Hydration / SSR / Client Lifecycle:** Server-to-client prop boundaries, unmount/mount races, cache tags, and `revalidatePath` invalidation.
- **Transitive Consumers:** Indirect callers, event subscribers, background jobs, and downstream packages.

## The Single Key Safety Fact

State the **single safety fact** that must be true for the change to be safe (e.g., *"No persisted row or cached payload carries `legacy_status` after migration"*). Then prove it as high on the ladder as practical — require **`>= Level 3–4`** for non-trivial changes.

## 5-Level Proof Ladder

| Level | Evidence Type | Example |
| --- | --- | --- |
| **Level 1** | Assertion | "This looks safe / should not break." (Insufficient alone) |
| **Level 2** | `file:line` citation | Pointing to the exact guard, schema constraint, or caller line |
| **Level 3** | Failure-path walkthrough | Step-by-step trace of what happens under bad input, null, or rollback |
| **Level 4** | Executed real code / tests | Running hermetic tests, `gate.py`, or a minimal repro proving the fact |
| **Level 5** | Live app verification | End-to-end check against the running app, DB, or rendered UI |

Goldfish `EXAMINER` rejects hand-wavy Level 1 safety claims on contract, schema, or lifecycle changes.
