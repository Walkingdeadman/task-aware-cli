---
name: task-aware-cli
description: Optimize an existing repeated CLI or agent workflow with offline before-and-after checks. Use for costly repeated tool calls, resumable tasks, lost receipts or false success. Choose the smallest safe implementation.
---

# Optimize one repeated task

Work in the user's target project and preserve its language and authorization boundaries.
Use the reference commands below from the Task-Aware CLI checkout. If only this skill is
available, apply the workflow in the target project using its own test runner.

## Define acceptance before editing

Name the observable result, the source that proves it, and when to stop.
Capture the current path on offline inputs with stable IDs. Include a success,
a misleading success signal and a valid stop. Add interruption cases for work
that crosses a process boundary. Replace external writes with a local receiver
whose records the test can inspect independently.

## Choose a starting point

Run `python3 -m examples.minimal.compare` for the reference comparison.
Read only the example matching the missing capability.

- **L0** · Already have a job ID? Aggregate reads, verify artifact identity and
  return the fields needed for the next decision. Start at `examples/minimal/inspect_job.py`.
  Finish here if this meets the acceptance criteria.
- **L1** · Could a retry duplicate a write? See `examples/minimal/export_job.py`.
  Persist intent before sending. On restart, reconcile with the receiver first.
  Block repeats while the outcome is unknown or accepted. Only authoritative
  nonacceptance can reopen a write. Test a lost acknowledgement across processes.
- **L2** · For multiple checkpoints or branches, see `examples/deploy_guard/task_cli.py`.
  Return current facts and legal actions. Automate safe deterministic steps
  and leave ambiguity, authorization and destructive choices explicit.

Keep previews separate from execution. Bound I/O time, recheck scope and freshness
before writing, and distinguish confirmed delivery (`ed`) from verified completion
(`gv`). A successful process exit alone proves neither.

For other languages, run the matching profile in `contracts/v1/README.md`.
For recurring failures, map signals to reviewed cases in `docs/REGRESSION.en.md`.
Do not infer the expected answer from the failed response.

## Report the trade-off

Compare the original, a one-shot aggregate and any justified stateful version by ID.
Check missing cases, regressions, unsafe approvals and duplicate writes before costs.
Separate external calls, response bytes and actual model usage. If changing models
or answer formats, select on one set and evaluate on fresh cases. See
`python3 -m examples.minimal.routing --details` for a recorded replay.

Deliver the smallest working change, reproduction command, paired results, remaining
limits and a regression case. If no change earns its cost, explain the evidence.
