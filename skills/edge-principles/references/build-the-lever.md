# Build the Lever

When a refactor or cleanup repeats the same mechanical edit across multiple files (typically 3+ targets), hand-editing every site is slow and error-prone. Build a small, rerunnable lever inside your worktree instead.

## Four-Step Sequence

1. **Do 1 Unit by Hand:** Complete the first target unit manually to discover real edge cases, imports, formatting, and contract nuances.
2. **Write a Small Rerunnable Script / Codemod:** Capture the transformation (and optionally a matching verifier check) as a tiny, idempotent script or codemod. Prefer deterministic AST/regex transforms over ad-hoc manual edits.
3. **Prove on Unit 1:** Reset or dry-run the lever against unit 1 and compare the diff against your manual edit. Verify the script produces clean output with zero collateral edits.
4. **Apply Across Remaining Targets:** Run the proven lever across the remaining batch, then verify with tests and `gate.py` once.

## Rules

- Do **not** build a framework for a 2-file edit — just edit them directly.
- Delete one-off temporary scripts before committing unless the repository explicitly wants a reusable tool.
- Log the lever run as a single verified step in your work trail so `EXAMINER` can reproduce or inspect the rule rather than guessing at 20 manual diffs.
