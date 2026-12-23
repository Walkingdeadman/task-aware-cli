# When may a single write be retried after a lost reply?

[中文](README.md)

Optional protocol study. The framework, examples and `make check` need no Lean installation. To check both the proofs and implementation, run this from the repository root with Lean 4.16.0 and Python.

```sh
python3 -m experiments.recovery.check
```

The [Lean model](Recovery.lean) uses one `step` for proofs and table generation. The [comparison](check.py) builds eight states through the public API and applies 15 events separately to each. The handler reads its intent from disk on entry. A fresh engine reads the snapshot after each event. The comparison checks the next phase, intent recording, handler entry, write availability and goal verification. Add `--emit` to print just the Python observations.

## What holds in the model

- `call_requires_save` requires a recorded intent in the same step. A failed save prevents handler entry. Interruption between persistence and entry leaves a pending intent.
- `no_retry` covers arbitrary finite traces. Starting from pending, no handler call occurs without a `reject` proving nonacceptance. A wrong intent ID, blank evidence or restart cannot unlock it.
- `never_resend` covers submitted, accepted, verified, recheck, closed and failed phases. `only_verifier` requires independent confirmation to enter or regain success. Two positive examples exercise a legitimate retry and recovery with one handler call.

## Assumptions

One task, one executor, a single write action and atomic snapshots. The adapter withdraws the write after successful submission. `accept` and `reject` assume trusted downstream evidence for the matching intent. `verify_ok` assumes an independent check of the goal, which may already exist. A missing record does not establish nonacceptance.

The 120 comparisons exercise single transitions in this adapter. The unbounded finite-trace proofs apply to the model. They do not cover every Python adapter, multi-stage continuation, concurrent writers, power loss, evidence authenticity or real-world exactly-once effects. See the [file recovery test](../../docs/REGRESSION.en.md).
