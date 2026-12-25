"""One retry of a busy model service before any tool has run. No network."""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

import agent as agent_module
from agent import Agent


class FakeMCP:
    async def list_tools(self, refresh=False):
        return []

    async def call(self, name, args):
        raise AssertionError("no tool may run")


def ask(replies):
    agent = Agent("http://model.invalid", "m", "", 30)
    calls = []

    async def model_round(messages, tools, remaining):
        calls.append(remaining)
        reply = replies.pop(0)
        if isinstance(reply, str):
            raise RuntimeError(reply)
        return reply

    agent.round = model_round
    with patch.dict(agent_module.BUSY_RETRY_DELAY, {"429": 0, "503": 0}):
        result = asyncio.run(agent.answer(
            "Turn off the lamp", [], FakeMCP(), 60, loop_profile="plain"))
    asyncio.run(agent.close())
    return result, len(calls)


BUSY = "Gemini model request returned HTTP %d"


class BusyRetryTests(unittest.TestCase):
    def test_a_busy_model_is_asked_once_more(self):
        result, calls = ask([BUSY % 503, {"content": "Done."}])
        self.assertEqual((result["success"], calls), (True, 2))

    def test_still_busy_says_nothing_was_sent(self):
        result, calls = ask([BUSY % 429, BUSY % 429])
        self.assertEqual((result["success"], calls), (False, 2))
        self.assertIn("rate limit", result["answer"])
        self.assertIn("Nothing was run or sent to any device.", result["answer"])

    def test_other_failures_are_not_retried(self):
        result, calls = ask([BUSY % 401])
        self.assertEqual(calls, 1)
        self.assertNotIn("Nothing was run", result["answer"])


if __name__ == "__main__":
    unittest.main()
