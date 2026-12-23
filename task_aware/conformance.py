"""Bundled v1 profiles. Keep arbitrary offline commands out of fixture data."""
import json
from pathlib import Path

PROFILES = ("read", "recovery")


def cases(profile):
    if profile not in PROFILES:
        raise ValueError("choose a v1 profile: read or recovery")
    package = Path(__file__).resolve().parent
    bundled = package / "_cases"
    if bundled.is_dir():
        base = more = bundled
    else:
        base = package.parent / "examples" / "minimal"
        more = package.parent / "contracts" / "v1"
    base = base / (profile + ".json")
    more = more / ("extra-" + profile + ".json")
    result = json.loads(base.read_text(encoding="utf-8")) + json.loads(more.read_text(encoding="utf-8"))
    if profile == "read":
        for case in result:
            for step in case["steps"]:
                expected = step["expect"]
                expected["reason"] = "verified" if expected["gv"] else "missing_or_wrong_artifact"
    else:
        for case in result:
            for step in case["steps"]:
                expected = step.get("expect", {})
                if expected.get("err") == "WRONG_TARGET":
                    expected.update(ed=False, fail=True, acts=[])
                elif expected.get("err") == "PENDING_OUTCOME_UNKNOWN":
                    expected.update(pending="send", acts=[])
                elif expected.get("err") == "TASK_ALREADY_TERMINAL":
                    expected.update(gv=True, acts=[])
                elif expected.get("ed") is True:
                    expected.update(acts=[])
    return result


def valid_view(view, profile):
    if profile not in PROFILES or not isinstance(view, dict) or type(view.get("gv")) is not bool:
        return False
    if profile == "read":
        return (view.get("ok", view["gv"]) is view["gv"]
                and view.get("reason") == ("verified" if view["gv"] else "missing_or_wrong_artifact"))
    if (view.get("id") != "export" or not isinstance(view.get("st"), str) or not view["st"]
            or view.get("ok") is not view["gv"] or type(view.get("ed")) is not bool):
        return False
    actions = view.get("acts")
    if not isinstance(actions, list) or any(not isinstance(a, str) or not a for a in actions):
        return False
    if len(set(actions)) != len(actions) or (actions and (view["ok"] or view["ed"])):
        return False
    for field in ("dry", "fail", "closed", "can_close", "verify_required"):
        if field in view and type(view[field]) is not bool:
            return False
    if view.get("fail") and (view["ok"] or actions):
        return False
    if view.get("dry") and (view["ok"] or view["ed"]):
        return False
    if "err" in view and (not isinstance(view["err"], str) or not view["err"]):
        return False
    pending, accepted = "pending" in view, "accepted" in view
    locks = sum((pending, accepted, view.get("verify_required", False)))
    if locks > 1 or (locks and (view["ok"] or view.get("fail") or actions)):
        return False
    if view.get("closed") and (not accepted or view.get("can_close")
                               or view.get("outcome", "closed_unverified") != "closed_unverified"):
        return False
    if view.get("outcome") == "closed_unverified" and not view.get("closed"):
        return False
    if view.get("outcome") == "accepted_unverified" and not accepted:
        return False
    if view.get("can_close") and not accepted:
        return False
    if pending or accepted or "pin" in view:
        return (view.get("pending" if pending else "accepted") == "send"
                and isinstance(view.get("pin"), str) and bool(view["pin"].strip())
                and not (pending and view["ed"]))
    return True
