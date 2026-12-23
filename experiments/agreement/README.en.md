# Can two matching predictions authorize a ticket assignment?

[中文](README.md)

**Five of 17 matching predictions routed the ticket to the wrong team.** Both models sent `p36` to IT. The request was to book a train seat for an IT technician, so the expected team was Travel. Keep independent authorization at the write boundary.

Run `python3 -I -B verify.py` here with Python 3.10+. The standard-library script checks both CSVs and rescores recorded outputs offline.

## Primary comparison

36 new synthetic requests cover IT, Finance and Travel with six requests per team in each of English and Chinese. Each language/team group uses each option order once. Requests, labels, primary orders and scoring rules were fixed before inference. Only the scorer sees the labels.

Assume a saved 3B recommendation per ticket. Its initial cost was 36 calls and 1,867 input tokens. The policies reuse the same answers. Deferred cases receive no credit.

| Policy | Correct | Wrong | Deferred | Extra calls | Extra input tokens |
|---|---:|---:|---:|---:|---:|
| Keep 3B | 27 | 9 | 0 | 0 | 0 |
| Replace with 2B | 15 | 21 | 0 | 36 | 2,073 |
| Require agreement | 12 | 5 | 19 | 36 | 2,073 |
| Defer all | 0 | 0 | 36 | 0 | 0 |

Requiring agreement withheld four original errors and 15 correct decisions. Among retained decisions 12/17 were correct, compared with 27/36 originally. See `primary.agree.wrong_ids` for shared errors. The replay made no writes and assigns no outcome or cost to human review.

## Permute the choices

Show both models the same ordering and try all six permutations per request. Compare the team each letter denotes. The 3B model changed teams at least once on 26/36 requests and the 2B model on 36/36. Of 216 pairs, 96 agreed and 32 of those were wrong, spread across 20 requests. Requiring all 12 predictions per request to agree deferred every ticket.

The primary comparison is a subset of these 432 calls with 23,640 input tokens. Each emitted one constrained letter with no further decode steps. The sample size remains 36 requests.

## Reproduction scope

`cases.csv` lists ID, text, target team and primary order. Each `answers.csv` row pairs both letters and input lengths including templates for one ID and order. `I/F/T` stand for IT, Finance and Travel. For `FIT`, use the mapping below. Substitute the request on line two and generate line three from the order with two spaces between options.

```text
Route by request. IT fixes software, Finance handles payments and invoices, Travel manages bookings.
Reserve a train seat for the new IT technician.
A=Finance  B=IT  C=Travel
One letter.
```

Qwen2.5-3B-Instruct and Qwen3.5-2B ran locally using llama.cpp, Q4_K_M, Apple M1, four CPU threads, context 2048. Start each prompt with empty context. Use `<|im_start|>user\n{text}<|im_end|>\n<|im_start|>assistant\n` and append `<think>\n\n</think>\n\n` for 2B only. Take the highest first-token logit among A, B and C. Warm-ups excluded.

A second run in fresh processes on the same machine matched the prompts, candidate logits, answers and input counts on all 432 calls. Only the first run contributes to the score.

One author wrote and labelled the requests. Both models belong to the same family and differ in generation and template. These counterexamples disprove a guarantee of correctness from agreement. They cannot estimate error rates elsewhere, isolate model size or price real reviews.
