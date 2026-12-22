"""Optional compact response composition for a trusted, single-executor adapter."""
from .core import TaskEngine


def agent_response(engine: TaskEngine, step: dict) -> dict:
    """Attach decision details or run a final check. Never dispatch an action.

    Pass the immediate result of create/act, not a cached or model-supplied view.
    The outer verdict always reflects verification when the two disagree.
    """
    if not engine.compact_output or not engine.id_only_actions:
        raise ValueError("requires compact views with action IDs")
    if step.get("dry") or step.get("replayed") or step.get("pending") or step.get("fail"):
        return step
    if step.get("ok") or step.get("verify_required"):
        if step.get("err"):
            return step
        check = engine.verify(step["id"])
        repeated = {"id", "st", "ok", "acts", "facts", "ed"}
        if check["gv"] and all(check.get(k) == step.get(k) for k in repeated):
            return {**step, "check": {k: v for k, v in check.items() if k not in repeated}}
        return {**check, "step": step}
    if step.get("acts"):
        details = engine.actions(step["id"], describe=True)
        if (details["st"] != step["st"] or details.get("err") or
                [a["id"] for a in details["acts"]] != step["acts"]):
            return {**step, "acts": [], "err": "REFRESH_ACTIONS"}
        return {**step, "acts": details["acts"]}
    return step
