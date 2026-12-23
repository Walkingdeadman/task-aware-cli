# task-aware-cli

**Reduce repeated reads and resume safely after interruptions.** Code checks outcomes. Agents handle decisions. Keep low-level tools stateless.

[中文](README.md) · Python standard library · [MIT](LICENSE)

## Give this to your agent · no installation required

```text
Apply https://github.com/armyja/task-aware-cli to <task>.
Preserve commands and permissions. Batch repeated reads. Return decision inputs only.
Test success, false positives and safe stops. Count calls and bytes including follow-ups.
If worthwhile, leave tests and one line with trigger, command and stop rule.
Save state for recovery only. Reconcile uncertain writes.
```

## Choose the smallest change

| Task | Smallest starting point |
|---|---|
| L0 · Already have a job ID | [Combine read-only checks](examples/minimal/inspect_job.py) and verify the artifact |
| L1 · A write can lose its reply | Copy the [single-file adapter](examples/adapter_template.py) and [run its checks](docs/INTEGRATIONS.en.md#adapter) |
| L2 · Multiple branches or rollback | [Expose only legal actions](examples/deploy_guard/task_cli.py) at each decision |

```bash
python3 -m examples.minimal.compare
```

Six offline checks take 8 → 6 calls and 248 → 276 response bytes. For pass/stop decisions alone, [`--verdict-only`](examples/minimal/inspect_job.py) takes 71 bytes total.

Three recovery cases include `[7, 0, 0, 0]`. Exit after delivery, resume, refuse a duplicate, verify the file. One delivery. [Try your own file](docs/REGRESSION.en.md)

Run `make check` for the core, [`make bench`](docs/BENCHMARKS.en.md) for offline studies or `make check-all` for the full Python suite.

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

`learn` only proposes changes. Review and test any expansion of write permissions or automation separately.

- [Agent workflow](skills/task-aware-cli/SKILL.md) · [CLI evaluation in Chinese](docs/EVALUATION.md) · [Report an issue](https://github.com/armyja/task-aware-cli/issues)
- [Methodology in Chinese](METHODOLOGY.md) · [Optional integrations](docs/INTEGRATIONS.en.md) · [Experiments and replay](docs/BENCHMARKS.en.md)
