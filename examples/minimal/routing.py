"""Replay recorded requests. Select per-domain policies before scoring new cases."""
import argparse
import csv
import json
from pathlib import Path

CONFIGS = ("2B", "2B_code", "3B")
DOMAINS = ("desk", "shop", "media")


def load_rows(path):
    groups = {"select": [], "heldout": []}
    seen = set()
    with path.open(encoding="utf-8", newline="") as source:
        for row in csv.DictReader(source):
            key = row["id"]
            if not key or key in seen or row["split"] not in groups or row["domain"] not in DOMAINS:
                raise ValueError(f"invalid or duplicate case {key}")
            seen.add(key)
            for name in ["gold", *(k + "_pred" for k in CONFIGS)]:
                if row[name] not in ("0", "1", "2"):
                    raise ValueError(f"invalid class for {key}")
            for config in CONFIGS:
                for suffix in ("_input", "_us"):
                    name = config + suffix
                    row[name] = int(row[name])
                    if row[name] <= 0:
                        raise ValueError(f"invalid measurement for {key}")
            groups[row["split"]].append(row)
    for name, rows in groups.items():
        if {r["domain"] for r in rows} != set(DOMAINS):
            raise ValueError(f"missing domain in {name}")
    return groups


def select(rows, configs, target):
    """Prefer the cheapest qualifying option. Expose any fallback explicitly."""
    policy, unmet = {}, []
    for domain in DOMAINS:
        batch = [r for r in rows if r["domain"] == domain]

        def cost(config):
            correct = sum(r[config + "_pred"] == r["gold"] for r in batch)
            shortfall = max(0, target * len(batch) - 100 * correct)
            return shortfall, sum(r[config + "_us"] for r in batch)

        choice = min(configs, key=cost)
        policy[domain] = choice
        if cost(choice)[0]:
            unmet.append(domain)
    return policy, unmet


def score(rows, policy):
    correct = big = tokens = elapsed = 0
    gained, lost = [], []
    for r in rows:
        model = policy[r["domain"]]
        ok = r[model + "_pred"] == r["gold"]
        if ok != (r["3B_pred"] == r["gold"]):
            (gained if ok else lost).append(r["id"])
        correct += ok
        big += model == "3B"
        tokens += r[model + "_input"]
        elapsed += r[model + "_us"]
    return {"correct": correct, "calls_3B": big, "input_tokens": tokens,
            "request_seconds": round(elapsed / 1e6, 3),
            "gained_vs_3B": gained, "lost_vs_3B": lost}


def format_pairs(rows):
    """Compare the two 2B answer formats on the very same labeled requests."""
    old = {r["id"] for r in rows if r["2B_pred"] == r["gold"]}
    new = {r["id"] for r in rows if r["2B_code_pred"] == r["gold"]}
    return {"cases": len(rows), "baseline_correct": len(old), "candidate_correct": len(new),
            "retained": len(old & new), "lost": sorted(old - new), "gained": sorted(new - old)}


def replay(groups, target, *, details=False):
    rows = groups["heldout"]
    scores = {k: score(rows, dict.fromkeys(DOMAINS, k)) for k in CONFIGS}
    for name, options in (("by_domain", ("2B", "3B")), ("by_domain_and_format", CONFIGS)):
        policy, unmet = select(groups["select"], options, target)
        scores[name] = {"policy": policy, "below_target_on_selection": unmet,
                        **score(rows, policy)}
    for result in scores.values():
        result["meets_target_overall"] = 100 * result["correct"] >= target * len(rows)
        if not details:
            for field in ("gained_vs_3B", "lost_vs_3B"):
                result[field] = len(result[field])
    report = {"source": "recorded_requests", "selection_target_pct": target,
              "selection_cases": len(groups["select"]), "heldout_cases": len(rows),
              "heldout": scores}
    if details:
        report["format_pairs"] = {
            domain: format_pairs([r for r in rows if r["domain"] == domain]) for domain in DOMAINS
        }
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=int, choices=(90, 95), default=90)
    parser.add_argument("--details", action="store_true", help="list paired changes by case ID")
    args = parser.parse_args()
    data = load_rows(Path(__file__).with_name("routing.csv"))
    print(json.dumps(replay(data, args.target, details=args.details), indent=2))
