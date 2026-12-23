"""Run the same v1 fixtures on real executables, with bounded builds."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from task_aware.conformance import cases
from task_aware.evaluate import evaluate


def check(profile, command):
    report = evaluate(cases(profile), command, profile=profile)
    if report["passed"] != report["total"]:
        raise SystemExit(json.dumps(report))
    print(profile, Path(command[-1]).name, report["passed"], "passed")


def main():
    with tempfile.TemporaryDirectory() as folder:
        target = Path(folder)
        suffix = ".exe" if sys.platform == "win32" else ""
        go = target / ("inspect-go" + suffix)
        subprocess.run(["go", "build", "-o", str(go), "examples/ports/go/main.go"],
                       check=True, timeout=120)
        subprocess.run(["cargo", "build", "--locked", "--manifest-path",
                        "examples/ports/rust/Cargo.toml", "--target-dir", folder],
                       check=True, timeout=180)
        for command in ([sys.executable, "-m", "examples.minimal.inspect_job"],
                        ["node", "examples/minimal/inspect_job.mjs"],
                        [str(go)], [str(target / "debug" / ("inspect-job" + suffix))]):
            check("read", command)
        check("recovery", [sys.executable, "-m", "examples.minimal.export_job"])
        check("recovery", ["node", "examples/ports/export_job.mjs"])


if __name__ == "__main__":
    main()
