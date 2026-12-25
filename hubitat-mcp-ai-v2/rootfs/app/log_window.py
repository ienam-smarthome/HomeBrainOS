"""Code-computed hub log line counts for a window and the windows either side.

Read only, no model invocation. Log lines are not radio traffic: the counts say
how much each source wrote to the hub log, compared with its own neighbours.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from mcp import MCPClient

TOOL_NAME = "homebrain_log_window"
MAX_WINDOW = timedelta(minutes=30)
PAGE_SIZE = 100
MAX_PAGES = 6
MAX_SOURCES = 20
MAX_ONLY_IN_WINDOW = 8
SAMPLED_SOURCES = 3
SAMPLE_ROWS = 3
_TIME_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M")
_OUT = "%Y-%m-%d %H:%M:%S"

TOOL_DEFINITION = {
    "type": "function",
    "function": {
        "name": TOOL_NAME,
        "description": (
            "Count hub log lines per device and app for a time window AND the "
            "equal-length windows just before and after it, computed by code. Call "
            "this FIRST for how busy, noisy or active the hub, a mesh or a device "
            "was around a time, or whether that was unusual, instead of reading raw "
            "log rows. A source with similar counts before and after is routine. "
            "If no date was given, pass HH:MM only and never guess a date. "
            "Counts are log lines, not radio messages or traffic. Give start and "
            "end as hub local time; for a single time use a few minutes around it."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "start": {"type": "string", "description": (
                    "HH:MM (the most recent one) or YYYY-MM-DD HH:MM, hub local time.")},
                "end": {"type": "string", "description": "Same form, at most 30 minutes after start."},
            },
            "required": ["start", "end"],
            "additionalProperties": False,
        },
    },
}


class LogWindowUnavailable(ValueError):
    pass


def _span(first, last, now):
    """start and end as datetimes; a bare clock time means its latest occurrence."""
    values = [str(first).strip(), str(last).strip()]
    for pattern in _TIME_FORMATS:
        try:
            return tuple(datetime.strptime(value, pattern) for value in values)
        except ValueError:
            continue
    try:
        clocks = [datetime.strptime(value, "%H:%M").time() for value in values]
    except ValueError:
        raise LogWindowUnavailable(
            "start and end must both be HH:MM, or both YYYY-MM-DD HH:MM, "
            "in hub local time") from None
    start, end = (datetime.combine(now.date(), clock) for clock in clocks)
    if end <= start:
        end += timedelta(days=1)
    if start >= now:
        start, end = start - timedelta(days=1), end - timedelta(days=1)
    return start, end


async def _log_route(mcp: MCPClient):
    """The advertised read-only log tool, direct or behind its read gateway."""
    by_name = {item["name"]: item for item in await mcp.list_tools()
               if isinstance(item, dict) and isinstance(item.get("name"), str)}
    if "hub_get_logs" in by_name:
        return lambda args: mcp.call("hub_get_logs", args)
    schema = (by_name.get("hub_read_diagnostics") or {}).get("inputSchema") or {}
    props = schema.get("properties") or {}
    if "hub_get_logs" in ((props.get("tool") or {}).get("enum") or []) and "args" in props:
        return lambda args: mcp.call("hub_read_diagnostics",
                                     {"tool": "hub_get_logs", "args": args})
    raise LogWindowUnavailable("Connected MCP catalog does not advertise a safe log read")


def _page(response):
    if isinstance(response, dict) and not response.get("isError"):
        for block in response.get("content") or []:
            try:
                body = json.loads(block.get("text", ""))
            except (AttributeError, TypeError, ValueError):
                continue
            if isinstance(body, dict) and isinstance(body.get("entries"), list):
                return body
    raise LogWindowUnavailable("The hub log read did not succeed")


async def _rows(read, since, until):
    """All rows after since and up to until, or a marked partial newest part."""
    rows, cursor = [], ""
    for _ in range(MAX_PAGES):
        body = _page(await read({
            "mode": "past", "since": since.strftime(_OUT), "until": until.strftime(_OUT),
            # Without limit 0 the hub caps the whole result at 100 rows.
            "limit": 0, "cursor": cursor, "pageSize": PAGE_SIZE}))
        rows.extend(row for row in body["entries"] if isinstance(row, dict))
        cursor = body.get("nextCursor")
        if not cursor or not body["entries"]:
            matched = body.get("matched")
            return rows, not (type(matched) is int and matched > len(rows))
    return rows, False


def _source(row):
    """(type, id, name) and the message without its "type|id|name|" prefix."""
    message = str(row.get("message", ""))
    parts = message.split("|", 3)
    ident = parts[1] if len(parts) == 4 and parts[1].isdigit() else ""
    text = parts[3] if ident else message
    name = " ".join(str(row.get("name", "")).split())[:100] or "Unnamed source"
    return (str(row.get("type", ""))[:10], ident, name), text


def summarize(windows):
    """windows: {"before"|"window"|"after": (rows, complete)}."""
    counts, debug, samples = {}, {}, {}
    for label, (rows, _complete) in windows.items():
        for row in rows:
            key, text = _source(row)
            counts.setdefault(key, {"before": 0, "window": 0, "after": 0})[label] += 1
            if label == "window":
                if str(row.get("level", "")).lower() in ("debug", "trace"):
                    debug[key] = debug.get(key, 0) + 1
                samples.setdefault(key, []).append(
                    (str(row.get("time", "")), str(row.get("level", "")), text[:160]))

    def described(key, rows=0):
        kind, ident, name = key
        out = {"source": name, "type": kind, **counts[key]}
        if ident:
            out["id"] = ident
        if debug.get(key):
            out["debug_or_trace_in_window"] = debug[key]
        if rows:
            out["first_rows_in_window"] = [
                {"time": time, "level": level, "message": text}
                for time, level, text in sorted(samples.get(key, []))[:rows]]
        return out

    busiest = sorted((key for key in counts if counts[key]["window"]),
                     key=lambda key: (-counts[key]["window"], key[2].casefold()))
    listed = busiest[:MAX_SOURCES]
    only_here = [key for key in busiest
                 if not counts[key]["before"] and not counts[key]["after"]
                 and key not in busiest[:SAMPLED_SOURCES]]
    return {
        "sources": [described(key, SAMPLE_ROWS if index < SAMPLED_SOURCES else 0)
                    for index, key in enumerate(listed)],
        "sources_in_window": len(busiest),
        "sources_omitted": len(busiest) - len(listed),
        "only_in_window": [described(key, 1) for key in only_here[:MAX_ONLY_IN_WINDOW]],
        "only_in_window_omitted": max(0, len(only_here) - MAX_ONLY_IN_WINDOW),
    }


async def read_log_window(mcp: MCPClient, args: dict, timezone_name: str,
                          *, now: datetime | None = None) -> dict:
    if not isinstance(args, dict) or set(args) != {"start", "end"}:
        raise LogWindowUnavailable("give exactly start and end")
    if now is None:
        now = datetime.now(ZoneInfo(timezone_name)).replace(tzinfo=None)
    start, end = _span(args["start"], args["end"], now)
    if not timedelta(0) < end - start <= MAX_WINDOW:
        raise LogWindowUnavailable("end must be after start by at most 30 minutes")
    if start >= now:
        raise LogWindowUnavailable(
            "start is in the future; hub local time is now " + now.strftime(_OUT))
    length = end - start
    read = await _log_route(mcp)
    spans = {"before": (start - length, start), "window": (start, end),
             "after": (end, end + length)}
    windows, described = {}, {}
    for label, (since, until) in spans.items():
        rows, complete = ([], True) if since >= now else await _rows(read, since, until)
        windows[label] = (rows, complete)
        described[label] = {
            "after": since.strftime(_OUT), "up_to": until.strftime(_OUT),
            "lines": len(rows), "all_rows_read": complete,
            "time_fully_elapsed": until <= now,
        }
    if not any(rows for rows, _complete in windows.values()):
        # Zeros would read as "nothing happened"; usually the date is wrong.
        raise LogWindowUnavailable(
            f"the hub log has no lines from {spans['before'][0].strftime(_OUT)} to "
            f"{spans['after'][1].strftime(_OUT)}; this is not evidence of no activity. "
            f"Check the date: hub local time is now {now.strftime(_OUT)}")
    return {
        "source": "native Hubitat past log, counted by the add-on",
        "hub_timezone": timezone_name,
        "windows": described,
        **summarize(windows),
        "note": (
            "Log lines, not radio messages or traffic: debug logging writes many lines "
            "per event and silent devices do not appear. Radio traffic is not measured "
            "here: similar counts do not show it was normal, so say it was not "
            "measured rather than high or normal. Compare each source with its "
            "own before and after counts. A window with all_rows_read false or "
            "time_fully_elapsed false is incomplete. Zero older rows can mean the hub "
            "no longer keeps them."),
    }
