---
name: edge-pro
description: Switch Edge Brigade execution tier to Pro mode (branchless runtime switching by default, unified Swarm multi-agent board, Neon thinking + Hydrogen execution models).
---

# ⚡ /edge-pro — Activate Edge Brigade Pro Execution Tier

Switches the active Edge Brigade execution environment to **Pro Tier** (branchless runtime toggle by default):
- **Unified Codebase / Branch Behavior:** Preserves your active Git branch by default (`checkout=False`); pass `--checkout` only if you explicitly want to check out `main`.
- **Agent Transport:** `swarm` (Collaborative multi-agent message board with `post_message` / `read_board`)
- **Model Matrix SSOT (`tools/brigade/station_models.json`):** Cost-efficient Neon & Hydrogen models (`gemini-4-neon-medium` for `spec_writer` & `examiner` with `fork="spec_writer"`, `gemini-4-neon-high` for `seam_architect` & `spec_critic`, and `gemini-4-hydrogen-medium` for `coder`, `surgeon`, `researcher`, & `qa_engineer`)
- **Runtime Guardrails:** PreTool hooks automatically preload active-tier SSOT `model`/`effort`/`fork` into `swarm(action="add")` calls, enforce the **Swarm Anti-Graveyard Guard** (`post_message` reuse of active GREEN elephants + stale-TTL recovery), and block `narrator`/`monitor` daemons.

---

## 🛠️ Execution Protocol

When this skill is invoked, run the tier switcher CLI in the active environment (Windows, WSL2, macOS, or Linux):

```bash
brigade tier switch pro
# or directly from the plugin root:
python3 tools/brigade/tier.py switch pro
```

Optional commands:
- **Legacy branch checkout (opt-in):** `python3 tools/brigade/tier.py switch pro . --checkout`
- **Local per-tier override in `edge_tier.json`:** `python3 tools/brigade/tier.py set-model <role> <model> [--effort <low|medium|high|xhigh>] --tier pro`
- **Update shared SSOT (`station_models.json`):** `python3 tools/brigade/tier.py set-model <role> <model> [--effort <low|medium|high|xhigh>] --tier pro --ssot`

Output the returned Markdown status card directly to the user.
