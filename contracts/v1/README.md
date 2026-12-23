# Task-Aware CLI · v1

The v1 profiles fix the observable inputs, outputs and evidence checks. The language samples are conformance clients, with no requirement to port the engine. Keep new adapter behavior opt-in and version incompatible contract changes separately.

Run from the repository root. Each step starts a fresh trusted process with one UTF-8 JSON request on stdin and one JSON object on stdout. All steps of one case share a fresh `TASK_CASE_DIR`. No shell commands come from case data. A temporary working area does not sandbox an executable.

```sh
python3 -m task_aware.evaluate --conformance read -- node examples/minimal/inspect_job.mjs
python3 -m task_aware.evaluate --conformance recovery -- node examples/ports/export_job.mjs
make ports
```

Replace everything after `--` with your own executable. Exit 0 means all cases passed, 1 means a case failed, 2 means invalid arguments or fixtures. Set `--timeout 10` before the profile flag to change the five-second per-step limit.

| Profile | Reference commands | Checks |
| --- | --- | --- |
| `read` | [Python](../../examples/minimal/inspect_job.py), [Node](../../examples/minimal/inspect_job.mjs), [Go](../../examples/ports/go/main.go), [Rust](../../examples/ports/rust/src/main.rs) | 6 cases. Only a complete artifact exactly matching a nonblank string target passes. Preserve whitespace and Unicode identity. |
| `recovery` | [Python](../../examples/minimal/export_job.py), [Node](../../examples/ports/export_job.mjs) | 5 cases. Bind one export to one directory. Verify the artifact separately. On `drop_ack` exit 7 after delivery. Resume with a pending intent, refuse a second send, keep the same intent ID and check the one-line ledger. A preview must leave both evidence files absent. |

Use [the schema](profiles.schema.json) at `#/$defs/readInput`, `readOutput`, `recoveryInput` or `recoveryOutput`. The evaluator checks typed views plus expected fields, exit codes and exact file bytes. See [base cases](../../examples/minimal/), [additional reads](extra-read.json) and [additional writes](extra-recovery.json). The export vocabulary belongs to this fixture. Adapt your CLI at the boundary or supply [domain-specific cases](../../docs/EVALUATION.md). Passing one profile makes no claim about other profiles, crash durability under power loss, or concurrent writers.

### Reading a verdict

Both profiles require `ok` to match `gv` when present. The single-export profile has only one write and no diagnostic actions. Its successful steps check both the exported bytes and the single acceptance record.

| Export view | What the caller can infer |
| --- | --- |
| `pending` or `accepted` | Keep the same `pin`. No more sends. Only an accepted export may be closed without verification. |
| `verify_required=true` | No pending or accepted intent in the view. Wait for independent verification. |
| `closed=true` | Tracking ended without success. No further actions, even if evidence arrives later. |
| `ed=false, gv=true` | The request has no delivery confirmation, but the goal was verified. This also covers a rejected retry after success. |

The general engine may still offer read-only diagnostics while writes are locked. Custom suites reject contradictory or mistyped compact verdicts. Keep one intent per case and preserve the action name and any reported `pin` while locked. Acceptance alone cannot establish success. For a single write with `drop_ack=true`, nonempty file assertions on that step pin the receiver record. Keep actions empty and include a later `verify` or `reconcile` step. Use `--conformance` for the full profile rules.

`make ports` requires Python, Node 22+, Go 1.18+ and recent Rust/Cargo with the locked serde_json dependencies cached or downloadable. Build products go to a temporary directory. The Python checks need only the standard library.
