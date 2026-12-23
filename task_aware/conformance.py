"""Repository-local v1 profiles. Keep arbitrary offline commands out of fixture data."""
import json
from pathlib import Path

PROFILES = ("read", "recovery")


def cases(profile):
    if profile not in PROFILES:
        raise ValueError("choose a v1 profile: read or recovery")
    root = Path(__file__).resolve().parents[1]
    base = root / "examples" / "minimal" / (profile + ".json")
    more = root / "contracts" / "v1" / ("extra-" + profile + ".json")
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
        return view.get("reason") == ("verified" if view["gv"] else "missing_or_wrong_artifact")
    if (view.get("id") != "export" or not isinstance(view.get("st"), str) or not view["st"]
            or view.get("ok") is not view["gv"] or type(view.get("ed")) is not bool):
        return False
    actions = view.get("acts")
    if not isinstance(actions, list) or any(not isinstance(a, str) or not a for a in actions):
        return False
    if len(set(actions)) != len(actions) or (view["ok"] and actions):
        return False
    for field in ("dry", "fail"):
        if field in view and type(view[field]) is not bool:
            return False
    if view.get("fail") and (view["ok"] or actions):
        return False
    if view.get("dry") and (view["ok"] or view["ed"]):
        return False
    if "err" in view and (not isinstance(view["err"], str) or not view["err"]):
        return False
    if "pending" in view or "pin" in view:
        return (view.get("pending") == "send" and isinstance(view.get("pin"), str)
                and bool(view["pin"].strip()) and not actions and not view["ok"] and not view["ed"])
    return True
