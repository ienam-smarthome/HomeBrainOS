"""Short tool listings: smaller requests, full definitions on demand. No network."""
from __future__ import annotations

import asyncio
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

from agent import Agent, model_tools

LONG = "Change the hub mode. " + "Detailed guidance about modes. " * 80
CATALOG = [
    {"name": "hub_list_devices", "description": LONG,
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "hub_set_mode_manager", "description": LONG,
     "inputSchema": {"type": "object", "required": ["mode"], "properties": {
         "mode": {"type": "string", "description": "Long field help " * 30}}}},
    {"name": "hub_manage_rooms", "description": LONG,
     "inputSchema": {"type": "object", "properties": {
         "tool": {"type": "string", "enum": ["hub_update_room"]},
         "args": {"type": "object"}}}},
]


class FakeMCP:
    def __init__(self):
        self.calls = []

    async def list_tools(self, refresh=False):
        return CATALOG

    async def call(self, name, args):
        self.calls.append(name)
        return {"content": [{"type": "text", "text": json.dumps({"success": True})}]}


def run(listing, replies):
    agent = Agent("http://model.invalid", "m", "", 30)
    agent.tool_listing = listing
    seen = []

    async def model_round(messages, tools, remaining):
        seen.append({t["function"]["name"]: t["function"] for t in tools})
        return replies.pop(0) if replies else {"content": "Done."}

    async def approve(*_args):
        return None

    agent.round = model_round
    mcp = FakeMCP()
    result = asyncio.run(agent.answer("Set the mode to Night", [], mcp, 60,
                                      before_call=approve, loop_profile="plain"))
    asyncio.run(agent.close())
    return result, seen, mcp


def call(name, args):
    return {"content": "", "tool_calls": [{"function": {"name": name, "arguments": args}}]}


class CompactListingTests(unittest.TestCase):
    def test_full_listing_is_the_default_and_unchanged(self):
        result, seen, _ = run("full", [])
        rendered = {t["function"]["name"]: t["function"] for t in model_tools(CATALOG)}
        for name, function in rendered.items():
            self.assertEqual(seen[0][name], function)
        self.assertEqual(result["tool_listing"], "full")

    def test_compact_listing_is_short_but_keeps_names_and_choices(self):
        result, seen, _ = run("compact", [])
        stub = seen[0]["hub_set_mode_manager"]
        self.assertLess(len(json.dumps(stub)), 450)
        self.assertEqual(stub["parameters"]["required"], ["mode"])
        gateway = seen[0]["hub_manage_rooms"]["parameters"]["properties"]["tool"]
        self.assertEqual(gateway["enum"], ["hub_update_room"])
        self.assertIn("Detailed guidance", seen[0]["hub_list_devices"]["description"])
        self.assertEqual(result["tool_listing"], "compact")

    def test_catalog_lookup_loads_the_full_definition(self):
        _, seen, _ = run("compact", [
            call("homebrain_inspect_mcp_catalog", {"name": "hub_update_room"})])
        self.assertIn("Detailed guidance", seen[1]["hub_manage_rooms"]["description"])

    def test_short_listed_write_is_not_sent_until_the_definition_was_listed(self):
        write = call("hub_set_mode_manager", {"mode": "Night"})
        result, seen, mcp = run("compact", [write, write])
        self.assertIn("Detailed guidance", seen[1]["hub_set_mode_manager"]["description"])
        self.assertEqual(mcp.calls, ["hub_set_mode_manager"])
        self.assertEqual([c["success"] for c in result["tool_calls"]], [False, True])


if __name__ == "__main__":
    unittest.main()
