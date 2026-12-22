# task-aware-cli

> **Don't just hand agents more and more tools — make the tools themselves understand more of the task.**

A minimal, zero-dependency (Python stdlib only) reference framework, runnable example, and iterative engineering methodology for building **Task-Aware CLIs** — stateful command-line interfaces designed for both frontier and small-context local AI agents.

> 中文文档（默认）: [README.md](README.md)

---

## Why Task-Aware CLIs?

Classic stateless atomic CLIs create four bottlenecks for AI agents:
1. **Tool-space explosion**: exposing 12–90 commands every turn inflates prompts and increases wrong choices.
2. **Verbose stdout bloat**: multi-line raw logs accumulate across turns, hurting prefill latency and token cost.
3. **False-positive success**: exit code `0` ≠ goal verified.
4. **Unstructured learning**: lessons stay trapped in chat history or growing Markdown docs instead of becoming tested state transitions.

---

## 3-Stage Benchmark (Runnable Example)

[`examples/deploy_guard/`](examples/deploy_guard/) simulates 5 deterministic offline deployment scenarios (clean deploy, port conflict, **exit-0 but HTTP 503 false start**, config drift, and bad-release rollback verification):

```bash
python3 examples/deploy_guard/benchmark.py
```

| Stage | Success | Verified | Agent Turns | Auto Steps | Output Bytes | Approx Tokens | Avg Candidates | Search Space |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| v0 Stateless CLI | 100% | 100% | 29 | 0 | 5,642 | 1,485 | 12.00 | 20,736 |
| v1 Task-Aware (initial) | 100% | 100% | 21 | 0 | **6,724** | **1,769** | 1.12 | 2 |
| v2 Task-Aware (learned) | 100% | 100% | **6** | **14** | **1,103** | **290** | 2.00 | 16 |

**v2 vs v0 baseline:**
- Output tokens: **−80.5%** (`1,485 → 290`)
- Agent turns: **−79.3%** (`29 → 6`)
- Deterministic single-branch steps auto-executed: **14**
- Theoretical search space: **1,296× smaller** (`20,736 → 16`)

> **The honest v1 trap**: wrapping commands in verbose JSON initially cut turns (`29 → 21`) while **increasing** total bytes (`5,642 → 6,724`). Running `task learn` over `trace.jsonl` surfaced the bloat, single-branch auto-advance candidates, and recovery rules — enabling v2 to achieve an 80.5% token reduction.

---

## Quick Start

```bash
# Run unit tests + token-budget regression gates
python3 -m unittest discover -s tests -v

# Try the CLI interactively
python3 -m examples.deploy_guard.task_cli --profile v2 create --scenario port_conflict
python3 -m examples.deploy_guard.task_cli --profile v2 act <TASK_ID> stop_stale
python3 -m examples.deploy_guard.task_cli --profile v2 learn
```

## The 8 Standard Primitives

`create` · `status` · `actions` · `act` · `verify` · `resume` · `discover` · `learn`

See [METHODOLOGY.md](METHODOLOGY.md) (Chinese) and [prompts/iterate-task-cli.md](prompts/iterate-task-cli.md) for the **Propose → Test → Promote** flywheel and a reusable AI coding-agent prompt template.

## License

[MIT](LICENSE)
