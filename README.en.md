# task-aware-cli

> **Don't just hand agents more and more tools — make the tools themselves understand more of the task.**

A minimal, zero-dependency (Python stdlib only) reference framework, runnable example, and iterative engineering methodology for building **Task-Aware CLIs** — stateful command-line interfaces designed for both frontier and small-context local AI agents.

> 中文文档（默认）: [README.md](README.md)

---

## Design Principles

The framework uses a **compact state contract** (short keys and short action IDs) so agents only receive the state needed for the next decision, while enforcing three core invariants:

1. **Always preserve `ed` & `gv`**: even in `compact_output=True`, `ed` (`effect_delivered`) and `gv` (`goal_verified`) are returned, and error keys are unified (`err` in compact mode, `error_code` otherwise).
2. **`dry-run` never fake-verifies or mutates state**: both `TransitionResult(dry_run=True)` and `TaskEngine.act(..., params={"dry_run": True})` force `ed=False, gv=False, failed=False` without advancing `task.state`, `facts`, or `attempts`.
3. **Side-effect & idempotency-guarded `auto_advance`**: actions declare `side_effect` (`read` / `write` / `destructive`) and `idempotent`. Destructive ops and non-idempotent writes (e.g., GUI submit/send) are **hard-blocked from auto-execution**, and `_run_auto_chain()` stops on `dry_run`, `error_code`, `failed`, or fixed-point self-loops.

---

## Before / After Benchmark

[`examples/deploy_guard/`](examples/deploy_guard/) runs 5 deterministic offline scenarios (clean deploy, port conflict, **exit-0 / HTTP 503 false start**, config drift, and bad-release rollback verification):

```bash
python3 examples/deploy_guard/benchmark.py
```

| Stage | Success | Verified | Turns (Avg) | Auto Steps | UTF-8 Bytes | Approx Tokens | Avg Candidates | Path Space (Med / Mean) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Stateless CLI | 100% | 100% | 29 (5.8) | 0 | 5,642 | 1,485 | 12.00 | 2,985,984 / 14,983,834 |
| Task-Aware CLI (compact + `ed`/`gv`) | 100% | 100% | **8 (1.6)** | **12** | **1,674** | **440** | **1.33** | **1.00 / 1.20** |

- Output tokens: **−70.4%** (`1,485 → 440`); UTF-8 bytes: **−70.3%** (`5,642 → 1,674`)
- Agent turns: **−72.4%** (`29 → 8`), with 12 safe read-only/idempotent auto-advanced steps (stops cleanly on `error_code`, `dry_run`, `failed`, or self-loops)
- Destructive ops (`stop_stale`, `rollback`) stay **manual**
- `verify_rate_regression: False` (`delta = 0.0`), `false_positive_regression: False` (`delta = 0`)

> Note: byte/token metrics cover the **JSON/text control plane only** (UTF-8), not multimodal screenshot tokens. `Actual Path Space` is the mean per-task product of executed branching factors (`Π branch_count_i`) instead of a hardcoded fixed depth.

---

## For AI Agents (Copy-Paste Prompt)

Copy the block below and send it to your coding agent to apply this methodology to your own CLI or automation workflow:

```text
Read README.en.md, METHODOLOGY.md, and prompts/iterate-task-cli.md from https://github.com/armyja/task-aware-cli (and docs/EDGE_AGENTS.md for edge, GUI, or multimodal tasks), then evaluate and optimize <target task or CLI path> in this repo:

1. Start with offline, side-effect-free fixtures and measure the baseline (UTF-8 bytes, approx tokens, turns, verify_rate / verification_accuracy, including legitimate negative cases).
2. If stateful control genuinely helps, build a compact state contract (short keys + short action IDs) preserving `ed` and `gv`, with `dry_run` isolation, write-ahead `pending_action`, `side_effect`/idempotency/vision gates, independent `verify`, and regression tests. If a single-shot summary script is better, say so directly.
3. Report an honest before/after comparison table.
4. If you discover a bug in task-aware-cli or a gap in the methodology, build a minimal offline reproduction stripped of all private paths, accounts, credentials, and internal details, and open an issue at https://github.com/armyja/task-aware-cli/issues.
```

---

## Quick Start

```bash
# Run all 25 unit tests & regression gates
python3 -m unittest discover -s tests -v

# Try the CLI interactively
python3 -m examples.deploy_guard.task_cli create --scenario port_conflict
python3 -m examples.deploy_guard.task_cli act <TASK_ID> stop_stale
python3 -m examples.deploy_guard.task_cli learn --min-errors 2 --bytes-threshold 260
```

See [METHODOLOGY.md](METHODOLOGY.md) (Chinese), [docs/EDGE_AGENTS.md](docs/EDGE_AGENTS.md) (edge-model tiers, 3-layer perception, two-layer version-adapter state machines, and real-model eval protocol), and [prompts/iterate-task-cli.md](prompts/iterate-task-cli.md) for the **Propose → Test → Promote** loop, GUI/side-effect constraints, and reusable AI coding-agent SOP.

## License

[MIT](LICENSE)
