# task-aware-cli

**Let code run deterministic steps and ask the agent only for decisions.** Turn a repeated task into a resumable command-line tool with explicit checks for completion. The tool keeps durable state and presents only relevant facts and legal actions. Standard-library core, MIT license.

[中文](README.md) · [Agent workflow](skills/task-aware-cli/SKILL.md) · [Reading map](llms.txt) · [Tests](tests/)

## Run a small experiment

From the repository root, use the Python standard library. No installation, network or model weights are required.

```bash
python3 -m examples.minimal.compare
```

- **Check an existing job.** All six read decisions match the fixtures. Simulated calls drop from 8 to 6. Responses with reasons grow from 248 to 276 UTF-8 bytes. Projecting only the verdict takes 71 bytes. Keep reasons when they affect the next decision.
- **Submit a job.** Three recovery cases pass. In the lost receipt case, `[7, 0, 0, 0]` means the process exited after acceptance, a new process resumed, a repeat was refused, then the artifact was verified. The receiver logged one submission.

[Compare the code](examples/minimal/compare.py) · [Replay recorded model and format choices](docs/ROUTING.en.md)

Use `make quick` for both experiments or `python3 -m examples.minimal.routing` for the replay alone. It selects a policy on 144 recorded cases and scores 72 fresh cases without new inference.

[Five local model strategies and sanitized records](docs/BENCHMARKS.en.md) · Run `python3 -m experiments.five_arms` to audit 500 paired trial records.

[Resuming tickets across models](experiments/handoff/README.en.md) · [Can two models agree and still be wrong?](experiments/agreement/README.en.md)

## Choose the smallest implementation

| Need | Start here |
|---|---|
| L0 · Check an existing result | [Aggregate reads](examples/minimal/inspect_job.py) and verify the artifact. Stop here if sufficient. |
| L1 · Recover a write after a lost receipt | [Submit once](examples/minimal/export_job.py), record intent first and reconcile before retrying. |
| L2 · Multiple checkpoints or decisions | [Deployment and rollback](examples/deploy_guard/task_cli.py) with current facts and legal actions. |
| One-off exploration | Keep the agent in charge and isolate only repeatable steps with testable outcomes. |

A hybrid layering keeps costs low without losing reliability—**keep low-level tools stateless and aggregate; make upper-layer tasks stateful only on demand**:

```text
AI Agent -> Task-Aware CLI (orchestration, recovery, decisions) -> Stateless aggregate CLI (inspect, execute, verify) -> OS / Apps
```

The default file store assumes one executor. [SQLite conditional writes](docs/INTEGRATIONS.en.md) coordinate local processes on one task. Adapters provide authorization, timeouts, identity, freshness, independent checks and coordination across tasks.

## Copy this into a coding agent

Replace the task placeholder or point the agent to [SKILL.md](skills/task-aware-cli/SKILL.md).
For contributions here, see [AGENTS.md](AGENTS.md). A [Chinese prompt](prompts/iterate-task-cli.md) is also available.

```text
Apply https://github.com/armyja/task-aware-cli to <task or CLI path>.
1. Define the expected outcome, safe stops, write risks and recovery needs. Compare the
   current workflow with a batched summary on offline fixtures before introducing state.
2. Start with examples/minimal/inspect_job.py or examples/minimal/export_job.py. Add
   branching only if needed. Preserve ed and gv. Record intent before writes. Isolate previews,
   set timeouts and check the target independently. Never replay a write with an unknown outcome.
3. Cover normal completion, false success, a legitimate stop and interrupted recovery.
   Compare matched fixtures, false positives, repeated writes, bytes and calls. Report
   measured model costs separately from estimates. Supply a minimal runnable implementation.
4. For framework issues, prepare a sanitized offline reproduction and issue draft.
```

[Report an issue](https://github.com/armyja/task-aware-cli/issues) after removing private paths, credentials and business data.

## Check an existing CLI

Start with a [single query](examples/minimal/inspect_job.py) if the job already exists. Add [recoverable submission](examples/minimal/export_job.py) when a lost receipt could cause duplicate writes. Run from the repository root. The Node.js example is optional.

```bash
python3 -m task_aware.evaluate examples/minimal/read.json -- python3 -m examples.minimal.inspect_job
python3 -m task_aware.evaluate examples/minimal/recovery.json -- python3 -m examples.minimal.export_job
python3 -m task_aware.evaluate examples/minimal/read.json -- node examples/minimal/inspect_job.mjs
```

Each case has a unique ID and a list of steps. Each step sends its input object on stdin to a new process and checks selected JSON output fields, exit code and optional files. Steps share a temporary directory through `TASK_CASE_DIR`. Use trusted offline commands with bounded output. Processes retain host permissions. The default timeout is five seconds per step. Exit codes are 0 for pass, 1 for a failed case and 2 for invalid usage or fixtures. See the [recovery fixtures](examples/minimal/recovery.json).

Use `verification_accuracy` for correct outcomes including safe stops. Report false positives and unintended writes alongside it. `verify_rate` counts verified positives over all cases. `success_rate` counts reported successes.

[Evaluation guide in Chinese](docs/EVALUATION.md) · [Contracts in Chinese](docs/CONTRACTS.md)

## Optional integrations

- [Decision callback](docs/ROUTING.en.md) · Attach your model to a set of permitted choices and withhold unqualified domains.
- [Cross-language profiles](contracts/v1/README.md) · Run `make ports` for Python, Node.js, Go and Rust. [Generate regression cases from failure traces](docs/REGRESSION.en.md).
- [Runner and MCP](docs/INTEGRATIONS.en.md) · Submit and verify from the CLI. Query stored flags and actions over stdio with an optional SDK.

## More offline experiments

From the repository root, no model, phone or service is required. With Make installed, run `make check` for the full Python suite and offline examples.

```bash
python3 examples/deploy_guard/benchmark.py
python3 examples/deploy_guard/benchmark.py --json
python3 -m examples.player
python3 -m examples.snapshot_budget
python3 -m unittest discover -s tests -v
```

The [deployment benchmark](examples/deploy_guard/benchmark.py) uses a scripted policy on five fixtures. Four expect the target release, one expects a confirmed rollback. A separate check reads the simulated environment after each run.

| Interface | Calls | Auto steps | UTF-8 bytes | Estimated output tokens | Expected outcomes |
|---|---:|---:|---:|---:|---:|
| Atomic commands and raw logs | 29 | 0 | 5,642 | 1,485 | 5/5 |
| Detailed, step by step | 20 | 0 | 5,479 | 1,440 | 5/5 |
| Compact, step by step | 20 | 0 | 3,002 | 790 | 5/5 |
| Detailed, automatic | 8 | 12 | 2,728 | 720 | 5/5 |
| Compact, automatic | **8** | **12** | **1,674** | **440** | **5/5** |

The last four rows share the same handlers, action IDs and policy. Automatic progression cuts calls from 20 to 8. Compact output then cuts bytes from 2,728 to 1,674. The atomic baseline also differs in business logic. For example, the task adapter migrates before starting by default. A separate test disables migration to exercise an exit-0 / HTTP 503 failure. The benchmark measures returned text only. Model inputs, images, latency and actual model performance require separate evaluation.

The [player](examples/player.py) maps three simulated layouts to `open_player` and `next_track`. Unknown, ambiguous and stale controls receive no taps. A lost acknowledgement triggers verification on a new controller without a second skip. An ineffective tap fails verification.

The [snapshot experiment](examples/snapshot_budget.py) compares 256 read steps with unlimited history and `TaskEngine(..., history_limit=8)`. This optional limit trims the in-snapshot history while preserving the attempt count and separate event trace. Use it only if handlers can operate without older history. Measurements exclude trace and filesystem overhead.

For an agent that needs action details and a separate final check, run `python3 -m examples.deploy_guard.interactions`. [Combining responses](task_aware/agent.py) preserves 16 engine calls and cuts external responses from 16 to 8 (3,536 to 2,607 bytes) on the same five scripted cases.

## Try the CLI

```bash
python3 -m examples.deploy_guard.task_cli create --scenario port_conflict --task-id demo
python3 -m examples.deploy_guard.task_cli actions demo --describe
python3 -m examples.deploy_guard.task_cli act demo stop_stale
python3 -m examples.deploy_guard.task_cli resume demo
python3 -m examples.deploy_guard.task_cli verify demo
python3 -m examples.deploy_guard.task_cli learn --min-errors 2 --bytes-threshold 260
```

Only simulated local state changes. Repeating the same ID and initial inputs retrieves the existing task. Changed inputs return `TASK_ID_CONFLICT`. Choose a new ID to start over.

- `ok` means the goal is complete. Track command execution separately. Use `ParamSpec` for explicit write scopes. Pass `evidence_ttl` in seconds when creating strict tasks. Independent verification then requires a fresh `stamp` with matching `generation` and capture time `at` in Unix seconds.
- While a receipt is pending, only declared read diagnostics are available. Use `resolve_pending(tid, pin, delivered=True, evidence=ref)` after authoritative confirmation. Only proof of nonacceptance permits `delivered=False`.
- Accepted writes stay locked. When verification is impossible and `can_close=true`, a trusted adapter can call `engine.close(tid, reason=why, evidence=ref)` to stop tracking permanently. The task is terminal with `closed=true`, `ok=false` and `gv=false`.
- `ed` indicates confirmed action delivery and `gv` indicates a verified goal. A pending write has an unknown outcome. Check downstream state before any retry. Fresh evidence can prove the goal even without an acknowledgement.
- `acts` lists legal choices. Use `actions --describe` for side effects, idempotency, cost and preview support. Destructive operations, non-idempotent writes and explicitly gated actions never run automatically.
- `--dry-run` uses a separate preview or read-only probe. Writes without a preview return `DRY_RUN_UNSUPPORTED`.

[Engine](task_aware/core.py) · [Metrics](task_aware/metrics.py) · [Methodology in Chinese](METHODOLOGY.md) · [Edge design in Chinese](docs/EDGE_AGENTS.md) · [MIT](LICENSE)

More offline reference adapters: [compact_report.py](examples/compact_report.py) · [batch_files.py](examples/batch_files.py) · [async_job.py](examples/async_job.py) · [approval.py](examples/approval.py) · [release_checks.py](examples/release_checks.py) · [transfer_suite.py](examples/transfer_suite.py)
