# Subtract Before You Add & Laziness Protocol

Complexity compounds faster than features. `SURGEON` and `CODER` remove dead weight before introducing structure, and revert speculative tweaks that do not earn their keep.

## `subtract-before-you-add`

In commit 1 (or the first pass inside the isolated worktree), delete before creating:

- Remove dead code, unused exports, unreachable flags, and obsolete branches.
- Inline single-caller wrappers that only forward arguments and add indirection.
- Prune stale fallback paths and leftover comments describing deleted behavior.
- Never design a new abstraction around code that should not exist.

If deletion alone shrinks the problem enough, stop there.

## `laziness-protocol`

Every kept change must pay for its maintenance cost in measured value or removed risk.

- Revert speculative "might help" tweaks that produce no measurable gain above the noise floor or fail to reduce structural complexity.
- Do not keep defensive branches, extra caching layers, or micro-optimizations whose benefit is only theoretical.
- One unmotivated line kept today becomes a permanent burden for future human reviewers and `EXAMINER` audits.
- When in doubt between keeping a clever tweak and reverting it to a simpler baseline, **revert**.
