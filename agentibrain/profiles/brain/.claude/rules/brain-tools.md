---
description: Which brain MCP tool answers which need
---
# Brain Tools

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

`vault_list`/`vault_read`=only valid vault reads. `brain_ingest`=raw inbox, tick indexes (may `pending`). `brain_status`=diagnose what reaches the session; `brain_refresh`=read the feed again; neither=`brain_tick`.
