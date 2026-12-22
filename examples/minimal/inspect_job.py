"""One-shot aggregate for a completed export, with an independent artifact check."""
import json
import sys


def inspect_job(job):
    target = job.get("requested")
    valid = (isinstance(target, str) and bool(target.strip()) and
             job.get("phase") == "complete" and job.get("artifact") == target)
    return {"gv": valid, "reason": "verified" if valid else "missing_or_wrong_artifact"}


if __name__ == "__main__":
    print(json.dumps(inspect_job(json.load(sys.stdin))))
