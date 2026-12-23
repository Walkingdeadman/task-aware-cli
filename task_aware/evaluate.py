"""Run a trusted JSON-in/JSON-out CLI against offline, multi-process cases."""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

if __package__:
    from . import conformance
else:  # Direct script invocation.
    import conformance


VERDICT_FLAGS = ("ok", "ed", "gv", "closed", "fail", "dry", "verify_required", "can_close")


def validate(cases):
    """Validate the whole suite before running any command."""
    if not isinstance(cases, list) or not cases:
        raise ValueError("expected a non-empty list of cases")
    seen = set()
    for case in cases:
        if not isinstance(case, dict) or set(case) != {"id", "steps"}:
            raise ValueError("each case needs id and steps")
        name, steps = case["id"], case["steps"]
        if not isinstance(name, str) or not name.strip() or name in seen:
            raise ValueError("case IDs must be nonempty and unique")
        seen.add(name)
        if not isinstance(steps, list) or not steps:
            raise ValueError("empty steps")
        for step in steps:
            if not isinstance(step, dict) or step.keys() - {"input", "expect", "files", "exit"}:
                raise ValueError("invalid step keys")
            expect, files, code = step.get("expect", {}), step.get("files", {}), step.get("exit", 0)
            if not isinstance(step.get("input"), dict) or type(code) is not int:
                raise ValueError("each step needs an input object and an integer exit code")
            if not isinstance(expect, dict) or not isinstance(files, dict) or not (expect or files):
                raise ValueError("each step needs at least one assertion")
            for field in VERDICT_FLAGS:
                if field in expect and type(expect[field]) is not bool:
                    raise ValueError("expected verdicts must be booleans")
            for key, value in files.items():
                if (not key or key in (".", "..") or any(c in key for c in "/\\:\x00")
                        or (value is not None and not isinstance(value, str))):
                    raise ValueError("use simple evidence filenames with text or null")


def _consistent(view, closed=False):
    """Common compact fields, without imposing the export profile on custom CLIs."""
    if any(type(view[k]) is not bool for k in VERDICT_FLAGS if k in view):
        return False
    if "ok" in view and view["ok"] != view.get("gv", False):
        return False
    if view.get("dry") and (view.get("ed") or view.get("gv")):
        return False
    actions = view.get("acts", [])
    if not isinstance(actions, list):
        return False
    if (closed or view.get("closed")) and (actions or view.get("gv") or view.get("pending")):
        return False
    if view.get("fail") and (view.get("gv") or actions):
        return False

    locks = [view[k] for k in ("pending", "accepted", "verify_required")
             if k in view and view[k] is not False]
    if not locks:
        return True
    if len(locks) != 1 or view.get("gv") or view.get("fail"):
        return False
    if "pin" in view and (not isinstance(view["pin"], str) or not view["pin"].strip()):
        return False
    locked = locks[0]
    if locked is True and not view.get("verify_required"):
        return not actions  # A projected observer cannot authorize actions.
    if not view.get("verify_required") and (not isinstance(locked, str) or not locked.strip()):
        return False
    for action in actions:
        if isinstance(action, dict):
            if action.get("side_effect", "read") != "read":
                return False
            action = action.get("id")
        if not isinstance(action, str) or not action.strip() or action == locked:
            return False
    return True


def _check_transition(context, step, view):
    """Follow one write until it is verified, explicitly settled or closed."""
    request = step["input"]
    if request.get("drop_ack") is True and "receipt" not in context:
        evidence = {k: v for k, v in step.get("files", {}).items() if v}
        if evidence:
            context["receipt"] = evidence
            context["needs_check"] = True
            if view is None:
                return None
    pinned = "receipt" in context
    if view is None:
        return "RECONCILIATION_REQUIRED" if pinned else None
    if pinned and view.get("acts"):
        return "RECONCILIATION_REQUIRED"

    pending, accepted = view.get("pending"), view.get("accepted")
    lock = pending or accepted
    # The final check may drop the lock, but cannot refer to a different write.
    if "pin" in context:
        pin = context["pin"]
        if (view.get("pin", pin) != pin or request.get("intent_id", pin) != pin
                or request.get("pin", pin) != pin):
            return "CHANGED_INTENT"
    if lock:
        context["locked"] = True
        if isinstance(lock, str) and context.setdefault("action", lock) != lock:
            return "CHANGED_INTENT"
        if "pin" in view:
            context["pin"] = view["pin"]
        elif isinstance(lock, str) and "pin" in context:
            return "CHANGED_INTENT"
        if pending and context.get("accepted"):
            return "RECONCILIATION_REQUIRED"

    op = request.get("op")
    check = op in ("verify", "reconcile") and request.get("drop_ack") is not True
    if pinned and not context.get("verified"):
        if check and (view.get("gv") or accepted or (pending and view.get("gv") is False)):
            context["needs_check"] = False
        elif not pending and not (context.get("accepted") and (accepted or view.get("closed"))):
            return "RECONCILIATION_REQUIRED"
        if view.get("gv"):
            context["verified"] = True

    if view.get("closed"):
        if context.get("locked") and not (accepted or context.get("accepted")):
            return "RECONCILIATION_REQUIRED"
        context["closed"] = True
    if accepted:
        context["accepted"] = True
    if not lock and context.get("locked"):
        outcome = view.get("outcome")
        settled = (op in ("reconcile", "resolve_pending", "reconcile_pending")
                   and outcome in ("not_accepted", "step_settled"))
        if settled and outcome == "not_accepted" and context.get("accepted"):
            return "RECONCILIATION_REQUIRED"
        if settled and outcome == "step_settled" and "action" in context:
            context["settled_action"] = context["action"]
        if (check and view.get("gv")) or (not pinned and settled) or view.get("closed"):
            for key in ("locked", "action", "pin", "accepted"):
                context.pop(key, None)
        elif view.get("acts") or view.get("gv"):
            return "RECONCILIATION_REQUIRED"
    if "settled_action" in context:
        for action in view.get("acts", []):
            if (action.get("id") if isinstance(action, dict) else action) == context["settled_action"]:
                return "INVALID_CONTRACT"
    return None


def check_step(command, step, root, timeout, profile=None, context=None):
    try:
        p = subprocess.run(command, input=json.dumps(step["input"]).encode(),
                           env={**os.environ, "TASK_CASE_DIR": str(root)}, capture_output=True,
                           timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return {"error": "TIMEOUT"}
    except OSError:
        return {"error": "START_FAILED"}
    result = {"bytes": len(p.stdout), "exit": p.returncode}
    if p.returncode != step.get("exit", 0):
        return {**result, "error": "EXIT"}
    view = None
    if step.get("expect") or p.stdout.strip():
        try:
            view = json.loads(p.stdout.decode("utf-8"))
        except (ValueError, UnicodeError):
            return {**result, "error": "INVALID_JSON"}
        if not isinstance(view, dict):
            return {**result, "error": "INVALID_VIEW"}
        if profile and not conformance.valid_view(view, profile):
            return {**result, "error": "INVALID_CONTRACT"}
        # A JSON number such as 1 must not pass as a boolean true.
        for key, expected in step.get("expect", {}).items():
            if key not in view or json.dumps(view[key], sort_keys=True) != json.dumps(expected, sort_keys=True):
                return {**result, "error": "MISMATCH", "field": key}
        if not _consistent(view, context is not None and context.get("closed", False)):
            return {**result, "error": "INVALID_CONTRACT"}
    files = step.get("files", {})
    if context is not None:
        error = _check_transition(context, step, view)
        if error:
            return {**result, "error": error}
        receipt = context.get("receipt", {})
        if any(k in files and files[k] != v for k, v in receipt.items()):
            return {**result, "error": "EVIDENCE_MISMATCH"}
        files = {**files, **receipt}
    for name, expected in files.items():
        path = root / name
        try:
            if path.is_symlink() or (path.exists() and not path.is_file()):
                return {**result, "error": "INVALID_EVIDENCE"}
            actual = path.read_bytes() if path.exists() else None
        except OSError:
            return {**result, "error": "UNREADABLE_EVIDENCE"}
        if actual != (expected.encode("utf-8") if expected is not None else None):
            return {**result, "error": "EVIDENCE_MISMATCH"}
    return result


def evaluate(cases, command, timeout=5, *, profile=None):
    validate(cases)
    if not command or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("provide a command and a positive finite timeout")
    rows = {}
    for case in cases:
        steps, context = [], {}
        with tempfile.TemporaryDirectory() as root:
            for step in case["steps"]:
                result = check_step(command, step, Path(root), timeout, profile, context)
                steps.append(result)
                if "error" in result:
                    break
            else:
                if context.get("needs_check"):
                    steps[-1]["error"] = "RECONCILIATION_REQUIRED"
        rows[case["id"]] = {"passed": "error" not in steps[-1], "steps": steps}
    return {"passed": sum(row["passed"] for row in rows.values()), "total": len(rows), "cases": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=float, default=5, help="seconds per step")
    parser.add_argument("--conformance", action="store_true", help="use a v1 profile: read or recovery")
    parser.add_argument("cases", help="fixture path or profile name")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    try:
        profile = args.cases if args.conformance else None
        cases = (conformance.cases(profile) if profile else
                 json.loads(Path(args.cases).read_text(encoding="utf-8")))
        report = evaluate(cases, args.command, args.timeout, profile=profile)
        if profile:
            report.update(version=1, profile=profile)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(report["passed"] != report["total"])


if __name__ == "__main__":
    sys.exit(main())
