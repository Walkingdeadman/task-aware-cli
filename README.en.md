# task-aware-cli

> **Don't just hand agents more and more tools — make the tools themselves understand more of the task.**

A minimal, zero-dependency (Python stdlib only) reference framework, runnable example, and iterative engineering methodology for building **Task-Aware CLIs** — stateful command-line interfaces designed for both frontier and small-context local AI agents.

> 中文文档（默认）: [README.md](README.md)

---

## Design Principles (Compact Contract Directly)

A common mistake is building a verbose JSON intermediate version first — in practice it cuts turns while **inflating** bytes by +19% to +54%. This framework defaults directly to the **compact contract** with three hard invariants:

1. **Always preserve `ed` & `gv`**: even in `compact_output=True`, `ed` (`effect_delivered`) and `gv` (`goal_verified`) are returned, and error keys are unified (`err` in compact mode, `error_code` otherwise).
2. **`dry-run` never fake-verifies**: `TransitionResult(dry_run=True)` forces `goal_verified=False` and leaves `done=False`.
3. **Side-effect-guarded `auto_advance`**: actions declare `read` / `write` / `destructive`. Destructive actions (including `rollback` without a safe generic primitive) are **hard-blocked from auto-execution**.

---

## Before / After Benchmark

[`examples/deploy_guard/`](examples/deploy_guard/) runs 5 deterministic offline scenarios (clean deploy, port conflict, **exit-0 / HTTP 503 false start**, config drift, and bad-release rollback verification):

```bash
python3 examples/deploy_guard/benchmark.py
```

| Stage | Success | Verified | Turns (Avg) | Auto Steps | UTF-8 Bytes | Approx Tokens | Avg Candidates | Actual Path Space |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Stateless CLI | 100% | 100% | 29 (5.8) | 0 | 5,642 | 1,485 | 12.00 | 14,983,834 |
| Task-Aware CLI (compact + `ed`/`gv`) | 100% | 100% | **7 (1.4)** | **13** | **1,488** | **391** | **1.50** | **1.20** |

- Output tokens: **−73.7%** (`1,485 → 391`); UTF-8 bytes: **−73.6%** (`5,642 → 1,488`)
- Agent turns: **−75.9%** (`29 → 7`), with 13 safe read-only/idempotent auto-advanced steps
- Destructive ops (`stop_stale`, `rollback`) stay **manual**
- `verify_rate_regression: False` (`delta = 0.0`)

> Note: byte/token metrics cover the **JSON/text control plane only** (UTF-8), not multimodal screenshot tokens. `Actual Path Space` is the mean per-task product of executed branching factors (`Π branch_count_i`) instead of a hardcoded fixed depth.

---

## Quick Start

```bash
# Run all 8 unit tests & regression gates
python3 -m unittest discover -s tests -v

# Try the CLI interactively
python3 -m examples.deploy_guard.task_cli create --scenario port_conflict
python3 -m examples.deploy_guard.task_cli act <TASK_ID> stop_stale
python3 -m examples.deploy_guard.task_cli learn --min-errors 2 --bytes-threshold 260
```

See [METHODOLOGY.md](METHODOLOGY.md) (Chinese) and [prompts/iterate-task-cli.md](prompts/iterate-task-cli.md) for the **Propose → Test → Promote** loop, GUI/side-effect constraints, and reusable AI coding-agent SOP.

## License

[MIT](LICENSE)
