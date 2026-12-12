"""Unit tests for ToolExecutor and GeminiAgentRunner."""

import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock

from agent.tools import ToolExecutor


class TestToolExecutor(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmp.name)
        self.sent: list[tuple[str, str, int | None]] = []

        async def fake_send(target: str, text: str, reply_to: int | None = None):
            self.sent.append((target, text, reply_to))
            return {"ok": True, "target": target, "message_id": 42}

        async def fake_read(target: str, limit: int = 10):
            return {"target": target, "messages": [{"id": 1, "text": "hello"}]}

        self.executor = ToolExecutor(self.workspace, fake_send, fake_read)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_write_list_read_and_escape_guard(self) -> None:
        res_w = asyncio.run(self.executor.execute("write_file", {"path": "data/test.txt", "content": "abc123"}))
        self.assertEqual(res_w["bytes_written"], 6)

        res_l = asyncio.run(self.executor.execute("list_files", {}))
        self.assertIn("data/test.txt", res_l["files"])

        res_r = asyncio.run(self.executor.execute("read_file", {"path": "data/test.txt"}))
        self.assertEqual(res_r["content"], "abc123")

        res_esc = asyncio.run(self.executor.execute("read_file", {"path": "../secret.txt"}))
        self.assertIn("error", res_esc)

    def test_run_python(self) -> None:
        res = asyncio.run(self.executor.execute("run_python", {"code": "print(6 * 7)"}))
        self.assertEqual(res["exit_code"], 0)
        self.assertEqual(res["stdout"].strip(), "42")

    def test_telegram_callbacks(self) -> None:
        res_s = asyncio.run(
            self.executor.execute("send_telegram_message", {"target": "bot", "text": "answer is 42"})
        )
        self.assertTrue(res_s["ok"])
        self.assertEqual(self.sent, [("bot", "answer is 42", None)])

        res_r = asyncio.run(self.executor.execute("read_telegram_messages", {"target": "p2_group", "limit": 5}))
        self.assertEqual(res_r["target"], "p2_group")
        self.assertEqual(len(res_r["messages"]), 1)


if __name__ == "__main__":
    unittest.main()
