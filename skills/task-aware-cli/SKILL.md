---
name: task-aware-cli
description: Reduce repeated CLI reads and tool output. Add recovery only for tasks that need it. Compare the change with the current workflow on matched offline cases.
---

# Optimize one repeated step

Use the target project's tools, language and permissions. No checkout or installation required.
Reuse an existing short command when it already meets the goal.

1. Find one frequent sequence of reads or calculations with no intervening decision.
   Record the original calls, evidence of success and stop conditions.
2. Preserve the existing interface. Add a read-only helper or optional short view.
   Verify the actual target before trimming. Keep the reason and an evidence reference
   when they affect the next action. Return only a verdict if all failures mean stop.
3. Replay matched success, false success and safe stop cases by ID. Reject missing
   evidence, unsafe changes or regressions. Count round trips and response bytes,
   including detail lookups. Report measured model usage separately from setup cost.
4. Stop when sufficient. If the change does not pay, keep the original. Otherwise leave
   a test and one line in the project's existing instructions giving the trigger,
   command, stop rule and detail lookup. Next time start with that command.

## Open one example only if needed

- L0 · One check. See `examples/minimal/inspect_job.py` and its optional `--verdict-only`.
- L1 · Recovery. Reuse the L0 verifier in `examples/minimal/export_job.py`.
  Save intent before writing. On restart recheck scope and fresh downstream evidence.
  Never replay an unknown or accepted write. Test lost replies and duplicate requests
  with a local receiver. Keep previews separate and bound I/O time.
- L2 · Branches. See `examples/deploy_guard/task_cli.py`. Derive legal actions from
  fresh observations. Automate authorized deterministic reads. Stop for ambiguity
  or approval. Keep delivery (`ed`) separate from verified completion (`gv`).

In this checkout, `python3 -m examples.minimal.compare` runs the offline demo.
Record new failures as regression cases before revising behavior.
