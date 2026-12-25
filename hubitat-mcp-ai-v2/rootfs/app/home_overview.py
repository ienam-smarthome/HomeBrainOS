"""V2 compact, explicitly source-scoped native device overview.

One read-only inventory query, no model invocation, no V1 audit/journal,
no device control, no scheduled polling. The overview is a snapshot of
returned attribute states, NOT a whole-house diagnosis or health check.
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone

from mcp import MCPClient, MCPError


class OverviewUnavailable(ValueError):
    pass


TOOL_NAME = "homebrain_current_state"
STATE_METRICS = (
    "lights_on", "other_switches_on", "contact_open", "motion_active",
    "heating_active", "water_wet", "battery_low", "reported_offline",
    "last_activity_over_24h", "temperatures", "power_draw",
)
# Attributes returned for a device found by name or listed by temperature.
_NAMED_STATES = (
    "switch", "power", "level", "contact", "motion", "water", "temperature",
    "humidity", "thermostatMode", "thermostatOperatingState", "heatingSetpoint",
    "battery", "healthStatus",
)
# Every attribute this module reads. The inventory's default row omits some of
# them (healthStatus among them), so they are asked for by name.
_INVENTORY_STATES = _NAMED_STATES + ("operatingState",)
_TEMPERATURE_CONTEXT = ("thermostatMode", "thermostatOperatingState", "heatingSetpoint")
MAX_NAME_MATCHES = 30
MAX_READINGS = 120
TOOL_DEFINITION = {
    "type": "function",
    "function": {
        "name": TOOL_NAME,
        "description": (
            "Compact LIVE read of the whole device inventory, filtered by code. Call "
            "this FIRST for questions about what is currently on, open, active, "
            "heating, wet, offline, quiet or low on battery, for temperatures, and "
            "to find a device by name with its readings; one call is enough. Give "
            "metrics, name_contains, or both. It returns only the matching devices "
            "with ids, plus how many devices report that attribute. Request only "
            "what the question needs: other_switches_on is a long list, for "
            "questions about switches, plugs or everything that is on. temperatures "
            "lists each temperature reading with room and any thermostat mode, "
            "state and setpoint. power_draw lists devices reporting power above "
            "zero; a switch that is on with power_w 0 is not drawing power. It gives "
            "no history or causes, and it is not a device identity read for a "
            "command: read the device before writing."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "metrics": {
                    "type": "array", "minItems": 1, "maxItems": len(STATE_METRICS),
                    "items": {"type": "string", "enum": list(STATE_METRICS)},
                },
                "name_contains": {
                    "type": "string", "minLength": 2, "maxLength": 60,
                    "description": "Part of a device name, any letter case.",
                },
            },
            "additionalProperties": False,
        },
    },
}


async def read_current_state(mcp: MCPClient, args: dict) -> dict:
    """One inventory read, narrowed to the requested metrics and/or name."""
    args = args if isinstance(args, dict) else {}
    wanted = args.get("metrics", [])
    needle = args.get("name_contains", "")
    if (not set(args) <= {"metrics", "name_contains"} or not args
            or not isinstance(wanted, list)
            or ("metrics" in args and not wanted)
            or any(item not in STATE_METRICS for item in wanted)
            or not isinstance(needle, str)
            or ("name_contains" in args and not 2 <= len(needle.strip()) <= 60)):
        raise OverviewUnavailable(
            "give name_contains (2 to 60 characters) and/or metrics listing one or "
            "more of: " + ", ".join(STATE_METRICS))
    inventory = await _read_inventory(mcp)
    snapshot = summarize_device_inventory(inventory)
    devices = [item for item in _body(inventory)["devices"] if isinstance(item, dict)]
    result = {
        "source": snapshot["source"],
        "observed_at_utc": snapshot["observed_at_utc"],
        "returned_devices": snapshot["returned_devices"],
        "inventory_full_coverage_verified": snapshot["inventory_full_coverage_verified"],
    }
    if wanted:
        extra = {"temperatures": _temperatures(devices), "power_draw": _power_draw(devices)}
        metrics = {name: extra.get(name) or snapshot["metrics"][name]
                   for name in dict.fromkeys(wanted)}
        _add_power(metrics, devices)
        result["metrics"] = metrics
    if needle:
        result["name_matches"] = _name_matches(devices, needle.strip())
    result["note"] = (
        "A snapshot of returned attributes. A device without the attribute is "
        "unknown, not off, closed or healthy. A null count means no device "
        "reports that attribute, so it was not measured. Lights are recognised by name, type "
        "or colour capability. Readings are in the hub's own units; power_w is "
        "reported power draw.")
    return result


def _reading(value):
    """A finite signed number from a native attribute, else unknown."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        result = float(value)
    except (ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _room(device):
    value = device.get("room")
    return {"room": " ".join(value.split())[:60]} if isinstance(value, str) and value.strip() else {}


def _device_states(device, keys):
    states = _states(device)
    return {key: states[key] if not isinstance(states[key], str) else states[key][:40]
            for key in keys
            if isinstance(states.get(key), (str, int, float))}


def _listing(members, count, covered, **extra):
    return {"count": count, "devices_with_state": covered, "members": members,
            "members_omitted": count - len(members), **extra}


def _temperatures(devices):
    members = []
    for device in devices:
        value = _reading(_states(device).get("temperature"))
        if value is not None:
            members.append(_member(device, _safe_label(device), temperature=value,
                                   **_room(device),
                                   **_device_states(device, _TEMPERATURE_CONTEXT)))
    members.sort(key=lambda item: (item.get("room", "").casefold(), item["name"].casefold()))
    return _listing(members[:MAX_READINGS], len(members), len(members))


def _power_draw(devices):
    covered, members = 0, []
    for device in devices:
        value = _reading(_states(device).get("power"))
        if value is None:
            continue
        covered += 1
        if value > 0:
            members.append(_member(device, _safe_label(device), power_w=value,
                                   **_room(device),
                                   **_device_states(device, ("switch",))))
    members.sort(key=lambda item: (-item["power_w"], item["name"].casefold()))
    return _listing(members[:MAX_READINGS], len(members), covered)


def _add_power(metrics, devices):
    """Show reported draw beside ON loads, so ON is not mistaken for running."""
    power = {str(device["id"])[:20]: _reading(_states(device).get("power"))
             for device in devices if device.get("id") is not None}
    for key in ("lights_on", "other_switches_on"):
        for item in metrics.get(key, {}).get("members", []):
            value = power.get(item.get("id"))
            if value is not None:
                item["power_w"] = value


def _name_matches(devices, needle):
    wanted = needle.casefold()
    members = [
        _member(device, _safe_label(device), **_room(device),
                states=_device_states(device, _NAMED_STATES))
        for device in devices
        if any(wanted in value.casefold()
               for value in (device.get("label"), device.get("name"))
               if isinstance(value, str))
    ]
    members.sort(key=lambda item: item["name"].casefold())
    return {"searched": needle, "count": len(members),
            "members": members[:MAX_NAME_MATCHES],
            "members_omitted": max(0, len(members) - MAX_NAME_MATCHES)}


def _numeric(value):
    """Accept plain Hubitat numeric battery readings, not arbitrary strings."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (float, int)):
        result = float(value)
    elif isinstance(value, str) and re.fullmatch(r"\s*\d+(?:\.\d+)?\s*%?\s*", value):
        result = float(value.strip().removesuffix("%").strip())
    else:
        return None
    return result if math.isfinite(result) and 0 <= result <= 100 else None


def _states(device):
    source = device.get("currentStates")
    if isinstance(source, dict):
        return source
    if isinstance(source, list):
        values = {}
        for item in source:
            if isinstance(item, dict) and isinstance(item.get("name"), str):
                values[item["name"]] = item.get("value")
        return values
    return {}


def _body(response):
    if not isinstance(response, dict) or response.get("isError"):
        raise OverviewUnavailable("Inventory read did not succeed")
    blocks = response.get("content")
    if not isinstance(blocks, list):
        raise OverviewUnavailable("Inventory response contained no device list")
    for block in blocks:
        if not isinstance(block, dict) or block.get("type") != "text":
            continue
        value = block.get("text", "")
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict) and isinstance(parsed.get("devices"), list):
                return parsed
        except (TypeError, ValueError):
            continue
    raise OverviewUnavailable("Inventory source did not return a usable device list")


def _member(device, label, **extra):
    """A named member plus identifiers an answer might use instead (id, other name field)."""
    other = None
    for key in ("name", "label"):
        value = device.get(key)
        if isinstance(value, str):
            value = " ".join(value.split())[:100]
            if value and value != label:
                other = value
    out = {"name": label, **extra}
    if device.get("id") is not None:
        out["id"] = str(device["id"])[:20]
    if other:
        out["alt"] = other
    return out


def _safe_label(item):
    text = item.get("label") or item.get("name")
    if not isinstance(text, str):
        return "Unnamed device"
    return " ".join(text.split())[:100] or "Unnamed device"


# Positive evidence, rather than assuming every Switch is a light. Hubitat's
# generic switch and dimmer capabilities are also used by plugs, relays and
# non-light loads; neither proves lighting on its own.
_LIGHT_WORDS = re.compile(
    r"\b(?:lights?|lamps?|bulbs?|downlights?|spotlights?|spotlights?|"
    r"spots?|pendants?|chandeliers?|sconces?|floodlights?|"
    r"led[\s-]?strips?)\b", re.I,
)
_NON_LIGHT_WORDS = re.compile(
    r"\b(?:light\s+(?:level\s+)?sensors?|illuminance|lux\s+(?:sensors?|meters?)|"
    r"light\s+meters?|buttons?|smart\s+plugs?|plugs?|sockets?|outlets?)\b", re.I,
)
_LIGHT_CAPABILITIES = frozenset({
    "light", "colorcontrol", "colortemperature", "bulb", "lighteffects",
})


def _is_recognised_light(device, label):
    """Conservatively classify labelled/typed light *loads*, not switches."""
    details = [label]
    for key in ("type", "typeName", "deviceType", "deviceTypeName",
                "driver", "deviceClass", "category"):
        value = device.get(key)
        if isinstance(value, str):
            details.append(value)
    descriptions = " ".join(details)
    if _NON_LIGHT_WORDS.search(descriptions):
        return False
    capabilities = device.get("capabilities")
    if isinstance(capabilities, (list, tuple)):
        for item in capabilities:
            name = (item if isinstance(item, str)
                    else item.get("name", item.get("capability", ""))
                    if isinstance(item, dict) else "")
            if isinstance(name, str) and name.lower().replace("capability.", "") in _LIGHT_CAPABILITIES:
                return True
    return bool(_LIGHT_WORDS.search(descriptions))


def _last_activity_hours(value, now):
    """Elapsed hours since an explicit timezone-aware native lastActivity.

    Last activity is not an independent online test. Missing/invalid/future
    timestamps are unknown, never a stale-device alert.
    """
    if not isinstance(value, str) or not 15 <= len(value) <= 48:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            return None
        hours = (now - stamp.astimezone(timezone.utc)).total_seconds() / 3600
        return hours if hours >= 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def summarize_device_inventory(response, *, observed_at=None):
    """Return bounded named observed states, never infer absent readings."""
    now = observed_at if observed_at is not None else datetime.now(timezone.utc)
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("observed_at must be timezone aware")
    now = now.astimezone(timezone.utc)
    source = _body(response)
    devices = source["devices"]
    if len(devices) > 3000:
        raise OverviewUnavailable("Inventory is larger than the supported overview size")
    total = source.get("unfilteredTotal", source.get("total"))
    if type(total) is not int or total < len(devices) or total > 100000:
        total = None
    observed = 0
    lights_on = motion_active = battery_low = 0
    light_covered = motion_covered = battery_covered = 0
    unclassified_switch_on = 0
    contact_open = water_wet = heating_active = reported_offline = 0
    contact_covered = water_covered = heating_covered = health_covered = 0
    other_switch_covered = 0
    last_activity_covered = last_activity_over_24h = 0
    members = {
        "lights_on": [], "motion_active": [], "battery_low": [],
        "contact_open": [], "water_wet": [], "heating_active": [],
        "reported_offline": [], "other_switches_on": [],
        "last_activity_over_24h": [],
    }
    max_members_per_metric = 250
    profile = {"lights": [], "heating_devices": [], "contact_sensors": [],
               "water_sensors": [], "motion_sensors": 0, "battery_devices": 0}

    def _note(kind, label):
        if len(profile[kind]) < 60 and label not in profile[kind]:
            profile[kind].append(label)
    for device in devices:
        if not isinstance(device, dict):
            continue
        observed += 1
        states = _states(device)
        label = _safe_label(device)
        last_age = _last_activity_hours(device.get("lastActivity"), now)
        if last_age is not None:
            last_activity_covered += 1
            if last_age > 24:
                last_activity_over_24h += 1
                if len(members["last_activity_over_24h"]) < max_members_per_metric:
                    members["last_activity_over_24h"].append(_member(device, label, inactive_hours=last_age))
        switch = states.get("switch")
        if isinstance(switch, str) and switch.strip().lower() in ("on", "off"):
            is_light = _is_recognised_light(device, label)
            if is_light:
                _note("lights", label)
                light_covered += 1
                if switch.strip().lower() == "on":
                    lights_on += 1
                    if len(members["lights_on"]) < max_members_per_metric:
                        members["lights_on"].append(_member(device, label))
            else:
                other_switch_covered += 1
                if switch.strip().lower() == "on":
                    unclassified_switch_on += 1
                    if len(members["other_switches_on"]) < max_members_per_metric:
                        members["other_switches_on"].append(_member(device, label))
        motion = states.get("motion")
        if isinstance(motion, str) and motion.strip().lower() in ("active", "inactive"):
            motion_covered += 1
            profile["motion_sensors"] += 1
            if motion.strip().lower() == "active":
                motion_active += 1
                if len(members["motion_active"]) < max_members_per_metric:
                    members["motion_active"].append(_member(device, label))
        level = _numeric(states.get("battery"))
        if level is not None:
            battery_covered += 1
            profile["battery_devices"] += 1
            if level < 20:
                battery_low += 1
                if len(members["battery_low"]) < max_members_per_metric:
                    members["battery_low"].append(_member(device, label, battery_pct=level))
        # Additional summaries use the SAME inventory and state dictionary.
        # No event history, extra MCP call, inferred alerts or stale-state
        # "recovery" is permitted. Unknown attributes are not clean states.
        contact = states.get("contact")
        if isinstance(contact, str) and contact.strip().lower() in ("open", "closed"):
            contact_covered += 1
            _note("contact_sensors", label)
            if contact.strip().lower() == "open":
                contact_open += 1
                if len(members["contact_open"]) < max_members_per_metric:
                    members["contact_open"].append(_member(device, label))
        water = states.get("water")
        if isinstance(water, str) and water.strip().lower() in ("wet", "dry"):
            water_covered += 1
            _note("water_sensors", label)
            if water.strip().lower() == "wet":
                water_wet += 1
                if len(members["water_wet"]) < max_members_per_metric:
                    members["water_wet"].append(_member(device, label))
        heat = states.get("thermostatOperatingState")
        if heat is None:
            heat = states.get("operatingState")
        if isinstance(heat, str) and heat.strip().lower() in (
                "heating", "idle", "cooling", "pending heat",
                "pending cool", "fan only", "off"):
            heating_covered += 1
            _note("heating_devices", label)
            if heat.strip().lower() == "heating":
                heating_active += 1
                if len(members["heating_active"]) < max_members_per_metric:
                    members["heating_active"].append(_member(device, label))
        health = states.get("healthStatus")
        if isinstance(health, str) and health.strip().lower() in ("online", "offline"):
            health_covered += 1
            if health.strip().lower() == "offline":
                reported_offline += 1
                if len(members["reported_offline"]) < max_members_per_metric:
                    members["reported_offline"].append(_member(device, label))
    for key in ("lights_on", "motion_active", "contact_open",
                "water_wet", "heating_active", "reported_offline",
                "other_switches_on"):
        members[key].sort(key=lambda item: item["name"].casefold())
    members["battery_low"].sort(key=lambda item: (item["battery_pct"], item["name"].casefold()))
    members["last_activity_over_24h"].sort(
        key=lambda item: (-item["inactive_hours"], item["name"].casefold())
    )
    partial = total is None or total > len(devices) or observed != len(devices)

    def metric(key, count, covered, **extra):
        # A check no device could answer is not a count of zero.
        return {
            "count": count if covered else None,
            "devices_with_state": covered,
            "members": members[key],
            "members_omitted": max(0, count - len(members[key])),
            **({} if covered else {"status": "not_measured"}),
            **extra,
        }

    return {
        "read_only": True,
        "source": "native Hubitat MCP device inventory",
        "observed_at_utc": now.isoformat(),
        "returned_devices": observed,
        "source_declared_total": total,
        "inventory_full_coverage_verified": not partial,
        "unclassified_on_switches": unclassified_switch_on,
        "profile": profile,
        "metrics": {
            "lights_on": metric("lights_on", lights_on, light_covered),
            "motion_active": metric("motion_active", motion_active, motion_covered),
            "battery_low": metric("battery_low", battery_low, battery_covered,
                                  threshold_exclusive_pct=20),
            "contact_open": metric("contact_open", contact_open, contact_covered),
            "water_wet": metric("water_wet", water_wet, water_covered),
            "heating_active": metric("heating_active", heating_active, heating_covered),
            "reported_offline": metric("reported_offline", reported_offline, health_covered),
            "last_activity_over_24h": metric(
                "last_activity_over_24h", last_activity_over_24h,
                last_activity_covered, threshold_exclusive_hours=24
            ),
            "other_switches_on": metric(
                "other_switches_on", unclassified_switch_on, other_switch_covered),
        },
        "notes": [
            "Lights ON uses positive light names, device-type or colour-capability evidence; unidentified ON switches are excluded rather than counted as lights.",
            "Only returned devices reporting the relevant attribute are counted; names are truncated and the list is bounded.",
            "Absent or stale attributes are unknown, not confirmed OFF, inactive or healthy.",
            "Contact, water, heating and health counts use only explicit returned attributes with recognised values; an absent reading is unknown, not a clean or healthy status.",
            "ON switches lacking positive light identification are listed separately; they may be plugs, relays or other loads, not necessarily lighting.",
            "lastActivity older than 24 hours identifies a missing recent recorded activity timestamp, not a proven offline device or failed telemetry. Sleepy/quiet devices may appear.",
            "Devices without a valid timezone-aware lastActivity are unknown and excluded from the freshness denominator.",
            "A snapshot is not the V1 scheduled system audit or proof of recent device reporting.",
        ],
    }


PAGE_SIZE = 60
MAX_PAGES = 12


async def _read_device_pages(mcp: MCPClient, has_format: bool, has_attributes: bool):
    """Read the inventory in bounded pages so no response nears the hub's size cap.

    Only used when the live tool schema advertises limit and offset. Any failed
    page makes the whole snapshot unavailable: a partial list would misstate
    coverage. Pages are merged into one result shaped like a single read.
    """
    devices: list = []
    declared = None
    for page in range(MAX_PAGES):
        args: dict = {"limit": PAGE_SIZE, "offset": len(devices)}
        if has_format:
            args["format"] = "summary"
        if has_attributes:
            args["attributeNames"] = list(_INVENTORY_STATES)
        body = _body(await mcp.call("hub_list_devices", args))
        rows = body["devices"]
        if declared is None:
            total = body.get("unfilteredTotal", body.get("total"))
            declared = total if type(total) is int else None
        devices.extend(rows)
        if not rows or body.get("hasMore") is False:
            break
        if declared is not None and len(devices) >= declared:
            break
    else:
        raise OverviewUnavailable("Inventory has more pages than the overview reads")
    if declared is not None and len(devices) < declared and body.get("hasMore") is not False:
        raise OverviewUnavailable("Inventory paging ended before the declared total")
    merged = {"devices": devices, "count": len(devices)}
    if declared is not None:
        merged["total"] = declared
    return {"content": [{"type": "text", "text": json.dumps(merged)}]}


async def read_overview(mcp: MCPClient):
    """The bounded snapshot of the whole inventory. No model is involved."""
    return summarize_device_inventory(await _read_inventory(mcp))


async def _read_inventory(mcp: MCPClient):
    """Select only the exact advertised read-only inventory tool.

    If the upstream catalog changes, stop instead of guessing a write-capable
    method or invoking a dissimilar tool.
    """
    catalog = await mcp.list_tools()
    by_name = {x["name"]: x for x in catalog if isinstance(x, dict) and isinstance(x.get("name"), str)}
    direct = by_name.get("hub_list_devices")
    props = ((direct or {}).get("inputSchema") or {}).get("properties")
    if direct and isinstance(props, dict) and "limit" in props and "offset" in props:
        result = await _read_device_pages(mcp, "format" in props, "attributeNames" in props)
    elif direct:
        args = ({"attributeNames": list(_INVENTORY_STATES)}
                if isinstance(props, dict) and "attributeNames" in props else {})
        result = await mcp.call("hub_list_devices", args)
    else:
        gateway = by_name.get("hub_read_devices")
        schema = gateway.get("inputSchema") if isinstance(gateway, dict) else None
        props = schema.get("properties") if isinstance(schema, dict) else None
        selector = props.get("tool") if isinstance(props, dict) else None
        allowed = selector.get("enum") if isinstance(selector, dict) else None
        if not (isinstance(allowed, list) and "hub_list_devices" in allowed
                and "args" in props):
            raise OverviewUnavailable("Connected MCP catalog does not advertise a safe device inventory read")
        # The gateway does not advertise the leaf's arguments, so a server that
        # refuses the attribute list still gets the plain read.
        try:
            result = await mcp.call("hub_read_devices", {
                "tool": "hub_list_devices",
                "args": {"attributeNames": list(_INVENTORY_STATES)},
            })
            _body(result)
        except Exception:
            result = await mcp.call("hub_read_devices", {
                "tool": "hub_list_devices", "args": {},
            })
    return result
