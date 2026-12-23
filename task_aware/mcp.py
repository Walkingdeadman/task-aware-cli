"""Optional stdio tools for a single bound Runner. Keep the SDK out of core imports."""


def observe(runner, op):
    """Project only public action IDs and booleans, without claims about fresh verification."""
    if op not in ("status", "actions"):
        raise ValueError("unknown observation")
    try:
        view = runner.dispatch({"op": op})
        if op == "actions":
            return {"acts": [name for name in view["acts"] if name in runner.actions]}
        result = {key: view.get(key) is True for key in ("ed", "gv", "fail", "closed", "verify_required")}
        result.update(pending="pending" in view, accepted="accepted" in view)
        return result
    except Exception:
        return {"err": "OBSERVATION_UNAVAILABLE"}


def make_server(runner):
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations

    server = FastMCP("task-aware-observer")
    hints = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)

    @server.tool(annotations=hints)
    def task_status() -> dict[str, object]:
        """Read stored delivery and verification flags for the bound task. No fresh probe."""
        return observe(runner, "status")

    @server.tool(annotations=hints)
    def task_actions() -> dict[str, object]:
        """List currently available public action IDs. Execution requires a separate host."""
        return observe(runner, "actions")

    return server
