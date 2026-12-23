"""One fresh, host-owned directory per export. No client-supplied paths or commands."""
import argparse
from pathlib import Path

from task_aware.runner import Runner
from task_aware.sqlite_store import SQLiteStore
from .export_job import build_engine


def bind(root):
    store = SQLiteStore(root / "tasks.sqlite3")
    if not store.exists("export") and (any(root.glob("t-*.json")) or
                                       any((root / p).exists() for p in ("accepted.log", "export.txt", "delivery.id"))):
        raise ValueError("use a fresh dedicated directory or reconcile existing evidence")
    return Runner(build_engine(root, store), task_id="export", goal="report", actions=("send",))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    args = parser.parse_args()
    try:
        runner = bind(args.root)
    except Exception:
        print('{"err":"CHECK_STORE"}')
        return 1
    return runner.serve()


if __name__ == "__main__":
    raise SystemExit(main())
