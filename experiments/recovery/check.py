"""Observe single-write recovery through real TaskEngine calls and fresh disk reads."""
import argparse
import itertools
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

from task_aware import ActionSpec, TaskEngine, TaskStore, TransitionResult

# Reach each test state through the public API. Never seed a snapshot by hand.
PATHS = {
    "ready": (),
    "pending": ("lost",),
    "submitted": ("ack",),
    "accepted": ("lost", "accept"),
    "verified": ("ack", "verify_ok"),
    "recheck": ("ack", "verify_ok", "verify_no"),
    "closed": ("lost", "accept", "close"),
    "failed": ("refuse",),
}
WRITES = ("save_fail", "crash_before", "crash_after", "lost", "ack", "refuse")
EVENTS = (*WRITES, "invalid", "restart", "reject", "accept", "wrong_id", "blank",
          "verify_ok", "verify_no", "close")
HEADER = "source,event,target,recorded,called,writable,verified"


class Interrupted(Exception):
    """Cut off the operation at one specified fault boundary."""


def phase(t):
    if t.closed:
        return "closed"
    if t.failed:
        return "failed"
    if t.done:
        return "verified"
    if t.reverify_failed:
        return "recheck"
    if t.pending_action:
        return "pending"
    if t.accepted_action:
        return "accepted"
    return t.state


def exercise(root, event):
    store = TaskStore(root)
    recorded, called = [], []

    def send(task, _):
        intent = task.pending_action["id"]
        called.append(intent)
        # The callback must see its own intent on disk before any external effect.
        disk = TaskStore(root).load("t").pending_action
        if not disk or disk["id"] != intent or recorded != [intent]:
            raise AssertionError("handler entered without its durable intent")
        if event == "crash_after":
            raise Interrupted()
        if event == "lost":
            return TransitionResult("ready", effect_delivered=False, outcome_unknown=True)
        if event == "refuse":
            return TransitionResult("failed", effect_delivered=False, failed=True, error_code="REFUSED")
        return TransitionResult("submitted")

    def actions(task):
        return [ActionSpec("send", "Submit once", send)] if task.state == "ready" else []

    def engine(storage):
        return TaskEngine(storage, "ready", actions, lambda _: (event == "verify_ok", "probe", {}),
                          auto_advance=False)

    if event == "create":
        engine(store).create("submit", task_id="t")
        return

    before = store.load("t")
    source = phase(before)
    save = store.save

    def save_intent(task):
        if event == "save_fail":
            raise Interrupted()
        save(task)
        if task.pending_action and not called:
            recorded.append(task.pending_action["id"])
            if event == "crash_before":
                raise Interrupted()

    current = engine(store)
    if event in WRITES or event == "invalid":
        with patch.object(store, "save", save_intent):
            try:
                current.act("t", "unknown" if event == "invalid" else "send")
            except Interrupted:
                pass
    elif event == "restart":
        current.resume("t")
    elif event in ("reject", "accept", "wrong_id", "blank"):
        pin = (before.pending_action or before.accepted_action or {}).get("id", "none")
        current.resolve_pending("t", "wrong" if event == "wrong_id" else pin,
                                delivered=event == "accept", evidence=" " if event == "blank" else "ref")
    elif event in ("verify_ok", "verify_no"):
        current.verify("t")
    elif event == "close":
        current.close("t", reason="cannot observe", evidence="receipt")
    else:
        raise ValueError(event)

    cold = engine(TaskStore(root))
    view = cold.resume("t")
    after = cold.store.load("t")
    old_intent = before.pending_action or before.accepted_action
    new_intent = after.pending_action or after.accepted_action
    if old_intent and new_intent and old_intent["id"] != new_intent["id"]:
        raise AssertionError("recovery changed the intent ID")
    if view["ok"] != after.done or bool(view.get("gv")) != after.done:
        raise AssertionError("resume and persisted goal disagree")
    return (source, event, phase(after), len(recorded), len(called),
            int("send" in view["acts"]), int(after.done))


def observe():
    yield HEADER
    for source, event in itertools.product(PATHS, EVENTS):
        with tempfile.TemporaryDirectory() as root:
            exercise(root, "create")
            for step in PATHS[source]:
                exercise(root, step)
            row = exercise(root, event)
            if row[0] != source:
                raise AssertionError(f"setup reached {row[0]}, expected {source}")
            yield ",".join(map(str, row))


def compare(reference, observed):
    for number, (spec, actual) in enumerate(itertools.zip_longest(reference, observed), 1):
        if spec != actual:
            raise ValueError(f"row {number}: Lean {spec!r}, Python {actual!r}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--emit", action="store_true", help="emit the Python observations only")
    if parser.parse_args().emit:
        sys.stdout.buffer.write(("\n".join(observe()) + "\n").encode("ascii"))
    else:
        output = subprocess.run(["lean", "-DwarningAsError=true", "--run", "Recovery.lean"],
                                cwd=Path(__file__).resolve().parent, stdout=subprocess.PIPE,
                                check=True, timeout=60)
        compare(output.stdout.decode("ascii").splitlines(), observe())
        print(f"Matched {len(PATHS) * len(EVENTS)} recovery transitions")
