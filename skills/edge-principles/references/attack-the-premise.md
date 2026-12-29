# Attack the Premise

Repeating a failing fix with small tweaks wastes turns and pollutes the worktree. Break out early by attacking the assumption underneath the failures.

## Circuit Breaker Rules

1. **2 Consecutive Failures -> STOP Before Attempt 3:**
   When `CODER`, `SURGEON`, or a hillclimb loop hits 2 consecutive failures or rejects sharing the same premise, **STOP** immediately before starting attempt 3.
2. **Write the Hidden Premise in 1 Sentence:**
   State the implicit belief behind both failed attempts in one plain sentence (e.g., *"This latency spike comes from JSON serialization inside the route handler."*).
3. **Test the Premise Directly:**
   Design a minimal probe, log check, or micro-test that directly confirms or refutes that single sentence — do not write another speculative fix yet.
4. **3-Reject Plateau Pivot:**
   After 3 rejected candidates on a plateau (no delta beating the noise floor), switch optimization/refactor category entirely or pause to [`build-the-lever.md`](build-the-lever.md).

## Exit Check

Before attempt 3 proceeds, record what the direct premise test proved: either the premise held (explain why attempts 1–2 missed the target) or the premise was false (state the new premise and evidence).
