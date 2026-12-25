"""The compact current-state tool and text sorting. No network."""
from __future__ import annotations

import asyncio
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

from agent import Agent
from home_overview import OverviewUnavailable, read_current_state
from receipt_compute import compute

DEVICES = [
    {"id": "1", "label": "Hall Light", "currentStates": {"switch": "on"}},
    {"id": "2", "label": "Kitchen Light", "currentStates": {"switch": "off"}},
    {"id": "3", "label": "Balcony Door", "currentStates": {"contact": "open"}},
]
READINGS = [
    {"id": "4", "label": "Dryer Plug", "room": "Utility",
     "currentStates": {"switch": "on", "power": "0"}},
    {"id": "5", "label": "Washer Plug", "currentStates": {"switch": "on", "power": "41.5"}},
    {"id": "6", "label": "Study TRV", "name": "Valve", "room": "Study",
     "currentStates": {"temperature": "-1.5", "heatingSetpoint": "16",
                       "thermostatMode": "heat"}},
]


class FakeMCP:
    def __init__(self, devices=DEVICES):
        self.calls = []
        self.devices = devices

    async def list_tools(self, refresh=False):
        return [{"name": "hub_list_devices",
                 "inputSchema": {"type": "object", "properties": {}}}]

    async def call(self, name, args):
        self.calls.append(name)
        return {"content": [{"type": "text", "text": json.dumps(
            {"devices": self.devices, "total": len(self.devices)})}]}


class CurrentStateTests(unittest.TestCase):
    def test_returns_only_the_requested_matching_devices(self):
        result = asyncio.run(read_current_state(FakeMCP(), {"metrics": ["lights_on"]}))
        self.assertEqual(list(result["metrics"]), ["lights_on"])
        self.assertEqual([m["name"] for m in result["metrics"]["lights_on"]["members"]],
                         ["Hall Light"])
        self.assertNotIn("Kitchen Light", json.dumps(result))

    def test_temperatures_and_power_draw(self):
        mcp = FakeMCP(READINGS)
        result = asyncio.run(read_current_state(
            mcp, {"metrics": ["temperatures", "power_draw", "other_switches_on"]}))
        metrics = result["metrics"]
        [valve] = metrics["temperatures"]["members"]
        self.assertEqual((valve["temperature"], valve["room"], valve["heatingSetpoint"]),
                         (-1.5, "Study", "16"))
        self.assertEqual(metrics["power_draw"]["devices_with_state"], 2)
        self.assertEqual([(m["name"], m["power_w"]) for m in metrics["power_draw"]["members"]],
                         [("Washer Plug", 41.5)])
        self.assertEqual({m["name"]: m["power_w"]
                          for m in metrics["other_switches_on"]["members"]},
                         {"Dryer Plug": 0.0, "Washer Plug": 41.5})
        self.assertEqual(mcp.calls, ["hub_list_devices"])

    def test_finds_devices_by_name_with_their_readings(self):
        result = asyncio.run(read_current_state(
            FakeMCP(READINGS), {"name_contains": "PLUG"}))
        self.assertNotIn("metrics", result)
        matches = result["name_matches"]
        self.assertEqual([m["name"] for m in matches["members"]], ["Dryer Plug", "Washer Plug"])
        self.assertEqual(matches["members"][0]["states"], {"switch": "on", "power": "0"})
        by_native_name = asyncio.run(read_current_state(
            FakeMCP(READINGS), {"name_contains": "valve"}))
        self.assertEqual(by_native_name["name_matches"]["count"], 1)

    def test_bad_arguments_read_nothing(self):
        mcp = FakeMCP()
        for bad in ({}, {"metrics": []}, {"metrics": ["all"]},
                    {"metrics": ["lights_on"], "x": 1}, {"name_contains": " "},
                    {"name_contains": 5}, {"metrics": [], "name_contains": "plug"}):
            with self.subTest(args=bad), self.assertRaises(OverviewUnavailable):
                asyncio.run(read_current_state(mcp, bad))
        self.assertEqual(mcp.calls, [])

    def test_agent_answers_from_one_state_call_in_both_loop_profiles(self):
        for profile in ("plain", "full"):
            with self.subTest(profile=profile):
                agent = Agent("http://model.invalid", "m", "", 30)
                replies = [
                    {"content": "", "tool_calls": [{"function": {
                        "name": "homebrain_current_state",
                        "arguments": {"metrics": ["lights_on"]}}}]},
                    {"content": "Hall Light is on.", "tool_calls": []},
                ]
                offered = []

                async def model_round(messages, tools, remaining):
                    offered.append([t["function"]["name"] for t in tools])
                    return replies.pop(0) if replies else {"content": "Hall Light is on."}

                agent.round = model_round
                mcp = FakeMCP()
                result = asyncio.run(agent.answer(
                    "Which lights are on now?", [], mcp, 60, loop_profile=profile))
                asyncio.run(agent.close())
                self.assertIn("homebrain_current_state", offered[0])
                call = result["tool_calls"][0]
                self.assertEqual((call["success"], call["result_kind"]),
                                 (True, "local_state_read"))
                self.assertIn("Hall Light", result["answer"])
                progress = result["current_read_source_progress"]
                self.assertEqual((progress["read_attempts"],
                                  progress["successful_read_receipts"]), (1, 1))
                self.assertEqual(result["current_state_source_status"],
                                 "read_only_receipt_present")

    def test_sort_orders_text_labels(self):
        receipts = [{"name": "hub_list_devices", "success": True, "arguments": {},
                     "result_kind": "tool_result",
                     "response": json.dumps({"devices": [
                         {"label": "porch light"}, {"label": "Attic Light"}]})}]
        out = compute(receipts, {"operation": "sort", "field": "label"})
        self.assertEqual([r["label"] for r in out["rows"]], ["Attic Light", "porch light"])
        self.assertEqual(out["rows_not_sortable"], 0)


if __name__ == "__main__":
    unittest.main()
