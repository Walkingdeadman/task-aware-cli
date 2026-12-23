"""One booking per fresh TASK_CASE_DIR. Replace the local receiver and its readback."""
import json
import os
from pathlib import Path
import subprocess
import sys

from task_aware import ActionSpec, ParamSpec, TaskEngine, TaskStore, TransitionResult


def read_state(root):
    """Query the receiver, never the engine's cached success flag."""
    receipt, slot = root / "receipt", root / "slot"
    if any(p.is_symlink() or not p.is_file() for p in (receipt, slot)):
        return None, None
    return receipt.read_bytes(), slot.read_bytes()


def book(root, pin, slot):
    """Replace with a fixed, authorized CLI call using this idempotency key."""
    if (root / "receipt").exists() or (root / "receipt").is_symlink():
        raise FileExistsError("receiver already has a receipt")
    with (root / "slot").open("xb") as out:
        out.write(slot.encode())
    with (root / "receipt").open("xb") as out:
        out.write(pin.encode())


def record_intent(engine, params):
    view = engine.create("morning", task_id="booking")
    if view.get("err") == "TASK_ID_CONFLICT":
        return view
    # act persists the intent before calling send. Never generate a second ID.
    return engine.act("booking", "book", params)


def reconcile(task, receipt):
    pin = (task.pending_action or {}).get("id") or task.facts.get("pin")
    return pin if pin and receipt == pin.encode() else None


def verify_goal(root, task):
    receipt, slot = read_state(root)
    pin = reconcile(task, receipt)
    if not pin or slot != task.goal.encode():
        return False, "CHECK_RECEIVER: missing or conflicting evidence", {}
    return True, "verified", {"pin": pin}


def run(root, request):
    def send(task, params):
        if params["slot"] != task.goal:
            return TransitionResult("blocked", effect_delivered=False, failed=True, error_code="WRONG_SLOT")
        pin = task.pending_action["id"]
        try:
            book(root, pin, task.goal)
        except (OSError, subprocess.SubprocessError):
            return TransitionResult("ready", effect_delivered=False, outcome_unknown=True)
        if request.get("drop_ack") is True:
            os._exit(7)  # Test only. The receiver committed but the caller got no reply.
        return TransitionResult("sent", facts={"pin": pin})

    action = ActionSpec("book", "Reserve slot", send, side_effect="write",
                        params=ParamSpec(required=("slot",), scope=("slot",)))
    engine = TaskEngine(TaskStore(root), "ready", lambda t: [action] if t.state == "ready" else [],
                        lambda t: verify_goal(root, t), auto_advance=False)
    if request["op"] == "submit":
        if request.keys() - {"op", "params", "drop_ack"}:
            raise ValueError("unexpected input")
        return record_intent(engine, request["params"])
    return {"resume": engine.resume, "verify": engine.verify}[request["op"]]("booking")


if __name__ == "__main__":
    print(json.dumps(run(Path(os.environ["TASK_CASE_DIR"]), json.load(sys.stdin))))
