# Connect an existing project

[中文](INTEGRATIONS.md)

Pick the smallest tool that meets the task. For one read, start with [a single check](../examples/minimal/inspect_job.py). Run the commands below from the repository root.

Use Python 3.10+. Run `make check` directly without installing anything. To import `task_aware` from another project, run `python3 -m pip install -e .` inside a virtual environment. Build tools are separate. The core has no third-party runtime dependencies. Wheels include the v1 fixtures. Examples and experiments stay in the checkout.

| Need | Entry point |
| --- | --- |
| Port a JSON CLI | [Run the v1 profiles](../contracts/v1/README.md) with `make ports`. Check reads in four languages and recovery in two. |
| Supply a model | [Select a qualified model and answer format](ROUTING.en.md). Run `python3 -m examples.minimal.judge` for the stub. |
| Capture a regression | [Match failure signatures to reviewed fixtures](REGRESSION.en.md). Keep unknowns for review. |
| Coordinate local processes | Use [SQLiteStore](../task_aware/sqlite_store.py) for conditional snapshot updates to a shared local database. |
| Serve different clients | Bind a [Runner](../task_aware/runner.py) and optionally expose two [MCP queries](../task_aware/mcp.py). |

<a id="adapter"></a>
## Try a single write in five minutes

Run the [booking adapter](../examples/adapter_template.py) against its [three offline cases](../examples/adapter_template.json). Each case owns a fresh directory.

```sh
python3 -m task_aware.evaluate examples/adapter_template.json -- python3 -m examples.adapter_template
```

Expect 3/3 for normal submission, wrong scope and a lost reply. The last case exits with `[7, 0, 0, 0]`. A retry is refused and independent readback verifies the booking.

Replace `book` and `read_state` with bounded calls to your sandbox CLI. Use fixed argument lists, check exit status and pass the operation ID. Keep `record_intent` on the engine's write path. Bind an authorized target. Use `reconcile` to match the receipt and `verify_goal` to inspect the actual slot. Adapt the file assertions to your receiver. Never replay an unknown write. Remove the simulated exit and check permissions, concurrency and receiver deduplication before live use.

## One export across fresh processes

```sh
root="$(mktemp -d)"
printf '%s\n' '{"op":"create"}' | python3 -m examples.minimal.runner --root "$root"
printf '%s\n' '{"op":"actions","describe":true}' | python3 -m examples.minimal.runner --root "$root"
printf '%s\n' '{"op":"act","action":"send","params":{"target":"report"},"expected_state":"ready","expected_attempts":0}' | python3 -m examples.minimal.runner --root "$root"
printf '%s\n' '{"op":"resume"}' | python3 -m examples.minimal.runner --root "$root"
printf '%s\n' '{"op":"verify"}' | python3 -m examples.minimal.runner --root "$root"
```

The submit returns `ed=true, gv=false`. A separate read of `export.txt` establishes `gv=true`. A repeat is rejected and `accepted.log` contains one line. Use one fresh trusted directory per job. Never switch an unresolved JSON job to an empty database.

Follow [the binding example](../examples/minimal/runner.py). The host selects a task ID, goal and public actions. Use compact ID views and `auto_advance=False`. Require explicit scopes, permissions, deadlines and independent evidence in your adapter. A `create` preview with `dry_run` lists initial choices. Preview an action with `params.dry_run`. The runner also accepts `status`, `actions`, `resume`, `verify` and `discover`. Only the host can resolve or close pending work.

Send one UTF-8 JSON object up to 64 KiB and close stdin. Exit 0 means a business response was returned. Check `err`, `ed` and `gv`. Exit 2 rejects malformed or disallowed requests. On exit 1, timeout or missing receipt, reload and reconcile before any retry.

[SQLite tests](../tests/test_sqlite_store.py) race two real processes on one revision. Only one can save the intent before invoking its handler. Transactions do not span handlers. Even a `SnapshotConflict` can occur after delivery. Discard stale objects, check the receiver and never clear an intent while its handler may still run. This covers one task in a local database. Shared resources across IDs and machines still need ownership checks and downstream deduplication.

## Optional local MCP observer

The runner uses only the standard library. Install the [MCP Python SDK v1](https://github.com/modelcontextprotocol/python-sdk/blob/v1.x/README.md) separately and run the bounded client/server check.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[mcp]'
.venv/bin/python -m examples.minimal.mcp_check
```

Set the host working directory to the checkout and use that environment's Python with arguments `-m examples.minimal.mcp_server --root <absolute directory from above>`. Stdio only. Two tools take no arguments. `task_status` returns stored flags without re-verification. `task_actions` returns approved IDs. Queries append diagnostic events and leave task snapshots and delivery evidence unchanged. Supply public IDs and side-effect-free query callbacks.
