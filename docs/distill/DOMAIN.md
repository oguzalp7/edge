# Domain: distill

- **Owner / DRI:** @edge-distill
- **Concepts:** `watermark-harvest`, `lexical-stack-gate`, `line-budget-ceiling`, `cache-cold-drop-telemetry`, `determinize-first-classifier`, `prose-demotion`

## Living Invariants
- **[INV-DISTILL-MODE-ISOLATION]** `PROJECT_MODE` never mutates plugin rubrics or skills; plugin-level friction is queued separately for factory review.
- **[INV-DISTILL-LINE-BUDGET]** Distilled rules obey strict physical line caps (`<= 60` lines for agent rubrics, `<= 40` lines for station overlays, `<= 80` lines for reference lenses).
- **[INV-DISTILL-ZERO-TOKEN-EXIT]** When harvesting finds zero unprocessed sessions and zero pending candidates, distillation exits immediately with zero model tokens spent.
- **[INV-DISTILL-DETERMINIZE-FIRST]** Mechanically enforceable rule candidates are classified zero-token into executable channels before any prose rubric addition is proposed, while prose rubrics remain strictly for judgmental guidance.

## Adopted Patterns
- **[PAT-DISTILL-WATERMARK-HARVEST]** Incremental session harvesting tracks processed watermarks, computes zero-token deterministic cache-hit and same-model cold-drop telemetry with intra-session step index and cross-session fork-prefix deduplication while preserving `[INV-DISTILL-ZERO-TOKEN-EXIT]`, and wraps extracted telemetry as untrusted observational data.
- **[PAT-DISTILL-STACK-GATE]** Stack gating routes `REPO_LOCAL` findings to project overlays and `PLUGIN_CANDIDATE` rules through multi-project validation and the 4-Line Commander Decision Card.
- **[PAT-DISTILL-PROSE-DEMOTION]** When a candidate rule or existing rubric line is deterministically checkable, the decision card proposes promoting the rule to an executable check and removing the redundant prose line.
