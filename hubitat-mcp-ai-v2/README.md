# Hubitat MCP AI v2 — native MCP client

Current code candidate: `2.0.0-alpha.229`. alpha.229 asks the inventory for every attribute it reads, so devices marked offline are counted, and reports a check no device could answer as not measured instead of zero. alpha.228 also skips the card when the light was found by listing every device. alpha.227 lets a light on or off command run without an approval card when the light was found with the current-state read. alpha.226 retries a busy model service (HTTP 429 or 503) once before any tool has run, then says that nothing was sent. alpha.225 turns the microphone off once a spoken command ends, and when you press Ask. alpha.224 adds the local read `homebrain_log_health` (all error and warning rows for recent hours, grouped with first and last times) and counts reads made through a manage gateway in the source diagnostics. alpha.223 makes the log window also list the notifications the hub sent over the same period, with their text and sending app. alpha.222 makes the log window read every row, not only the first 100. alpha.221 let the log window take a time without a date and reports an empty period as an error. alpha.220 added the local read `homebrain_log_window`: hub log lines per device and app for a time window and the equal windows either side, counted by code (log lines, not radio traffic). The local read `homebrain_current_state` (from alpha.216) returns only the devices that are on, open, active, heating, offline, quiet or low on battery, and receipt sorting orders text fields such as labels. alpha.219 lets `homebrain_current_state` also return temperatures and power draw and find devices by name. alpha.218 added `tool_listing: compact` (off by default): rarely used Hubitat tools are listed short until the model asks for or calls one, and a short-listed write is not sent until its full definition has been listed. alpha.217 counts that read in the source diagnostics and no longer asks for the other switches on light questions. Free mode can now use OpenRouter, the Gemini API or Ollama on the home network (see *Comparing models*). In alpha.214, A light on/off command no longer shows an approval card because of how its read-back wait is written (alpha.213 still did when the wait had no time limit). alpha.211 renegotiates a stale MCP handshake after a server update. The `loop_profile` option (`full` or `plain`) from alpha.210 is described in the history file linked below.

Per-alpha history (alpha.8 to alpha.171) is in [docs/HOMEBRAIN-V2-ALPHA-HISTORY.md](../docs/HOMEBRAIN-V2-ALPHA-HISTORY.md).

## Everyday use and live review

Open **Ask / Chat** for normal questions. To request a receipt-backed review, click **Copy for review** after the answer and paste the private packet in your review chat, or choose **Technical details → Download PRIVATE JSON**. Check household data before sharing. Copying is browser-local and no automatic ChatGPT call or device action occurs. Historical labs remain under **Experiments (optional)**. See [live review workflow](../docs/HUBITAT-MCP-AI-V2-LIVE-REVIEW-WORKFLOW.md).


## Comparing models

Set `cloud_mode: free` and choose `cloud_free_provider`:

- `openrouter` (default): `cloud_api_key` and `cloud_free_model`.
- `gemini`: `gemini_api_key` and `gemini_model`. It is only free while the key's Google project has no billing enabled.
- `local_ollama`: `local_ollama_url` (a home network address), `local_ollama_model` and `local_ollama_num_ctx`. Ollama must be listening on the network, and slow hardware may need a higher `model_timeout_seconds`.

There is no automatic fallback between providers. To compare two, open port 8789 under the add-on's Network settings, run the command below, switch provider, restart and run it again with another `--out`. Then close the port.

```
python scripts/run_test_sheet.py --base-url http://homeassistant.local:8789 --pack compare --pause 20 --out gemini.json
```

Each run writes `<name>-grades.csv`; fill in the `correct` column. These files hold household data, so keep them out of git.


## Architecture and scope

The configured model uses native Ollama-compatible `/api/chat` function calling to discover and operate the connected Hubitat MCP server. V2 presents the full live `tools/list` catalog allowed by that server/token, including read and write tools. There is no frozen HomeBrain tool allowlist, read-only capability filter or handwritten tool schema registry.

- Refresh and paginate the live catalog for each request. Preserve server descriptions, schemas and annotations internally.
- Support gateway schema discovery with empty arguments and invocation with `tool` / `args`, as well as flat catalogs. The server resolves gateway membership and enforces its permissions.
- Validate calls against the live input schema, with no remote schema fetches. For gateway-shaped schemas, reject a selector incorrectly nested inside `args` **or duplicated as `args.tool`**, with an actionable local error; do not silently rewrite it or transmit it to Hubitat. Empty discovery and valid gateway/flat calls remain supported.
- Let the model select tools, follow up on evidence and write its answer. Execute calls sequentially; never automatically retry a tool call whose write outcome may be uncertain.
- Load the unmodified upstream `SKILL.md`, `safety-guide.md` and `rule-patterns.md` from the bundled skill directory. These are guidance; the connected server's live schemas and guides remain authoritative. Native Rule Machine/Visual Rules are preferred for new automations; the patterns reference describes the legacy custom-rule engine.
- Calls carrying `confirm=true` (including nested gateway arguments) pause for an explicit decision in the UI. Approval is bound to one exact pending call and request; stale approvals fail. A declined or timed-out call is not executed. The model cannot manufacture approval by setting the flag. Ordinary requested operations follow upstream device-identity and permission rules.
- Retain credential redaction, request deadlines, per-call timeouts and context transport bounds. There is no fixed model/tool round quota or incident-specific investigation recipe.

**This version can perform writes allowed by your MCP connection.** To run a read-only acceptance test, use an upstream read-only client token or disable the server Write master. V2 does not change hub permissions. Server Read/Write masters, per-client access, Advanced overrides, required backups and confirmation flags remain authoritative. Client confirmation does not override a server refusal.


## Setup

Refresh the HomeBrainOS add-on repository in Home Assistant and install/update **Hubitat MCP AI v2 (Preview)**. Start it manually and use sidebar ingress. After updating an already-open older page, close/reopen and refresh it once. The header should show the installed version. A "read-only pilot" subtitle is an old interface; a missing-request-header 403 requires refreshing that page, not changing MCP permissions. V1 may stay installed.

Configure:
- `hubitat_mcp_url`: exact Streamable HTTP endpoint, including its path.
- `hubitat_mcp_token`: token if not already in the endpoint URL.
- Optional `network_router_host`: your router's LAN address, so the System Health **Network status** check can tell a router fault from an internet fault.
- Optional network alerts: set `network_alerts_enabled` to push a Home Assistant mobile-app notification when the internet (default 5 min, `network_alert_grace_minutes`) or the Hubitat hub (default 8 min, `network_alert_hub_grace_minutes`, long enough for a reboot) stays unreachable, plus one message when it recovers. Uses `network_alert_notify_service` (a `notify.mobile_app_*` service), else `ha_tts_notify_service`, else the only mobile app found. Needs `network_router_host` for best diagnosis. During a full internet outage the phone push may only arrive once the connection returns; the message then states how long it lasted.
- Home notes: write how your home is organised (what counts as a light, which switches are internet blockers, units) in System Health → Home notes; the assistant reads them before every answer, together with an observed device profile (lights, heating devices, contact and water sensors) from the last inventory read. Optional daily briefing: set `briefing_enabled` and `briefing_time` (hub timezone) to receive low batteries, open contacts, leaks, stale devices, lights on, heating and any network problem as a phone notification (same notify service as network alerts). The System Health tab can also show it on demand.
- `model_base_url`: Ollama-compatible endpoint, e.g. `https://ollama.com` or your local Ollama address.
- `model_name`: a tool-calling model supported by that endpoint.
- `model_api_key`: required for Ollama Cloud; blank for local Ollama.
- Optional recorder: `external_hub_diagnostics_enabled: true` and `external_hub_diagnostics_hub_url: http://HUB-LAN-IP`. Default probe 30s, retention 30d.

Installation, ingress and live model/MCP acceptance remain pending. Dedicated container CI probes amd64 without live credentials; it does not prove aarch64/armv7 deployment.


## Interface and receipts

Ask/Chat displays the model answer, current tool operation and exact pending confirmation when required. Tool receipts include names, redacted arguments, success, elapsed time and the same bounded/redacted source response delivered to the model. Truncation is explicit. Schema-only gateway responses are labeled `tool_catalog` with `operation_executed: false`, and retain their original source inside the model-facing receipt. Local contract errors are marked as rejected before execution. Credential redaction preserves schema property definitions and JSON syntax, including credential-named parameters; actual credential values and samples are removed. Completed receipts survive later model failures. Receipts are returned to the current browser session; they are not automatically persisted or included in later chat history.

The unchanged v1 external recorder is retained in an independent SQLite file. V2 starts new history; it does not import v1 samples automatically. The AI tool loop does not automatically ingest the recorder database. Diagnostics endpoints and graphs read the local recorder; MCP reads come from the connected server.


## API

- `POST /api/ask`: JSON `{"request_id":"<UUID>","question":"...","history":[]}`. Optional request_id defaults to a generated UUID; supply one to poll or approve. Send header `X-Homebrain-Request: 1` on mutation requests.
- `GET /api/activity/<request_id>`: current operation and pending confirmation.
- `POST /api/activity/<request_id>/confirm`: JSON `{"id":"<pending UUID>","approved":true}` or false, with the same request header. Only a currently pending ID is accepted once.
- `GET /api/status`: configuration status, model and recorder; does not certify live connectivity.
- `GET /api/diagnostics/status`, `/api/diagnostics/history?metric=free_os_mb&hours=24`, `/api/diagnostics/timeline?hours=24`: independent recorder views.

Use Home Assistant ingress; the optional direct port is disabled by default. The custom mutation header prevents ordinary cross-origin forms/scripts from submitting actions; it is not authentication. Keep the direct interface on a trusted network if enabled.


## Validation and acceptance

[PR #1528](https://github.com/ienam-smarthome/HomeBrainOS/pull/1528) reproduces the reported nested-selector/schema-corruption failure on the old code before fixing it. Scripted recovery and schema/privacy tests do not prove real-model answer quality.

Mock protocol tests cover full and paginated catalogs, gateway discovery, flat writes, server refusals, catalog refresh, no automatic write retry, human confirmation/decline/expiry and source receipt retention. CI is necessary engineering evidence, not proof of model reasoning or answer quality.

For first live acceptance use an upstream read-only token and ask:
> Investigate why Livingroom Light 2 turned OFF most recently. Do not change anything.

Preserve the first answer and receipts. Compare with v1/Claude/Thaura only on matched evidence, time windows and model settings. Control and automation acceptance require separately authorized test operations; no live writes are performed by CI or repository development.


## Upstream and rollback

Skill files are copied unchanged from [kingpanther13/Hubitat-local-MCP-server](https://github.com/kingpanther13/Hubitat-local-MCP-server/tree/98bc7ca2d0f1bd2e2857962292b33d83683bc2b0/agent-skill/hubitat-mcp), commit `98bc7ca2d0f1bd2e2857962292b33d83683bc2b0`, with its MIT license. See `skills/hubitat/UPSTREAM.md`.

Stop the v2 add-on to stop further operations. Uninstalling v2 does not undo device actions or automations already created through MCP. Revert the release to restore the prior client; v1 and its data are untouched.

The answer panel provides **Copy answer** and **Copy technical details**. Technical details retain the original API response and receipts, model, request ID and question, plus browser and server timings. The visible response time includes browser network and waiting time. Copying also supports LAN HTTP where the Clipboard API is unavailable. This UI update does not change prompts, model selection, MCP access or answer generation.

