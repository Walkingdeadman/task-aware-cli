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
            for field in ("ed", "gv", "ok"):
                if field in expect and type(expect[field]) is not bool:
                    raise ValueError("expected verdicts must be booleans")
            for key, value in files.items():
                if (not key or key in (".", "..") or any(c in key for c in "/\\:\x00")
                        or (value is not None and not isinstance(value, str))):
                    raise ValueError("use simple evidence filenames with text or null")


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
    if step.get("expect"):
        try:
            view = json.loads(p.stdout.decode("utf-8"))
        except (ValueError, UnicodeError):
            return {**result, "error": "INVALID_JSON"}
        if not isinstance(view, dict):
            return {**result, "error": "INVALID_VIEW"}
        if profile and not conformance.valid_view(view, profile):
            return {**result, "error": "INVALID_CONTRACT"}
        if profile == "recovery" and context is not None and "pending" in view:
            if context.setdefault("pin", view["pin"]) != view["pin"]:
                return {**result, "error": "CHANGED_INTENT"}
        # A JSON number such as 1 must not pass as a boolean true.
        for key, expected in step["expect"].items():
            if key not in view or json.dumps(view[key], sort_keys=True) != json.dumps(expected, sort_keys=True):
                return {**result, "error": "MISMATCH", "field": key}
    for name, expected in step.get("files", {}).items():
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
