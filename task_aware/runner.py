"""A host binds one task and its public actions. Clients supply a single JSON request."""
import copy
import json
import sys


class InvalidRequest(ValueError):
    pass


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidRequest("duplicate key")
        result[key] = value
    return result


def _parse(data):
    try:
        request = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
        json.dumps(request, allow_nan=False, ensure_ascii=False).encode("utf-8")
    except (ValueError, RecursionError) as exc:
        raise InvalidRequest("invalid JSON") from exc
    return request


class Runner:
    """Bind an explicit-action engine. The host controls authorization and storage."""

    def __init__(self, engine, *, task_id, goal, actions=()):
        if engine.auto_advance or not engine.compact_output or not engine.id_only_actions:
            raise ValueError("use explicit actions and compact ID views")
        if isinstance(actions, str) or not all(isinstance(x, str) and x.strip() for x in (task_id, goal)):
            raise ValueError("invalid task binding")
        self.engine = engine
        self.task_id = task_id
        self.goal = goal
        self.actions = frozenset(actions)
        if any(not isinstance(a, str) or not a.strip() for a in self.actions):
            raise ValueError("invalid action allowlist")

    def dispatch(self, request):
        if not isinstance(request, dict):
            raise InvalidRequest("expected an object")
        op = request.get("op")
        fields = {
            "create": {"dry_run"}, "status": set(), "resume": set(), "verify": set(),
            "actions": {"describe"}, "discover": {"replace_obs"},
            "act": {"action", "params", "expected_state", "expected_attempts"},
        }
        if not isinstance(op, str) or op not in fields or request.keys() - fields[op] - {"op"}:
            raise InvalidRequest("unexpected operation or field")
        for key in ("describe", "dry_run", "replace_obs"):
            if key in request and type(request[key]) is not bool:
                raise InvalidRequest("expected boolean")
        if op == "act":
            action = request.get("action")
            params = request.get("params", {})
            if (not isinstance(action, str) or action not in self.actions or not isinstance(params, dict)
                    or type(params.get("dry_run", False)) is not bool):
                raise InvalidRequest("invalid action or parameters")
            if "expected_state" in request and not isinstance(request["expected_state"], str):
                raise InvalidRequest("invalid state guard")
            if "expected_attempts" in request and type(request["expected_attempts"]) is not int:
                raise InvalidRequest("invalid attempts guard")

        engine, tid = self.engine, self.task_id
        if op == "create":
            # A create preview lists the initial options without probing any hidden reads.
            if request.get("dry_run"):
                engine = copy.copy(engine)
                engine.max_auto_steps = 0
            view = engine.create(self.goal, task_id=tid, dry_run=request.get("dry_run", False))
        else:
            if engine.store.load(tid).goal != self.goal:
                raise InvalidRequest("task binding mismatch")
            if op == "act":
                view = engine.act(tid, action, params, expected_state=request.get("expected_state"),
                                  expected_attempts=request.get("expected_attempts"))
            elif op == "actions":
                view = engine.actions(tid, describe=request.get("describe", False))
            elif op == "discover":
                view = engine.discover(tid, replace_obs=request.get("replace_obs", False))
            else:
                view = {"status": engine.status, "resume": engine.resume, "verify": engine.verify}[op](tid)
        if "acts" in view:
            view["acts"] = [a for a in view["acts"] if (a["id"] if isinstance(a, dict) else a) in self.actions]
        return view

    def serve(self):
        """One JSON value and one bounded read. The host enforces process and I/O deadlines."""
        try:
            data = sys.stdin.buffer.read(65537)
            if len(data) > 65536:
                raise InvalidRequest("request too large")
            view = self.dispatch(_parse(data))
            print(json.dumps(view, allow_nan=False))
            return 0
        except InvalidRequest:
            print('{"err":"INVALID_REQUEST"}')
            return 2
        except Exception:
            # After a handler starts even a local error can mean a lost receipt.
            print('{"err":"RELOAD_AND_RECONCILE"}')
            return 1
