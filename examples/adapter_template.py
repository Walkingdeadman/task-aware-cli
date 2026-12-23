"""One booking per fresh TASK_CASE_DIR. Replace the local receiver and its readback."""
import json
import os
from pathlib import Path
import subprocess
import sys

from task_aware import ActionSpec, ParamSpec, TaskEngine, TaskStore, TransitionResult

SLOT = "morning"  # Host-authorized target, independent of the incoming request.


def reject(code):
    return {"err": code, "ok": False, "gv": False, "ed": False, "acts": []}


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
    view = engine.create(SLOT, task_id="booking")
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
    # Check scope before create/act can replay an earlier terminal verdict.
    op = request.get("op") if isinstance(request, dict) else None
    if op == "submit":
        params = request.get("params")
        if (request.keys() - {"op", "params", "drop_ack"} or type(request.get("drop_ack", False)) is not bool
                or not isinstance(params, dict) or params.keys() - {"slot", "dry_run"}
                or type(params.get("dry_run", False)) is not bool):
            return reject("INVALID_REQUEST")
        if params.get("slot") != SLOT:
            return reject("WRONG_SLOT")
        if params.get("dry_run"):
            return reject("DRY_RUN_UNSUPPORTED")
    elif op not in ("resume", "verify") or set(request) != {"op"}:
        return reject("INVALID_REQUEST")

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
    if op == "submit":
        return record_intent(engine, params)
    if not engine.store.exists("booking"):
        return reject("TASK_NOT_FOUND")
    if engine.store.load("booking").goal != SLOT:
        return reject("TASK_ID_CONFLICT")
    return {"resume": engine.resume, "verify": engine.verify}[op]("booking")


if __name__ == "__main__":
    print(json.dumps(run(Path(os.environ["TASK_CASE_DIR"]), json.load(sys.stdin))))
