# Choose a model and answer format before inference

[中文](ROUTING.md)

When a tool already knows its domain, use prior measurements to select a model and answer format before asking a question. Each policy uses one request per case. This [example](../examples/minimal/routing.py) replays recorded predictions and costs with the Python standard library. It needs no network or model weights.

```bash
python3 -m examples.minimal.routing
python3 -m examples.minimal.routing --target 95 --details
```

## Read the results

| Replay on 72 new cases | Correct | 3B calls | Input tokens | Warm request seconds |
|---|---:|---:|---:|---:|
| 2B fixed ABC | 50 | 0 | 5,410 | 29.596 |
| 2B semantic letters | 54 | 0 | 5,410 | 29.415 |
| 3B fixed ABC | 68 | 72 | 5,021 | 48.395 |
| Select model by domain | 67 | 48 | 5,146 | 41.825 |
| Select model and format by domain | 67 | 24 | 5,280 | 35.555 |

Compared with all 3B, the last row lost one correct answer, took 26.5% less summed request time and used 5.2% more input tokens. Use `--details` to see paired gains and losses by ID, including the lost case `x048`. A single small sample cannot establish equivalence. Every policy uses 72 model calls and samples 72 letters.

1. **Select** using only the 144 `select` rows of [routing.csv](../examples/minimal/routing.csv), 48 per domain. Minimize measured time among configurations meeting the target. When none qualify, maximize correct answers first, then minimize time. Inspect `below_target_on_selection` and withhold those configurations when the requirement is strict.
2. **Freeze** the choices. Both targets yield 2B fixed ABC for tickets, 2B semantic letters for returns and 3B fixed ABC for media. Tickets and media fell short of 90% during selection. The caller supplies the domain before inference. Routing has no access to the answer key.
3. **Score** on the 72 `heldout` rows, 24 per domain. Read the selected prediction, input count and time for each paired ID. Here 67/72 clears 90% overall. No policy reaches 95%. Exit zero means the replay ran. Check `meets_target_overall` separately. Use fresh cases if you tune the policy again.

## Changing a model or response format

Keep tasks, evidence requirements and tool permissions fixed. Compare the same IDs and report losses and gains separately. In `--details`, see `format_pairs.desk`. Switching the 2B model from ABC to semantic letters kept the score at 21/24. It lost `x041` and gained `x048`, retaining 20 of the 21 previously correct answers. Resolve missing pairs first. Omit the retention rate if the baseline got none right.

When switching models mid-task, resume from durable state and downstream records. Reconcile pending writes first and stop if evidence is missing. A saved prediction can still be wrong. After confirming non-acceptance, check the source revision, rules and authorization before reusing a previous choice. Check business decisions, delivered results and duplicate writes separately before comparing cost per correct completion.

## When can a saved prediction lead to a write?

In the [handoff experiment](../experiments/handoff/README.en.md), 18 saved choices led to new tickets during simulated model outages. Nine went to the wrong team. In a [separate set of 36 requests](../experiments/agreement/README.en.md), two models agreed on five wrong choices. Score these experiments separately.

Run `python3 -m examples.minimal.reviewed_choice`. In this [example](../examples/minimal/reviewed_choice.py), both models suggest IT for a booking. An independent reviewer approves Travel. `check` reads that decision. At submission the receiver rechecks the ticket, source and policy revisions, team and expiry. After a lost acknowledgement, `verify` matches the actual assignment against the intent and approval. Expiry prevents new submissions while allowing verification of existing receipts.

This fixture is single-threaded. In production, make the conditional check and unique insert atomic at the receiver. A [separate regression](../tests/test_reviewed_choice.py) withholds all 18 previous suggestions without approval, including nine originally correct choices. Count those deferrals separately from successes.

## Data and limits

One author wrote and labeled synthetic short requests in English and Chinese, evenly split in both sets. Some patterns recur. The domain differences in an earlier format comparison on the 144 cases motivated this follow-up. The choices were fixed before inference on the additional 72. The file preserves one observation for each of `2B`, `2B_code` and `3B` per case, 648 in total.

- `id` is an anonymous case ID. `gold` and `*_pred` use class indices 0, 1, 2. The order is IT, Finance, Travel (IFT) for `desk`, Refund, Exchange, Fix (REF) for `shop`, and Captions, Translation, Summary (CTS) for `media`. Only `2B_code` answers with the letters in parentheses. The others use ABC.
- `*_input` counts actual input tokens including the chat template. `*_us` measures sending a local request through parsing its response, rounded to microseconds. Templates differ. Individual times vary. Sums exclude model startup, switching and orchestration.
- Original runs used an Apple M1, four CPU threads, a 2,048-token window, Qwen3.5-2B and Qwen2.5-3B-Instruct, both Q4_K_M. Each request started with empty context and greedily selected one legal letter. Replay recomputes policy selection and scoring only. It cannot remeasure inference, end-to-end latency, energy, billing or real-world performance.

For your own task, define the domain, external success evidence and safe stops. Reserve fresh cases from other authors. Run every candidate on the same inputs and include tool definitions, vision and review costs in your acceptance criteria. Keep write authorization and independent checks separate from model selection.

## Connect a model

Run `python3 -m examples.minimal.judge`. The [example](../examples/minimal/judge.py) admits only domains reaching 90% during selection. Its stub returns E for an exchange. Two domains are withheld. The replay score of 67/72 includes those domains and cannot be attributed to this stricter policy.

Supply [decide](../task_aware/decision.py) with an approved domain map, the known domain, a minimal question and a `predict(route, question)` callback. Use `route.config` to select the backend, offer `route.options` as code and semantic ID pairs and return exactly one code. Enforce timeouts, cost and data boundaries inside the callback. An unknown domain, empty input, adapter failure or invalid code returns `choice=None` for separate review. The decision never executes an action.
