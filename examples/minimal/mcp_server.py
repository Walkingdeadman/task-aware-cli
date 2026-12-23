"""Start only for an existing local export. Keep stdout reserved for MCP."""
import argparse
from pathlib import Path

from task_aware.mcp import make_server
from .runner import bind


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    args = parser.parse_args()
    if not (args.root / "tasks.sqlite3").is_file():
        parser.error("initialize the example using the runner first")
    runner = bind(args.root)
    if not runner.engine.store.exists(runner.task_id):
        parser.error("missing export")
    make_server(runner).run(transport="stdio")


if __name__ == "__main__":
    main()
