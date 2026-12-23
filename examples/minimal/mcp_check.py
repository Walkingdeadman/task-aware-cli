"""Real MCP client/server round trip with an independent host performing the write."""
import asyncio
from pathlib import Path
import sys
import tempfile
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .runner import bind


class StdioCheck(unittest.TestCase):
    def test_stdio(self):
        asyncio.run(asyncio.wait_for(self.round_trip(), timeout=30))

    async def round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            host = bind(root)
            host.dispatch({"op": "create"})
            store = host.engine.store
            prior = store.load("export")
            prior.facts["raw"] = "CONFIDENTIAL_FIXTURE"
            store.save(prior)
            params = StdioServerParameters(command=sys.executable,
                                           args=["-m", "examples.minimal.mcp_server", "--root", folder])
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as client:
                    await client.initialize()
                    tools = (await client.list_tools()).tools
                    self.assertCountEqual([t.name for t in tools], ["task_status", "task_actions"])
                    self.assertTrue(all(t.annotations.readOnlyHint for t in tools))

                    async def call(name):
                        result = await client.call_tool(name, {})
                        self.assertFalse(result.isError, result)
                        self.assertNotIn("CONFIDENTIAL_FIXTURE", str(result))
                        return result.structuredContent

                    self.assertEqual(await call("task_actions"), {"acts": ["send"]})
                    self.assertFalse((await call("task_status"))["gv"])
                    self.assertTrue((await client.call_tool("act", {"action": "send"})).isError)
                    self.assertEqual(store.load("export").to_dict(), prior.to_dict())
                    self.assertFalse((root / "accepted.log").exists())
                    host.dispatch({"op": "act", "action": "send", "params": {"target": "report"}})
                    self.assertEqual(await call("task_actions"), {"acts": []})
                    submitted = await call("task_status")
                    self.assertTrue(submitted["ed"])
                    self.assertFalse(submitted["gv"])
                    host.dispatch({"op": "verify"})
                    self.assertTrue((await call("task_status"))["gv"])
                    self.assertEqual((root / "accepted.log").read_bytes(), b"report\n")


if __name__ == "__main__":
    unittest.main()
