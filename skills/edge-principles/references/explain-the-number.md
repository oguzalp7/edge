# Explain the Number

Never loop on a metric you have not explained. Before `CODER` or `SURGEON` changes a single line in a worktree, ground the measurement so wins are real and regressions are obvious.

## Protocol

1. **Ground the Workload:** Name the exact command, input shape, environment, and sample count that produce the number. An unexplained scalar from a mystery script is noise.
2. **Sensitivity Proof (1 Clean vs 1 Broken Sample):** Prove the harness actually moves when code gets worse. Run one clean baseline sample and one intentionally broken or degraded sample. If the number barely moves, fix the harness before touching production code.
3. **Measure the Noise Floor:** Run the baseline multiple times without edits. Record the spread (min/max or stddev). Any later candidate delta that does not clearly beat the noise floor is **not** a win — revert it.
4. **Identify the Limiter / Bottleneck:** Name what currently caps the number (CPU, I/O, query count, bundle bytes, re-renders, lock contention). Hypotheses that do not target the active bottleneck are guesswork.

## Benchmark Freeze Checklist

Before starting an optimization loop:

- [ ] Single smooth metric formula frozen (command + parsing rule committed or recorded).
- [ ] Sensitivity proof recorded (clean vs degraded sample delta).
- [ ] Noise floor measured and minimum keep-delta threshold set.
- [ ] Active bottleneck/limiter stated in one plain sentence.
- [ ] Counter-metrics listed (`gate.py`, typecheck `== 0`, tests green, zero new `as` / `@ts-ignore`).
