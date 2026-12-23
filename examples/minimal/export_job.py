"""Publish a small file once in a dedicated directory. Exit 7 simulates a lost reply."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

from task_aware import ActionSpec, ParamSpec, TaskEngine, TaskStore, TransitionResult
from .inspect_job import inspect_job


def build_engine(root, store, *, drop_ack=False, payload=b"report"):
    ledger = root / "accepted.log"
    artifact = root / "export.txt"
    receipt = root / "delivery.id"

    def expected(task):
        return task.scenario.get("sha256", sha256(task.goal.encode()).hexdigest())

    def send(task, params):
        if params["target"] != task.goal:
            return TransitionResult("blocked", failed=True, effect_delivered=False, error_code="WRONG_TARGET")
        if sha256(payload).hexdigest() != expected(task):
            return TransitionResult("blocked", failed=True, effect_delivered=False, error_code="SOURCE_CHANGED")
        if any(path.exists() or path.is_symlink() for path in (artifact, ledger, receipt)):
            return TransitionResult("blocked", failed=True, effect_delivered=False, error_code="TARGET_EXISTS")
        pin = task.pending_action["id"]
        try:
            # No overwrite. A partial publication stays pending until reconciled.
            for path, data in ((artifact, payload), (ledger, (task.goal + "\n").encode()),
                               (receipt, pin.encode())):
                with path.open("xb") as stream:
                    stream.write(data)
        except OSError:
            return TransitionResult("ready", effect_delivered=False, outcome_unknown=True,
                                    error_code="PUBLICATION_UNCERTAIN")
        if drop_ack:
            os._exit(7)  # Offline fixture only. No response and no result snapshot.
        return TransitionResult("submitted", facts={"intent": pin})

    def actions(task):
        if task.state != "ready":
            return []
        return [ActionSpec("send", "Submit export", send,
                           params=ParamSpec(required=("target",), scope=("target",)))]

    def verify(task):
        pin = (task.pending_action or task.accepted_action or {}).get("id") or task.facts.get("intent")
        if not pin or any(p.is_symlink() or not p.is_file() for p in (artifact, ledger, receipt)):
            return False, "MISSING_EVIDENCE: cannot bind a complete export", {}
        if receipt.read_bytes() != pin.encode() or ledger.read_bytes() != (task.goal + "\n").encode():
            return False, "RECEIPT_MISMATCH: check intent and acceptance count", {}
        result = inspect_job({"requested": expected(task), "phase": "complete",
                              "artifact": sha256(artifact.read_bytes()).hexdigest()})
        if not result["gv"]:
            return False, "CONTENT_MISMATCH: output differs from the bound input", {}
        return True, result["reason"], {"intent": pin}

    return TaskEngine(store, "ready", actions, verify, auto_advance=False)


def run(root, request, *, sqlite=False, source=None):
    if sqlite:
        from task_aware.sqlite_store import SQLiteStore
        store = SQLiteStore(root / "tasks.sqlite3")
    else:
        store = TaskStore(root)
    if request["op"] == "submit":
        payload = source.read_bytes() if source is not None else b"report"
        engine = build_engine(root, store, payload=payload, drop_ack=request.get("drop_ack") is True)
        scenario = {"sha256": sha256(payload).hexdigest()} if source is not None else {}
        created = engine.create("report", scenario=scenario, task_id="export")
        if created.get("err") == "TASK_ID_CONFLICT":
            return created
        return engine.act("export", "send", request["params"])
    engine = build_engine(root, store)
    return {"resume": engine.resume, "verify": engine.verify}[request["op"]]("export")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sqlite", action="store_true")
    parser.add_argument("--source", type=Path, help="host-selected small input file for submit")
    args = parser.parse_args()
    print(json.dumps(run(Path(os.environ["TASK_CASE_DIR"]), json.load(sys.stdin),
                         sqlite=args.sqlite, source=args.source)))
