---
description: When the brain is asked first, what reaches it only through its tools, and who decides storage
---
# Required Brain Usage (HARD RULE)

- Use brain tools for every explicit brain read and durable document write; markers = atomic-insight path; never touch vault via shell, filesystem tools, curl, other retrieval tools, or another MCP server.
- missing context → brain first (lessons/decisions/incidents/prior work): code scan, architecture decision, familiar bug, new service; brain=authority, working tree=drift-check only.
- ingested, need it searchable → `brain_tick`; wait, verify; else scheduled tick. Missing capability = missing tool: add/repair, never bypass into storage.
- Name types/functions/services/commands, not paths/lines. Attach evidence (run/deployment/commit) to run-dependent claims.

## Constraints (HARD FLOOR)

Brain access via brain tools+HTTP contracts — no direct vault reads/writes/storage-path guesses. Behavior changes: code→commit→CI→deploy→validate. Brain decides storage placement; agents never choose it.
