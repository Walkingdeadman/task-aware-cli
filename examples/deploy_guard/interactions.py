"""Compare the same decision descriptions and verification calls, grouped or separate."""
from tempfile import TemporaryDirectory

from task_aware import TaskStore, compact_json
from task_aware.agent import agent_response
from task_aware.core import utf8_bytes
from .benchmark import expected_outcome
from .scenarios import SCENARIOS
from .task_cli import build_engine


def measure(grouped):
    output = []
    results = {}
    with TemporaryDirectory() as root:
        store = TaskStore(root)
        engine = build_engine(store)
        for i, scenario in enumerate(SCENARIOS):
            tid = f"T-{i:08d}"
            step = engine.create("Deploy " + scenario["name"], scenario, tid)
            for _ in range(10):
                if grouped:
                    view = agent_response(engine, step)
                else:
                    output.append(step)
                    view = engine.verify(tid) if step["ok"] else engine.actions(tid, describe=True)
                output.append(view)
                if step["ok"] or not view["acts"]:
                    break
                # Scripted decisions only, on the offline simulator.
                action = {"port_conflict": "stop_stale", "config_missing": "sync_config",
                          "unhealthy_crash": "rollback"}[step["st"]]
                if not any(a["id"] == action for a in view["acts"]):
                    raise RuntimeError("required decision missing")
                step = engine.act(tid, action)
            results[scenario["name"]] = bool(view["gv"] and expected_outcome(scenario, store.load(tid).scenario))
        calls = sum(event["op"] in ("create", "resp", "actions", "verify") for event in store.read_trace())
    return dict(grouped=grouped, engine_calls=calls, responses=len(output),
                output_bytes=sum(map(utf8_bytes, output)), results=results)


if __name__ == "__main__":
    reports = [measure(False), measure(True)]
    print(compact_json(reports))
    raise SystemExit(int(not all(all(r["results"].values()) for r in reports)))
