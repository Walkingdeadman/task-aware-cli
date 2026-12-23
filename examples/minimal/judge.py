"""Translate selected formats into stable choices. Withhold unqualified domains."""
import json
from pathlib import Path

from task_aware.decision import Route, decide
from . import routing

OPTIONS = {
    "desk": ("IFT", ("it", "finance", "travel")),
    "shop": ("REF", ("refund", "exchange", "fix")),
    "media": ("CTS", ("captions", "translation", "summary")),
}


def approved_routes(selection, target=90):
    if type(target) is not int or not 1 <= target <= 100:
        raise ValueError("invalid target percentage")
    if (any(row["split"] != "select" for row in selection)
            or {row["domain"] for row in selection} != set(OPTIONS)):
        raise ValueError("expected only complete selection data")
    policy, below = routing.select(selection, routing.CONFIGS, target)
    routes = {}
    for domain, config in policy.items():
        if domain in below:
            continue
        letters, labels = OPTIONS[domain]
        codes = letters if config == "2B_code" else "ABC"
        routes[domain] = Route(config, tuple(zip(codes, labels)))
    return routes


def demo():
    data = routing.load_rows(Path(__file__).with_name("routing.csv"))
    routes = approved_routes(data["select"])
    # Offline stub emulates the wire format. No model, tool or write is invoked.
    def stub(route, question):
        return "E"

    return {"source": "stub", "approved": sorted(routes),
            "sample": decide(routes, "shop", "Please exchange this item", stub),
            "withheld": decide(routes, "media", "Translate this", stub)}


if __name__ == "__main__":
    print(json.dumps(demo(), indent=2))
