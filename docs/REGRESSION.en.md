# Generate regression cases from a failure trace

Select reviewed offline cases by operation and error code. A trace supplies signals only. Recipes supply inputs, expected outputs and file checks. Repeated signals count as multiple matches but produce one case. From the checkout, simulate a lost receipt and check that the offline receiver records one delivery.

```sh
export TASK_CASE_DIR="$(mktemp -d)"
printf '%s\n' '{"op":"submit","params":{"target":"report"},"drop_ack":true}' | python3 -m examples.minimal.export_job --source README.md || test "$?" = 7
printf '%s\n' '{"op":"submit","params":{"target":"report"}}' | python3 -m examples.minimal.export_job --source README.md
printf '%s\n' '{"op":"verify"}' | python3 -m examples.minimal.export_job
cmp README.md "$TASK_CASE_DIR/export.txt"
python3 -m task_aware.regression "$TASK_CASE_DIR/trace.jsonl" --export-example --output "$TASK_CASE_DIR/regression.json"
python3 -m task_aware.evaluate "$TASK_CASE_DIR/regression.json" -- python3 -m examples.minimal.export_job
```

The Python receiver copies a small file selected by the host. It binds the source digest at submission and creates files exclusively in a fresh trusted directory. The injected exit happens after the write. Recovery checks the intent ID, one acceptance line and output bytes against the stored digest. The generated case reuses a fixed sample without copying your input. A partial write requires reconciliation. This test covers process exit, with no guarantee against power loss or concurrent modification.

Replace `--export-example` with `--recipes approved.json` for your project. Keep each signal and case ID unique. A negative verification with no error code maps to `VERIFY_FAILED`. For instance, a reviewed recipe for a read command could be

```json
[{"op":"verify","error_code":"VERIFY_FAILED","case":{"id":"wrong-copy","steps":[
  {"input":{"phase":"complete","requested":"a","artifact":"b"},"expect":{"gv":false}}
]}}]
```

Omit `--output` for counts only. Files are created exclusively. Exit 0 means matching cases with no issues. Exit 1 indicates no matches, damaged records or unknown errors. Partial matches can still be exported for review. Exit 2 reports invalid arguments, recipes or paths.

The example CLI `python3 -m examples.deploy_guard.task_cli learn --recipes approved.json` separates `diagnostics`, `regression_candidates` and `policy_drafts`. The Python API `engine.learn(recipes=recipes)` retains the flat `proposals` list. Only reviewed recipes supply test cases. Automation and recovery drafts carry `requires_review=true`. Nothing is applied automatically. Keep the full diagnostic report private.

Only use sanitized recipes. Raw trace IDs, paths, text and predictions are never copied. For SQLite call `select(store.read_trace(), recipes)`. A shared error code can have several causes. Review actual evidence before adding a new recipe. This tool cannot reconstruct missing events or parameters and never executes requests.

Check `skipped_trace_lines` in `learn` for damaged rows and malformed events. With recipes, these also count toward `selection.skipped` and trigger `selection.review_required` even if all other records match.
