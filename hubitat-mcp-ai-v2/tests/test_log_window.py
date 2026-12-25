"""Log line counts around a window. No network."""
from __future__ import annotations

import asyncio
import json
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

from agent import Agent
from log_window import MAX_PAGES, LogWindowUnavailable, read_log_health, read_log_window
from source_progress import current_source_progress

NOW = datetime(2026, 1, 1, 13, 0)
ARGS = {"start": "2026-01-01 12:00", "end": "2026-01-01 12:05"}


def row(clock, ident, name, text, level="INFO"):
    return {"name": name, "level": level, "type": "dev",
            "message": f"dev|{ident}|{name}|{text}", "time": f"2026-01-01 {clock}.000"}


ROWS = [
    row("11:57:00", 1, "Valve", "Refresh", "DEBUG"),
    row("12:01:00", 1, "Valve", "Refresh", "DEBUG"),
    row("12:01:01", 1, "Valve", "Sending"),
    row("12:02:00", 2, "Watchdog", "Sent notice"),
    row("12:07:00", 1, "Valve", "Refresh", "DEBUG"),
]


class FakeMCP:
    def __init__(self, rows=ROWS, endless=False, step=2):
        self.rows, self.endless, self.step, self.calls = rows, endless, step, []

    async def list_tools(self, refresh=False):
        return [{"name": "hub_read_diagnostics", "inputSchema": {
            "type": "object", "properties": {
                "tool": {"type": "string", "enum": ["hub_get_logs"]},
                "args": {"type": "object"}}}}]

    async def call(self, name, args):
        self.calls.append(args)
        query = args["args"]
        matched = [r for r in self.rows
                   if query["since"] < r["time"][:19] <= query["until"]
                   and query.get("level") in (None, r["level"].lower())]
        # As on the hub: 100 rows in total unless limit is 0.
        if query.get("limit", 100):
            matched_rows = matched[:query.get("limit", 100)]
        else:
            matched_rows = matched
        offset = int(query["cursor"] or 0)
        page = matched_rows[offset:offset + self.step]
        if self.endless:
            page = self.rows[:2]
        body = {"matched": 9999 if self.endless else len(matched), "entries": page}
        if self.endless or offset + self.step < len(matched_rows):
            body["nextCursor"] = str(offset + self.step)
        return {"content": [{"type": "text", "text": json.dumps(body)}]}


class NotifyingMCP(FakeMCP):
    def __init__(self, events, filtered=True):
        super().__init__()
        self.events, self.filtered, self.device_calls = events, filtered, []

    async def list_tools(self, refresh=False):
        return await super().list_tools() + [{"name": "hub_read_devices", "inputSchema": {
            "type": "object", "properties": {
                "tool": {"type": "string",
                         "enum": ["hub_list_devices", "hub_list_device_events"]},
                "args": {"type": "object"}}}}]

    async def call(self, name, args):
        if name != "hub_read_devices":
            return await super().call(name, args)
        self.device_calls.append(args)
        if args["tool"] == "hub_list_devices":
            body = {"devices": [{"id": "9", "label": "Push"}]}
            if self.filtered:
                body["capabilityFilter"] = "Notification"
        else:
            body = {"events": self.events}
        return {"content": [{"type": "text", "text": json.dumps(body)}]}


def read(mcp, args=ARGS, now=NOW):
    return asyncio.run(read_log_window(mcp, args, "Europe/London", now=now))


class LogWindowTests(unittest.TestCase):
    def test_counts_each_source_in_the_window_and_either_side(self):
        result = read(FakeMCP())
        self.assertEqual([result["windows"][k]["lines"] for k in ("before", "window", "after")],
                         [1, 3, 1])
        valve = result["sources"][0]
        self.assertEqual((valve["source"], valve["before"], valve["window"], valve["after"],
                          valve["debug_or_trace_in_window"]), ("Valve", 1, 2, 1, 1))
        self.assertEqual(valve["first_rows_in_window"][0]["message"], "Refresh")
        self.assertEqual(result["only_in_window"], [])
        self.assertTrue(all(w["all_rows_read"] for w in result["windows"].values()))

    def test_reads_past_the_hubs_default_row_cap(self):
        rows = [row(f"12:0{n // 60}:{n % 60:02d}", 1, "Valve", "Refresh") for n in range(1, 151)]
        result = read(FakeMCP(rows, step=100))
        self.assertEqual(result["windows"]["window"]["lines"], 150)
        self.assertTrue(result["windows"]["window"]["all_rows_read"])

    def test_partial_and_unelapsed_windows_are_marked(self):
        mcp = FakeMCP(endless=True)
        result = read(mcp, now=datetime(2026, 1, 1, 12, 3))
        self.assertFalse(result["windows"]["window"]["all_rows_read"])
        self.assertFalse(result["windows"]["window"]["time_fully_elapsed"])
        self.assertEqual(result["windows"]["after"]["lines"], 0)
        self.assertEqual(len(mcp.calls), 2 * MAX_PAGES)

    def test_a_bare_clock_time_means_its_latest_occurrence(self):
        args = {"start": "12:00", "end": "12:05"}
        self.assertEqual(read(FakeMCP(), args)["windows"]["window"]["lines"], 3)
        early = read(FakeMCP(), args, now=datetime(2026, 1, 2, 9, 0))
        self.assertEqual(early["windows"]["window"]["after"], "2026-01-01 12:00:00")

    def test_an_empty_period_is_an_error_not_zeros(self):
        with self.assertRaisesRegex(LogWindowUnavailable, "now 2026-01-01 13:00:00"):
            read(FakeMCP(), {"start": "2025-02-17 00:30", "end": "2025-02-17 00:45"})

    def test_bad_or_future_times_read_nothing(self):
        mcp = FakeMCP()
        for args in ({}, {"start": "12:00", "end": "2026-01-01 12:05"},
                     {"start": "2026-01-01 12:05", "end": "2026-01-01 12:00"},
                     {"start": "2026-01-01 12:00", "end": "2026-01-01 13:00"},
                     {"start": "2026-01-01 13:36", "end": "2026-01-01 13:38"}):
            with self.subTest(args=args), self.assertRaises(LogWindowUnavailable):
                read(mcp, args)
        self.assertEqual(mcp.calls, [])

    def test_lists_notifications_over_all_three_windows(self):
        mcp = NotifyingMCP([{
            "date": "2026-01-01T12:07:02.170+0000", "value": "Alert:\nHigh traffic.",
            "producedBy": {"name": "Watchdog <span style='x'>idle</span>"}}])
        found = read(mcp)["notifications"]
        self.assertEqual(found["sent"], [{
            "time": "2026-01-01 12:07:02", "to": "Push", "sent_by": "Watchdog idle",
            "text": "Alert: High traffic."}])
        self.assertTrue(found["checked"] and found["all_read"])
        query = mcp.device_calls[1]["args"]
        self.assertEqual((query["since"], query["until"]),
                         ("2026-01-01T11:55:00+00:00", "2026-01-01T12:10:00+00:00"))

    def test_unreadable_notifications_keep_the_counts(self):
        for mcp in (FakeMCP(), NotifyingMCP([], filtered=False)):
            result = read(mcp)
            self.assertFalse(result["notifications"]["checked"])
            self.assertEqual(result["windows"]["window"]["lines"], 3)

    def test_health_groups_errors_and_warnings_with_their_times(self):
        rows = [row("08:00:00", 3, "Pinger", "Stale: A (4.1h), B (5.0h)", "WARN"),
                row("09:00:00", 3, "Pinger", "Stale: B (6.0h)", "WARN"),
                row("10:00:00", 3, "Pinger", "Stale: B (7.0h)", "WARN"),
                row("07:00:00", 4, "Bridge", "Timed out", "ERROR"),
                row("11:00:00", 1, "Valve", "Refresh", "DEBUG")]
        mcp = FakeMCP(rows)
        result = asyncio.run(read_log_health(mcp, {}, "Europe/London", now=NOW))
        self.assertEqual([call["args"]["level"] for call in mcp.calls], ["error", "warn", "warn"])
        self.assertEqual([(e["level"], e["source"], e["count"]) for e in result["sources"]],
                         [("error", "Bridge", 1), ("warn", "Pinger", 3)])
        latest, older = result["sources"][1]["messages"]
        self.assertEqual((latest["count"], latest["latest_message"], older["last"]),
                         (2, "Stale: B (7.0h)", "2026-01-01 08:00:00"))
        self.assertTrue(result["levels_read"]["warn"]["all_rows_read"])
        for bad in ({"hours": 0}, {"hours": "24"}, {"days": 1}):
            with self.subTest(args=bad), self.assertRaises(LogWindowUnavailable):
                asyncio.run(read_log_health(mcp, bad, "Europe/London", now=NOW))

    def test_a_read_through_a_manage_gateway_counts_as_a_read(self):
        def receipt(leaf):
            return {"name": "hub_manage_logs", "arguments": {"tool": leaf, "args": {}},
                    "success": True, "result_kind": "tool_result", "response": "{}"}
        progress = current_source_progress(
            [receipt("hub_get_logs"), receipt("hub_clear_logs")])
        self.assertEqual((progress["read_attempts"], progress["successful_read_receipts"]),
                         (1, 1))

    def test_agent_offers_and_records_the_read(self):
        agent = Agent("http://model.invalid", "m", "", 30)
        replies = [{"content": "", "tool_calls": [{"function": {
            "name": "homebrain_log_window",
            "arguments": {"start": "2026-01-01 12:00", "end": "2026-01-01 12:05"}}}]}]
        offered = []

        async def model_round(messages, tools, remaining):
            offered.append([t["function"]["name"] for t in tools])
            return replies.pop(0) if replies else {"content": "Valve wrote 2 lines."}

        agent.round = model_round
        result = asyncio.run(agent.answer(
            "Why was it busy at noon?", [], FakeMCP(), 60, loop_profile="plain"))
        asyncio.run(agent.close())
        self.assertIn("homebrain_log_window", offered[0])
        self.assertIn("homebrain_log_health", offered[0])
        call = result["tool_calls"][0]
        self.assertEqual((call["success"], call["result_kind"]), (True, "local_log_read"))
        progress = result["current_read_source_progress"]
        self.assertEqual(progress["successful_read_receipts"], 1)


if __name__ == "__main__":
    unittest.main()
