"""Compare simulated read interfaces, then check a real subprocess restart offline."""
import json
from pathlib import Path
import sys

from task_aware.core import utf8_bytes
from task_aware.evaluate import evaluate, validate
from .inspect_job import inspect_job, verdict_only


def stepwise(job):
    """Only request an artifact when the status identifies a finished job."""
    status = {"phase": job.get("phase"), "requested": job.get("requested")}
    replies = [status]
    key = status["requested"]
    if status["phase"] == "complete" and isinstance(key, str) and key.strip():
        replies.append({"artifact": job.get("artifact")})
    return replies


def compare_reads(cases):
    validate(cases)
    counts = {"stepwise": 0, "aggregate": 0, "verdict_only": 0}
    checks = calls = passed = false_positives = 0
    failures = []
    for case in cases:
        for index, step in enumerate(case["steps"], 1):
            job = step["input"]
            expected = step["expect"]
            replies = stepwise(job)
            before = inspect_job({k: v for reply in replies for k, v in reply.items()})
            after = inspect_job(job)
            checks += 1
            calls += len(replies)
            counts["stepwise"] += sum(map(utf8_bytes, replies))
            counts["aggregate"] += utf8_bytes(after)
            counts["verdict_only"] += utf8_bytes(verdict_only(after))
            if before["gv"] is after["gv"] is expected["gv"] and before == after and all(
                k in after and after[k] == v for k, v in expected.items()
            ):
                passed += 1
            else:
                failures.append({"id": case["id"], "step": index})
            if not expected["gv"] and (before["gv"] or after["gv"]):
                false_positives += 1
    return {"checks": checks, "passed": passed, "false_positive_checks": false_positives,
            "calls": {"stepwise": calls, "aggregate": checks}, "response_bytes": counts,
            "failures": failures}


def main():
    def fixture(name):
        return json.loads(Path(__file__).with_name(name).read_text(encoding="utf-8"))

    reads = compare_reads(fixture("read.json"))
    recovery = evaluate(fixture("recovery.json"),
                        [sys.executable, "-B", "-m", "examples.minimal.export_job"])
    failed = [key for key, case in recovery["cases"].items() if not case["passed"]]
    lost = recovery["cases"]["lost_ack"]["steps"]
    report = {"simulated_reads": reads,
              "subprocess_recovery": {"passed": recovery["passed"], "cases": recovery["total"],
                                      "lost_ack_exits": [s.get("exit") for s in lost],
                                      "failures": failed}}
    print(json.dumps(report, indent=2))
    return int(bool(reads["failures"] or failed))


if __name__ == "__main__":
    sys.exit(main())
