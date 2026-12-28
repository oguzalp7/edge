# Next.js + Drizzle + Tailwind Stack Profile Playbook (`nextjs-drizzle-tailwind`)

Full-stack preset extending `typescript` with Next.js App Router, Drizzle ORM `MigrationGate`, Server Action -> Repository layering, pure Tailwind dual-theme/Lucide a11y, and Coolify two-tier delivery (`development -> staging -> production`).

## 1. Next.js App Router & Server Actions
- **Thin Controllers (`src/actions/**`, `app/actions/**`, `*/actions/*.ts*`):** Validate input, enforce `requireAuth()` + resource ABAC (`tenantId`/`orgId`/`ownerId`), guard mutation idempotency (`safe-action.ts`, DB `UNIQUE`/`ON CONFLICT`, `idempotencyKey`), and call `revalidatePath(...)` on mutations.
- **Dynamic SSR & Pagination:** Export `export const dynamic = "force-dynamic"` on DB-reading App Router pages/layouts. Default list queries to `{ items, total, page, pageSize }` + URL `searchParams`.
- **Submit Lock & Optimistic Rollback:** Lock in-flight UI controls with `disabled={isPending}`; on `!res.success` roll back optimistic state (`rollback`) and surface a visible error.

## 2. Drizzle ORM & `MigrationGate`
- **Layer Leakage (`SQL_LEAK_PATTERN`):** Isolate all `db.select`, `db.insert`, `db.update`, `db.delete`, `db.transaction`, and `db.query` calls inside `src/lib/<domain>/repository.ts` (`0` direct `db.*` calls in Server Actions or `.tsx` files).
- **`MigrationGate`:** Refactor tracks NEVER touch `src/db/schema/*`, `drizzle/*`, or `src/db/migrations/*` (auto-resolved via `drizzle.config.*` / `AGENTS.md`). Feature slices require `allow_schema_migration: true` for schema edits.
- **Pure Domain Cores:** Extract date/state/pricing logic into `src/core/<domain>/` with `0` DB imports and `CC <= 10` per new file.
- **Grep-Beyond Blast-Radius Checklist:** `grep` for callers is never enough; verify DB columns/migrations, JSON wire payloads, SSR/client hydration & unmount lifecycles, and `revalidatePath` invalidation.

## 3. Pure Tailwind Dual-Theme, Lucide A11y & Zero-Wrapper UI
- **Pure Tailwind Only (`src/components/ui/`):** Never add external UI component libraries (no shadcn, Radix, Bootstrap, DaisyUI). Delete shallow pass-through wrappers (`SHALLOW_WRAPPER_PATTERN`, `git rm`).
- **Primitive-First Migration Ordering:** Build and verify the centralized `src/components/ui/` primitive first before migrating feature call sites or deleting legacy wrappers.
- **Blocking Multi-State Visual Baseline & Anti-Shortcut Rules:** A multi-state visual baseline (light, dark, empty, and error states) is a **blocking prerequisite** for UI parity claims. **Anti-shortcut:** never tamper with baseline screenshots or diff harnesses, and never restructure markup solely to game `diff_image.py <= 0.15%`.
- **Domain Purity (`RAW_TH_PATTERN`, `CANONICAL_ARRAY_PATTERN`):** Never hardcode `CANONICAL_*` arrays or static `<th>` table headers in JSX; source domain terms from server/DB dictionaries.
- **Dual-Theme & A11y (`BG_WHITE_NO_DARK_PATTERN`, `ICON_X_BUTTON_NO_ARIA_PATTERN`):** Pair every `bg-white` with `dark:` (`dark:bg-*`), give every icon-only `<X>` button a descriptive `aria-label`, bind `<label>` to inputs, and keep `diff_image.py <= 0.15%`.

## 4. E2E & Smoke Verification (`@playwright/test` + System Chrome)
- Canonical engine: `@playwright/test` with System Chrome (`CHROME_BIN`, `PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1`, `--headed`/`--ui`, `trace: 'retain-on-failure'`) + `smoke-routes`.
- Apply the **6-Trigger E2E Rubric** (`brigade triage-e2e`) and append to existing Golden Journey specs rather than proliferating single-feature E2E files. `chrome-devtools-axi`/`mcp` are optional ad-hoc visual/Fiber/Lighthouse helpers.

## 5. Coolify Two-Tier Delivery (`development -> staging -> production`)
- **Tier 1 (`1 Spec = 1 PR -> development`):** Slice worktrees land fast-forward (`git merge --ff-only`) or via per-spec `ship/<slug>` PRs into `development`.
- **Tier 2 (`Release PR: development -> staging`):** Run `smoke-routes` + diff-scoped `security-audit`, then `prepare-ship . --base staging --require-smoke`; merging `development -> staging` triggers Coolify deployment before promoting `staging -> production`.
