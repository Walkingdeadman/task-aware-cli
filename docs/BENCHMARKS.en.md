# Audit five execution strategies offline

[中文](BENCHMARKS.md)

```bash
python3 -m experiments.five_arms
python3 -m examples.minimal.routing --target 95 --details
```

The first command pairs [recorded trials](../experiments/five_arms.csv) by ID and checks the answer, target, write count and stale flag. The second replays a separate [routing experiment](ROUTING.en.md). Both use the Python standard library and make no new model calls.

| 100 inputs per arm | Model calls | Input tokens | Sampled tokens | End-to-end seconds | Correct |
|---|---:|---:|---:|---:|---:|
| A Stepwise | 220 | 15,068 | 220 | 93.02 | 86 |
| B Generate per task | 180 | 13,558 | 720 | 97.68 | 86 |
| C Reuse program and decision | 76 | 4,702 | 106 | 38.14 | 86 |
| D Stateless aggregate | 80 | 4,778 | 80 | 36.62 | 86 |
| E Aggregate with TaskEngine | 70 | 4,184 | 70 | 33.19 | 86 |

A asks the model only when there is a choice. B generates a restricted nested expression locally. It saves input but spends more time generating. No commercial API was tested. C caches expressions by template and interface version, and decisions by task and source revision. A renamed submit method at input 51 invalidated all three templates. Two optimizations contribute to the B to C difference.

D and E share deterministic functions. With durable intent, E saved ten calls and averaged 347.213 ms less on ten exits before acceptance. On the other 90, including lost receipts and revised sources, E averaged 0.471 ms more. All arms could check the receiver and used exclusive file creation. Zero duplicate writes across all arms does not isolate a benefit of persistence. All arms completed technically and misclassified the same 14 tickets. Inspect `changed_vs_A` for paired changes.

## Scope

Apple M1, four CPU threads, Qwen3.5-2B Q4_K_M, 2,048 context, clear cache per request, greedy sampling. The 100 paired inputs cover 20 lookups, 20 sums over 16 rows and 60 classified submissions. Submissions include 30 normal cases and ten each with a pre-acceptance exit, a lost receipt or a revision. Arm order rotated. One run per pair includes worker startup, model calls, tools, snapshots, restarts and independent readback. Shared model startup and warmup, input preparation, development and maintenance are excluded.

The 500 runs reuse 24 synthetic ticket texts. The public rows retain anonymous IDs, task and fault types, predictions and targets, technical outcomes, counts, evidence flags and elapsed times. Input comes from the tokenizer. Sampled counts include terminal tokens. Replay can recompute metrics, but cannot remeasure clocks, reconstruct prompts or inspect original files. It does not establish generalization to unknown tools, third-party UI or phone energy use.
