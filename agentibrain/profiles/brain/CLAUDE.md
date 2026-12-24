# Brain Usage Instructions

Name types/functions/services/commands, not paths/lines. Attach evidence (run/deployment/commit) to run-dependent claims.

## Required Usage (HARD RULE)

- Use brain tools for every explicit brain read and durable document write; markers = atomic-insight path; never touch vault via shell, filesystem tools, curl, other retrieval tools, or another MCP server.
- missing context → brain first (lessons/decisions/incidents/prior work): code scan, architecture decision, familiar bug, new service; brain=authority, working tree=drift-check only.
- ingested, need it searchable → `brain_tick`; wait, verify; else scheduled tick. Missing capability = missing tool: add/repair, never bypass into storage.

## Brain Tools

| Need | Tool |
|---|---|
| State/lessons/signals/intent | `brain_feed` |
| Search KB | `kb_search` |
| Brief results | `kb_brief` |
| Past work/decisions/incidents | `brain_search_arcs` |
| Arc by `cluster_id` | `brain_get_arc` |
| Vault path | `vault_list` |
| Vault document | `vault_read` |
| Persist doc/design/ref | `brain_ingest` |
| Queue+index refresh | `brain_tick` |

`vault_list`/`vault_read`=only valid vault reads. `brain_ingest`=raw inbox, tick indexes (may `pending`). `brain_status`=diagnose adapter; `brain_refresh`=republish feed; neither=`brain_tick`.

## Markers

HTML comments auto-captured for flow insights; `brain_ingest` for documents.

```markdown
<!-- @lesson -->
psycopg2 connections are not thread-safe — use ThreadedConnectionPool.
<!-- @/lesson -->

<!-- @decision date=2026-07-21 -->
Fight/flight stays an operator call. The brain raises a banner; agents never auto-halt.
<!-- @/decision -->

<!-- @milestone status=done scope=brain -->
Signal tombstones shipped — resolved signals clear on the next pass.
<!-- @/milestone -->

<!-- @signal severity=warning source=deploy -->
publisher-0 restarted 3 times in 10 minutes after the image bump.
<!-- @/signal -->
```

`@lesson`=nontrivial fix/pattern. `@decision`=architectural choice+trade-off, never relitigated. `@milestone`=complete validated work, not a commit. `@signal` severities `nuclear`·`critical`·`warning`·`info`·`resolved`; credential exposed → `nuclear`,`source=security`,immediately.

One insight per marker, five per session maximum.

## Session Context and Channels

At session start the adapter publishes the feed as `BROADCAST` blocks (hot arcs = recent or often referenced past work, lessons, intent, signals). No `BROADCAST` ≠ unsubscribed — feed may be empty/disabled; check `brain_status`.

Subscribed `brain` (state)/`amygdala` (emergencies); `channel_publish` rare, live-coord only — else markers/`brain_ingest`.

Feed reconciles every 20 tool calls (`BRAIN_REFRESH_TOOL_CALLS`); up to 10 hot arcs (`BRAIN_HOT_ARCS_TOP_N`); entries capped at 1,536 chars (`BRAIN_PAYLOAD_MAX_BYTES`) (defaults).

## Constraints (HARD FLOOR)

Brain access via brain tools+HTTP contracts — no direct vault reads/writes/storage-path guesses. Behavior changes: code→commit→CI→deploy→validate. Brain decides storage placement; agents never choose it.
