# Task-Aware CLI

For another project, follow [the short workflow](skills/task-aware-cli/SKILL.md).
Start with one repetitive read and leave a reusable command. Stop when that suffices.
For this repository, run `python3 -m examples.minimal.compare` from the root.
It checks six read decisions and three recovery cases offline.

## Choose the smallest sufficient example

- **L0, one check** · [inspect_job.py](examples/minimal/inspect_job.py). Combine reads and verify the actual target. Stop here if this meets the goal.
- **L1, recover a write** · [export_job.py](examples/minimal/export_job.py). Record intent before submission. Check downstream on restart. Never replay an unknown or accepted write.
- **L1, review a prediction** · [reviewed_choice.py](examples/minimal/reviewed_choice.py). Keep suggestions separate from trusted approvals and recheck scope at the receiver.
- **L2, multiple decisions** · [task_cli.py](examples/deploy_guard/task_cli.py). Expose current facts and legal actions. Keep approval and fresh evidence checks at the action boundary.

For [local integrations](docs/INTEGRATIONS.en.md), run `make ports` for the
language profiles or `make mcp-check` inside the optional SDK environment.

## When editing this repository

Preserve `ed` (confirmed delivery) separately from `gv` (verified goal).
Keep previews isolated from writes. Compare the same case IDs and check
artifacts, false positives and duplicate writes before measuring costs.
Add an offline regression for a changed behavior. Run `make check` for core contracts,
`make test` for all unit tests or `make check-all` to include offline studies.
Keep examples free of credentials
and live side effects. Distinguish simulated response bytes from measured
model tokens and recorded replay from new inference.
