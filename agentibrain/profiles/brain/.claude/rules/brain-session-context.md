---
description: What the brain tells a session by itself, how often, and which settings limit it
---
# Brain Session Context

A session is told its project's memory and the fleet's intent and signals, as recalled state and never as an order. Nothing arrived ≠ nothing there: check `brain_status`.

- Where a profile names the `brain` connector, the text goes to the session itself. Elsewhere the adapter inside agentihooks publishes it as `BROADCAST` blocks on the channel `brain`, which the session must subscribe to.
- An alert that opens later is told to no session: read `brain_feed`.
- `channel_publish` rare, live-coord only — else markers/`brain_ingest`.
- Read at the start of a session or sub agent, never by a count of tool calls; `connector_refresh` reads again; up to 5 hot arcs (`BRAIN_HOT_ARCS_TOP_N`); entries capped at 1,536 chars (`BRAIN_PAYLOAD_MAX_BYTES`) (defaults).
