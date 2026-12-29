# Show Me Your Work

Trust comes from an auditable, tamper-resistant trail — not a polished final summary. Iterative loops and refactors record every attempt so a fresh reviewer can spot survivorship bias immediately.

## Append-Only `decision.tsv`

Store iteration trails at `.edge/hillclimb/<slug>/decision.tsv` with these tab-separated columns:

`ts	iter	hypothesis	files	before	after	delta	gate	verdict	evidence`

- **Append-only:** Never edit, rewrite, or delete prior rows.
- If a past decision is overturned or corrected, append a new row with `verdict` set to `supersede` referencing the earlier `iter`.
- Log **every** rejected candidate, not just the winners.

## Transcript & Evidence Cross-Check

When reporting results, cross-check summary claims against the actual command transcript and `decision.tsv` rows. Numbers cited in prose must match executed output verbatim.

## Cross-Model Goldfish `EXAMINER` Review

Route the completed trail to a fresh, **cross-model** Goldfish `EXAMINER` (zero prior coder/surgeon conversation history). The review must emit an **`Attention`** section listing:

- Unverified assumptions or premises that were not directly tested.
- Rows with borderline deltas near the noise floor.
- Missing counter-metric checks or skipped blast-radius domains.
- Any `supersede` entries or reverted spikes worth human eyes.
