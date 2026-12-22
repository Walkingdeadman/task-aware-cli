"""Offline export. A real process exit models a lost receipt after submission."""
import json
import os
from pathlib import Path
import sys

from task_aware import ActionSpec, ParamSpec, TaskEngine, TaskStore, TransitionResult
from .inspect_job import inspect_job


def run(root, request):
    ledger = root / "accepted.log"
    artifact = root / "export.txt"

    def send(task, params):
        if params["target"] != task.goal:
            return TransitionResult("blocked", failed=True, effect_delivered=False, error_code="WRONG_TARGET")
        with ledger.open("ab") as f:
            f.write((task.goal + "\n").encode())
        artifact.write_text(task.goal, encoding="utf-8")
        if request.get("drop_ack"):
            os._exit(7)  # Offline fixture only. No response and no result snapshot.
        return TransitionResult("submitted")

    def actions(task):
        if task.state != "ready":
            return []
        return [ActionSpec("send", "Submit export", send,
                           params=ParamSpec(required=("target",), scope=("target",)))]

    def verify(task):
        job = {"requested": task.goal, "phase": "complete" if artifact.is_file() else "queued"}
        if artifact.is_file():
            job["artifact"] = artifact.read_text(encoding="utf-8")
        result = inspect_job(job)
        return result["gv"], result["reason"], {}

    engine = TaskEngine(TaskStore(root), "ready", actions, verify, auto_advance=False)
    if request["op"] == "submit":
        engine.create("report", task_id="export")
        return engine.act("export", "send", request["params"])
    return {"resume": engine.resume, "verify": engine.verify}[request["op"]]("export")


if __name__ == "__main__":
    print(json.dumps(run(Path(os.environ["TASK_CASE_DIR"]), json.load(sys.stdin))))
