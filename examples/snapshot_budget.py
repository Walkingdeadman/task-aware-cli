"""Show how snapshot history grows for 256 read steps with constant facts.

Only serialized JSON snapshot sizes are counted. The trace, storage overhead
and initial create are excluded. Timestamp lengths may vary slightly.
"""
from pathlib import Path
from tempfile import TemporaryDirectory

from task_aware import ActionSpec, TaskEngine, TaskStore, TransitionResult, compact_json
from task_aware.core import utf8_bytes


def measure(limit):
    with TemporaryDirectory() as root:
        engine = TaskEngine(
            TaskStore(root), "next",
            lambda t: [ActionSpec("read", "", lambda s, p: TransitionResult("next"), side_effect="read")],
            lambda t: (False, "", {}), auto_advance=False, history_limit=limit,
        )
        engine.create("read pages", task_id="T-fixed")
        path = next(Path(root).glob("t-*.json"))
        cumulative = 0
        samples = []
        for step in range(1, 257):
            view = engine.act("T-fixed", "read")
            size = path.stat().st_size
            cumulative += size
            if step in (16, 64, 256):
                samples.append({"steps": step, "response_bytes": utf8_bytes(view),
                                "snapshot_bytes": size, "cumulative_snapshot_bytes": cumulative})
        return {"history_limit": limit, "samples": samples}


if __name__ == "__main__":
    for limit in (None, 8):
        print(compact_json(measure(limit)))
