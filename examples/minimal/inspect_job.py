"""One-shot aggregate for a completed export, with an independent artifact check."""
import argparse
import json
import sys


def inspect_job(job):
    target = job.get("requested")
    valid = (isinstance(target, str) and bool(target.strip()) and
             job.get("phase") == "complete" and job.get("artifact") == target)
    return {"gv": valid, "reason": "verified" if valid else "missing_or_wrong_artifact"}


def verdict_only(result):
    """Only for callers that stop on any unverified result."""
    return {"gv": result["gv"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--verdict-only", action="store_true",
                        help="return only gv when the caller only needs a pass/stop decision")
    args = parser.parse_args()
    result = inspect_job(json.load(sys.stdin))
    if args.verdict_only:
        print(json.dumps(verdict_only(result), separators=(",", ":")))
    else:
        print(json.dumps(result))
