"""Offline export. A real process exit models a lost receipt after submission."""
import argparse
import json
import os
from pathlib import Path
import sys

from task_aware import ActionSpec, ParamSpec, TaskEngine, TaskStore, TransitionResult
from .inspect_job import inspect_job


def build_engine(root, store, *, drop_ack=False):
    ledger = root / "accepted.log"
    artifact = root / "export.txt"

    def send(task, params):
        if params["target"] != task.goal:
            return TransitionResult("blocked", failed=True, effect_delivered=False, error_code="WRONG_TARGET")
        with ledger.open("ab") as f:
            f.write((task.goal + "\n").encode())
        artifact.write_text(task.goal, encoding="utf-8")
        if drop_ack:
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

    return TaskEngine(store, "ready", actions, verify, auto_advance=False)


def run(root, request, *, sqlite=False):
    if sqlite:
        from task_aware.sqlite_store import SQLiteStore
        store = SQLiteStore(root / "tasks.sqlite3")
    else:
        store = TaskStore(root)
    engine = build_engine(root, store, drop_ack=request.get("drop_ack") is True)
    if request["op"] == "submit":
        engine.create("report", task_id="export")
        return engine.act("export", "send", request["params"])
    return {"resume": engine.resume, "verify": engine.verify}[request["op"]]("export")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sqlite", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run(Path(os.environ["TASK_CASE_DIR"]), json.load(sys.stdin), sqlite=args.sqlite)))
