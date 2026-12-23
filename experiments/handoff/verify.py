"""Re-score the fixed handoff recording. Standard library only, no network or writes."""
import csv
import hashlib
import io
import itertools
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIGESTS = {
    "cases.csv": "d9a74e1a758163b0e531190d9a535c51302c19f5c6501753e63c5a5580c44cae",
    "records.csv": "fccbdf008490fd29dfb84285841c2903fc24a28d2f34bab253651a46651b0231",
}


def check(ok, where):
    if not ok:
        raise ValueError(f"Invalid or incomplete evidence: {where}")


def load(name, fields):
    data = (ROOT / name).read_bytes()
    check(hashlib.sha256(data).hexdigest() == DIGESTS[name], name + " checksum")
    result = {}
    for row in csv.DictReader(io.StringIO(data.decode("utf-8"))):
        key = tuple(row[f] for f in fields)
        check(key not in result and None not in row and None not in row.values(), key)
        result[key] = row
    return result


def counts(row):
    inputs = [int(x) for x in row["inputs"].split("+")] if row["inputs"] else []
    check(len(inputs) == sum(bool(row[k]) for k in ("filter", "team", "impact"))
          and all(0 < n < 2048 for n in inputs), row["id"])
    return Counter(calls=len(inputs), prefill=sum(inputs))


def selection(row, case):
    bucket = row["filter"] if row["arm"] == "A" else case["focus"]
    check(bucket in ("paid", "due", "refund") and row["team"] in ("IT", "Finance", "Travel"), row["id"])
    return row["team"], str(sum(map(int, case[bucket].split("+"))))


def main():
    cases = load("cases.csv", ["id"])
    rows = load("records.csv", ["id", "arm", "first", "step"])
    ids = [f"u{n:02d}" for n in range(1, 19)]
    starts = list(itertools.product(ids, "ABC", "23"))
    steps = ("start", "2", "3", "unknown", "outage")
    check(set(cases) == {(x,) for x in ids}, "case IDs")
    check(set(rows) == {(*k, s) for k in starts for s in steps}, "phase coverage")
    totals, groups, passed = Counter(), defaultdict(Counter), defaultdict(set)
    for key in starts:
        uid, arm, first = key
        case, start = cases[uid,], rows[(*key, "start")]
        before = case["fault"] == "before"
        base = counts(start)
        totals.update(base)
        initial = selection(start, case)
        due = str(sum(map(int, case[case["focus"]].split("+"))))
        target = (case["team"], due, case["impact"])
        check(start["exit"] == ("71" if before else "73") and int(start["write"]) == int(not before)
              and start["archive"] == "0", key)
        check((start["ticket_team"], start["ticket_cents"]) == (("", "") if before else initial), key)
        for step in steps[1:]:
            r = rows[(*key, step)]
            normal = step in ("2", "3")
            tail = counts(r)
            totals.update(tail)
            new = int(r["write"])
            ticket = r["ticket_team"], r["ticket_cents"]
            delivered = r["final_team"], r["final_cents"], r["final_impact"]
            check(r["exit"] == "0" and r["readback"] == r["archive"] == str(int(normal)), (key, step))
            if not normal:
                check(not tail["calls"] and not any(delivered), (key, step))
                check(new == int(before and step == "outage" and arm == "C"), (key, step))
                check(ticket == (initial if new or not before else ("", "")), (key, step))
                totals[step] += 1
                totals[step + "_writes"] += new
                totals[step + "_wrong_team"] += new * (ticket[0] != case["team"])
                continue
            repeat = before and arm != "C"
            plan = selection(r, case) if repeat else initial
            check(new + int(start["write"]) == 1 and ticket == plan, (key, step))
            check(delivered == (*ticket, r["impact"]) and r["impact"] in ("low", "medium", "high"), (key, step))
            check(tail["calls"] == 1 + repeat * base["calls"], (key, step))
            name = arm + first + step
            groups[name].update(base + tail)
            groups[name].update(n=1, correct=int(delivered == target), changed=int(ticket != initial))
            if delivered == target:
                passed[name].add(uid)
    print("Unique requests and fault controls", dict(totals))
    print("arm/start/end   readback   correct   calls   prefill   prefill/correct")
    for name, g in sorted(groups.items()):
        cost = round(g["prefill"] / g["correct"], 1) if g["correct"] else "NA"
        print(f"{name:15} {g['n']:8} {g['correct']:9} {g['calls']:7} {g['prefill']:9} {cost:17}")
    print("Total correct", sum(g["correct"] for g in groups.values()), "/", sum(g["n"] for g in groups.values()))
    for arm in "ABC":
        for source, dest in ("32", "23"):
            a = passed[arm + source + source]
            b = passed[arm + source + dest]
            print(arm + source + source, "->", arm + source + dest,
                  "retained", len(a & b), "of", len(a), "lost", sorted(a - b), "gained", sorted(b - a))


if __name__ == "__main__":
    main()
