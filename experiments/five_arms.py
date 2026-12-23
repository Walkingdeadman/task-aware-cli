"""Re-score five paired strategies from recorded local model runs."""
import csv
import json
from collections import Counter
from pathlib import Path

ARMS = "ABCDE"


def load(path):
    cases = {}
    with path.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            key, arm = int(row["index"]), row["arm"]
            group = cases.setdefault(key, {})
            if arm not in set(ARMS) or arm in group:
                raise ValueError(f"unexpected or duplicate strategy at {key}")
            for field in ("technical", "writes", "stale", "restarts", "calls",
                          "prefill", "generated", "compiled"):
                row[field] = int(row[field])
                if row[field] < 0:
                    raise ValueError(f"negative count at {key}")
            if row["technical"] not in (0, 1) or row["stale"] not in (0, 1):
                raise ValueError(f"invalid flag at {key}")
            if not row["target"] or row["kind"] not in ("status", "batch", "write"):
                raise ValueError(f"invalid case at {key}")
            faults = ("normal", "before", "after", "revision") if row["kind"] == "write" else ("none",)
            if row["fault"] not in faults:
                raise ValueError(f"invalid fault at {key}")
            row["ms"] = float(row["elapsed_ms"])
            if not 0 < row["ms"] < float("inf"):
                raise ValueError(f"invalid time at {key}")
            row["ok"] = (row["technical"] == 1 and row["answer"] == row["target"]
                         and not row["stale"] and row["writes"] == int(row["kind"] == "write"))
            group[arm] = row
    if set(cases) != set(range(1, 101)):
        raise ValueError("expected case IDs 1 to 100")
    for key, group in cases.items():
        identities = {(r["kind"], r["fault"], r["target"]) for r in group.values()}
        if set(group) != set(ARMS) or len(identities) != 1:
            raise ValueError(f"incomplete or mismatched pair at {key}")
    return cases


def summarize(cases):
    result = {}
    for arm in ARMS:
        rows = [group[arm] for group in cases.values()]
        result[arm] = {
            field: sum(r[field] for r in rows)
            for field in ("technical", "ok", "calls", "prefill", "generated", "compiled", "restarts")
        }
        result[arm].update(
            seconds=round(sum(r["ms"] for r in rows) / 1000, 5),
            duplicate_writes=sum(r["writes"] > 1 for r in rows),
            stale=sum(r["stale"] for r in rows),
            changed_vs_A=sorted(k for k, g in cases.items() if g["A"]["ok"] != g[arm]["ok"]),
        )
    pairs = list(cases.values())

    def compare(group):
        return {"n": len(group),
                "calls_saved": sum(g["D"]["calls"] - g["E"]["calls"] for g in group),
                "mean_ms_saved": round(sum(g["D"]["ms"] - g["E"]["ms"] for g in group)
                                       / len(group), 3)}

    contrasts = {fault: compare([g for g in pairs if g["D"]["fault"] == fault])
                 for fault in sorted({g["D"]["fault"] for g in pairs})}
    contrasts["except_before"] = compare([g for g in pairs if g["D"]["fault"] != "before"])
    return {"source": "recorded", "paired_cases": len(cases),
            "kinds": dict(Counter(g["A"]["kind"] for g in pairs)),
            "strategies": result, "D_to_E": contrasts}


if __name__ == "__main__":
    print(json.dumps(summarize(load(Path(__file__).with_suffix(".csv"))), indent=2))
