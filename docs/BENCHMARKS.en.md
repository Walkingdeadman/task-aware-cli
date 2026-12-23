# Offline studies and examples

[中文](BENCHMARKS.md)

Run `make check` for [engine](../task_aware/) transitions, crash recovery, [contracts](../contracts/v1/) and `learn` review rules. It uses local examples and the adapter template as fixtures without running benchmarks or loading recorded studies.

| Target | Coverage |
|---|---|
| `make bench` | [Simulations and examples](../examples/) and [recorded studies](../experiments/) without new model calls |
| `make test` | [All Python tests](../tests/), including examples and study regressions |
| `make check-all` | All tests, minimal CLI checks and `make bench`. Run language ports, MCP and Lean separately |

## Audit five execution strategies offline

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

## Optional recovery study

[Lean proofs and Python comparison](../experiments/recovery/README.en.md) cover failed saves, lost replies, reconciliation and re-verification. See the [file export regression](REGRESSION.en.md) for actual process interruption and readback.

## Other recorded studies

[Model and format selection](ROUTING.en.md) · [Recovery across models](../experiments/handoff/README.en.md) · [Shared routing errors](../experiments/agreement/README.en.md)

## Scripted simulations

From the repository root, no model, phone or service is required.

```bash
python3 examples/deploy_guard/benchmark.py
python3 examples/deploy_guard/benchmark.py --json
python3 -m examples.player
python3 -m examples.snapshot_budget
python3 -m unittest discover -s tests -v
```

The [deployment benchmark](../examples/deploy_guard/benchmark.py) uses a scripted policy on five fixtures. Four expect the target release, one expects a confirmed rollback. A separate check reads the simulated environment after each run.

| Interface | Calls | Auto steps | UTF-8 bytes | Estimated output tokens | Expected outcomes |
|---|---:|---:|---:|---:|---:|
| Atomic commands and raw logs | 29 | 0 | 5,642 | 1,485 | 5/5 |
| Detailed, step by step | 20 | 0 | 5,479 | 1,440 | 5/5 |
| Compact, step by step | 20 | 0 | 3,002 | 790 | 5/5 |
| Detailed, automatic | 8 | 12 | 2,728 | 720 | 5/5 |
| Compact, automatic | **8** | **12** | **1,674** | **440** | **5/5** |

The last four rows share the same handlers, action IDs and policy. Automatic progression cuts calls from 20 to 8. Compact output then cuts bytes from 2,728 to 1,674. The atomic baseline also differs in business logic. For example, the task adapter migrates before starting by default. A separate test disables migration to exercise an exit-0 / HTTP 503 failure. The benchmark measures returned text only. Model inputs, images, latency and actual model performance require separate evaluation.

The [player](../examples/player.py) maps three simulated layouts to `open_player` and `next_track`. Unknown, ambiguous and stale controls receive no taps. A lost acknowledgement triggers verification on a new controller without a second skip. An ineffective tap fails verification.

The [snapshot experiment](../examples/snapshot_budget.py) compares 256 read steps with unlimited history and `TaskEngine(..., history_limit=8)`. This optional limit trims the in-snapshot history while preserving the attempt count and separate event trace. Use it only if handlers can operate without older history. Measurements exclude trace and filesystem overhead.

For an agent that needs action details and a separate final check, run `python3 -m examples.deploy_guard.interactions`. [Combining responses](../task_aware/agent.py) preserves 16 engine calls and cuts external responses from 16 to 8 (3,536 to 2,607 bytes) on the same five scripted cases.

### Offline examples

[compact_report.py](../examples/compact_report.py) · [batch_files.py](../examples/batch_files.py) · [async_job.py](../examples/async_job.py) · [approval.py](../examples/approval.py) · [release_checks.py](../examples/release_checks.py) · [transfer_suite.py](../examples/transfer_suite.py)
