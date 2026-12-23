"""Rescore frozen, paired routing decisions without models or network access."""
import csv
import hashlib
import io
import itertools
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIGESTS = {
    "cases.csv": "fdba5e1e1e7b4b6d0eb95450f2a5e1881a3f82a7e8727065801de17c0eea3794",
    "answers.csv": "206670d5acc851a18e48e501ac711905278d6e3b0eb8875da79f172d8df40950",
}
ORDERS = {"".join(p) for p in itertools.permutations("IFT")}
MODELS = ("3b", "2b")


def read(name):
    data = (ROOT / name).read_bytes()
    if hashlib.sha256(data).hexdigest() != DIGESTS[name]:
        raise ValueError(f"{name} checksum mismatch")
    return list(csv.DictReader(io.StringIO(data.decode("utf-8"))))


def score(cases, answers):
    tickets = {r["id"]: r for r in cases}
    expected = {f"p{i:02d}" for i in range(1, 37)}
    if len(cases) != len(expected) or set(tickets) != expected:
        raise ValueError("missing or duplicate ticket")
    for case in cases:
        if case["primary"] not in ORDERS or case["target"] not in set("IFT"):
            raise ValueError("invalid order or target")

    pairs = {}
    for row in answers:
        uid, order = row["id"], row["order"]
        if uid not in tickets or order not in ORDERS or (uid, order) in pairs:
            raise ValueError("unexpected or duplicate pair")
        pair = {}
        for m in MODELS:
            letter, tokens = row[f"answer_{m}"], int(row[f"input_{m}"])
            if letter not in set("ABC") or not 0 < tokens < 2048:
                raise ValueError("invalid choice or token count")
            # Resolve a position to a stable team before comparing across orders.
            pair[m] = (order["ABC".index(letter)], tokens)
        pairs[uid, order] = pair
    if len(pairs) != len(tickets) * len(ORDERS):
        raise ValueError("missing pair")

    primary = {uid: pairs[uid, case["primary"]] for uid, case in tickets.items()}
    by_ticket = {uid: {m: {pairs[uid, order][m][0] for order in ORDERS} for m in MODELS}
                 for uid in tickets}

    def evaluate(choices):
        wrong = [uid for uid, choice in choices.items()
                 if choice is not None and choice != tickets[uid]["target"]]
        selected = sum(choice is not None for choice in choices.values())
        return dict(correct=selected - len(wrong), wrong=len(wrong), deferred=len(tickets) - selected,
                    wrong_ids=sorted(wrong))

    def unanimous(values):
        return next(iter(values)) if len(values) == 1 else None

    def costs(records):
        return {m: dict(calls=len(records), input_tokens=sum(pair[m][1] for pair in records.values()))
                for m in MODELS}

    agreed = {key: pair["3b"][0] for key, pair in pairs.items() if pair["3b"][0] == pair["2b"][0]}
    errors = [uid for (uid, _), choice in agreed.items() if choice != tickets[uid]["target"]]
    return {
        "primary": {
            **{m: evaluate({uid: pair[m][0] for uid, pair in primary.items()}) for m in MODELS},
            "agree": evaluate({uid: agreed.get((uid, t["primary"])) for uid, t in tickets.items()}),
            "defer_all": evaluate(dict.fromkeys(tickets)),
            "usage": costs(primary),
        },
        "all_orders": {
            "pairs": len(pairs), "agreed": len(agreed), "wrong_agreements": len(errors),
            "tickets_with_wrong_agreement": len(set(errors)),
            "changed_team": {m: sum(len(v[m]) > 1 for v in by_ticket.values()) for m in MODELS},
            "unanimous_12": evaluate({uid: unanimous(v["3b"] | v["2b"]) for uid, v in by_ticket.items()}),
            "usage": costs(pairs),
        },
    }


if __name__ == "__main__":
    print(json.dumps(score(read("cases.csv"), read("answers.csv")), indent=2))
