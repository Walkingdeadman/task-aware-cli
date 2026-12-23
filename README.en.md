# task-aware-cli

**Give an agent a safe next step after an interruption.** Code tracks progress and checks the outcome. The agent handles decisions. Keep low-level tools stateless and add task state when recovery matters.

[中文](README.md) · Python standard library · [MIT](LICENSE)

| Task | Smallest starting point |
|---|---|
| L0 · Already have a job ID | [Combine read-only checks](examples/minimal/inspect_job.py) and verify the artifact |
| L1 · A write can lose its reply | [Persist intent](examples/minimal/export_job.py) and reconcile on restart |
| L2 · Multiple branches or rollback | [Expose only legal actions](examples/deploy_guard/task_cli.py) at each decision |

Run one command from the repository root. No installation or model required.

```bash
python3 -m examples.minimal.compare
```

Expect six read decisions and three recovery cases to pass. In `[7, 0, 0, 0]` the process exits after writing the file. Fresh processes resume, refuse a duplicate and verify the output. The receiver records one delivery. [Try your own file](docs/REGRESSION.en.md)

## Can I send again after losing a reply?

| Field | How to act |
|---|---|
| `acts` | Choose only a listed action. An empty list can mean reconciliation is pending |
| `ed` | Confirmed delivery. A write may have occurred even when this is false |
| `pending` | Outcome unknown. Check downstream by `pin` before considering a retry |
| `accepted` | Delivery confirmed. Verify the goal without resubmitting |
| `gv` / `ok` | Verified goal / task success. A lost reply can yield `ed=false, gv=true` |
| `closed` | Explicitly stopped tracking an accepted, unverified write. No success or replay |

The adapter supplies authorization, fresh evidence and downstream deduplication. Only authoritative proof of nonacceptance can release an unknown write for a possible retry. The default file store assumes one executor. [Recovery contract in Chinese](docs/CONTRACTS.md)

## Give this to your coding agent

```text
Apply https://github.com/armyja/task-aware-cli to <task or CLI path>.
Define success evidence and safe stops. Compare against a single batched read first.
Add state only where recovery requires it. On matched cases check false success,
duplicate writes and recovery before comparing calls and bytes. Deliver the smallest
working change and regression tests. Prepare a sanitized issue draft for framework bugs.
```

`learn` proposes changes. Failure traces can select reviewed regression cases. Review and test any expansion of write permissions or automatic execution separately.

- [Agent workflow](skills/task-aware-cli/SKILL.md) · [CLI evaluation in Chinese](docs/EVALUATION.md) · [Report an issue](https://github.com/armyja/task-aware-cli/issues)
- [Methodology in Chinese](METHODOLOGY.md) · [Optional integrations](docs/INTEGRATIONS.en.md) · [Experiments and replay](docs/BENCHMARKS.en.md)
