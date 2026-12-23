# Resuming a ticket after changing models

[中文](README.md)

Run `python3 -I -B verify.py` from this directory with Python 3.10+. This is a standard-library rescore of fixed recordings. The script checks both data files, matches cases and reconstructs results from the receiver fields. It does not run a model.

## What was measured

18 synthetic requests each need an amount in cents, a department and an impact level. A worker exited before acceptance with definitive rejection evidence on nine requests, and after acceptance but before acknowledgement on nine others. Its replacement checked downstream records, received a follow-up and archived the ticket. Every strategy used the same exclusive receiver and receipt lookup.

- A asks the model to select a transaction filter and sums the amounts in code.
- B selects the known filter in code. Both A and B recompute the department when non-acceptance is confirmed.
- C uses B's calculation and [TaskEngine](https://github.com/armyja/task-aware-cli/tree/4ca420edfb6feba8a96ae9aa03bb996f648ea6dc) to save a decision and a write intent. It reuses the saved decision after confirmed non-acceptance. All three reuse accepted tickets.

The original run used Qwen3.5-2B and Qwen2.5-3B-Instruct, Q4_K_M, four CPU threads on an Apple M1 and a 2048-token context. Each prompt started with empty context and sampled one constrained letter greedily. Model generation and templates differ along with parameter count.

## Results

Each cell gives correct tickets out of 18, model calls and input tokens in that order.

| First → second | A · Atomic | B · Aggregate | C · Stateful |
|---|---:|---:|---:|
| 3B → 3B | 7 / 72 / 3072 | 7 / 45 / 2262 | 7 / 36 / 1805 |
| 3B → 2B | 4 / 72 / 3271 | 4 / 45 / 2416 | 3 / 36 / 1909 |
| 2B → 2B | 1 / 72 / 3461 | 1 / 45 / 2516 | 1 / 36 / 2009 |
| 2B → 3B | 4 / 72 / 3262 | 4 / 45 / 2362 | 4 / 36 / 1905 |

All 216 normal continuations matched the intended writes. Only 47 met all three business criteria. Counting shared starts once gives 468 requests and 23,224 input tokens, excluding warm-ups. Repeating the main run locally reproduced all 468 choices and input counts.

For 3B → 2B, C saved nine calls over B, all on confirmed rejections. Total input fell 21.0%, yet input per correct ticket rose from 604 to 636.3. On `u01` the saved choice routed a blank invoice page to Finance. Reassessment by B corrected it to IT. Each strategy retained only two of the seven tickets originally correct with 3B → 3B.

Two controls used separate checkpoint copies. None of 108 unavailable-receipt branches wrote anything new. None of 108 simulated model outages completed an archive. C still created 18 tickets from previously rejected intents before reaching the next model call. **Nine of those had the wrong department.**

## Reading the records

`cases.csv` lists the requests, labels and two amounts per transaction status separated by `+`. In `records.csv`, group by `id,arm,first`. Each of 108 starts has four independent continuations (`2`, `3`, `unknown`, `outage`). Exit codes 71 and 73 indicate confirmed rejection and lost acknowledgement. `filter/team/impact` are model choices. `inputs` lists prompt lengths in that order, skipping empty choices. `write/archive` count attempts in this process. `ticket_*` and `final_*` describe the receiver's ticket and archive. `readback` indicates technical verification. Empty fields are inapplicable or absent.

Fault type varies with request text. The 540 rows reuse inputs and checkpoints. The shared receiver prevents attributing deduplication to persistence alone. These data cannot establish general resistance to model changes. Weights, full prompts, timing and separate model probes are outside this replay.
