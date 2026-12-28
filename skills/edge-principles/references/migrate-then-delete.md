# Migrate Callers, Then Delete Legacy APIs

Leaving old and new APIs alive side by side doubles the surface area every future change must maintain. Complete transitions cleanly in one wave.

## Rules

1. **Migrate Every Caller First:** Update all in-repo call sites, tests, and docs to use the new canonical interface inside the same isolated worktree.
2. **Delete Legacy APIs in the Same Wave:** Once callers are migrated and green, delete the legacy functions, deprecated exports, dead flags, and old types immediately.
3. **Zero Compatibility Shims:** Do **not** leave re-export wrappers, adapter shims, or parallel old/new paths "just in case".
4. **Verify Absence:** Run a scoped search (`git grep -n`) confirming zero remaining references to the deleted legacy symbol, then run the targeted tests and `gate.py`.

## Narrow Exception

Only external public packages with published semver contracts or multi-repo consumers outside the workspace require a staged deprecation window — and even then, state the removal ticket explicitly instead of keeping silent shims.
