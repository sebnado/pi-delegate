"""Exercise a real stdio MCP session with a pending worker and no GPU."""

import asyncio
import json
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

from filelock import FileLock
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class Responsiveness(unittest.IsolatedAsyncioTestCase):
    async def test_long_poll_does_not_block_other_requests(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("client.py", "local_agent.py", "transport.py", "rpc_loop.py"):
                shutil.copyfile(Path(__file__).with_name(name), root / name)
            (root / "client.json").write_text('{"mode":"local","endpoints":[]}')
            job = "123456789abc"
            path = root / "jobs" / "test" / job
            path.mkdir(parents=True)
            (path / "meta").write_text(
                json.dumps(dict(repo=tmp, project="test", model="iq4"))
            )
            (path / "state").write_text('"running"')
            params = StdioServerParameters(
                command=sys.executable, args=[str(root / "client.py")]
            )
            with FileLock(str(path / "live.lock")):
                async with stdio_client(params) as (reader, writer):
                    async with ClientSession(reader, writer) as s:
                        await s.initialize()
                        await s.call_tool("pi_list", {})
                        poll = asyncio.create_task(
                            s.call_tool("pi_inspect", dict(job=job, wait=4))
                        )
                        await asyncio.sleep(0.3)
                        start = time.monotonic()
                        _, listing = await asyncio.gather(
                            s.send_ping(), s.call_tool("pi_list", {})
                        )
                        delay = time.monotonic() - start
                        (path / "events").write_text('[0,"report","finished"]\n')
                        result = await poll
            self.assertFalse(listing.model_dump(by_alias=True)["isError"])
            self.assertLess(delay, 2, f"Ping and list blocked for {delay:.2f}s")
            self.assertFalse(result.model_dump(by_alias=True)["isError"])
            self.assertIn("finished", result.content[0].text)
