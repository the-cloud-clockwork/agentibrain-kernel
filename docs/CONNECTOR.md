---
title: Session connector
parent: Reference
nav_order: 3
---

# Session connector

The kernel ships a [context connector](https://github.com/The-Cloud-Clockwork/agentihooks/blob/main/docs/reference/connectors.md) for agentihooks, named `brain`. It tells a session what the brain holds for it: the memory of its project, the operator's intent and the signals its feed lists. The brain overlay names it, so every home that wears the overlay has it. It replaces the brain adapter inside agentihooks there, and changes nothing for the others.

## Turning it on

You need Python 3.12 or newer and agentihooks 2.17.1592 or newer in the same environment as the kernel. Until these packages reach the package index, install from git:

```bash
pip install 'agentihooks @ git+https://github.com/The-Cloud-Clockwork/agentihooks@v2.17.1592' \
  'agentibrain[agentihooks] @ git+https://github.com/The-Cloud-Clockwork/agentibrain-kernel@dev'
```

Then wear the brain overlay and render the profile again. A role that reads its instructions on demand adds:

```yaml
extends: [brain]
disclosure:
  start: [profile/brain]
  skills: [brain-memory]
```

- `disclosure` turns the whole home to reading on demand, so the overlay does not set it.
- `BRAIN_PAYLOAD_MAX_BYTES` is what all blocks of one event may say together, 1,536 characters by default, and project memory comes first. A profile that gives the connector `max_chars` sets another limit.
- `connector_status` shows whether it loaded and what it reports. `brain: false` turns it off again, and the adapter takes over.

## What a session is told

| Event | Text |
|---|---|
| Start of a session or a sub agent | Project memory, what the brain finds for the title of the bound swarm task, the feed |
| Start after a compaction | Everything again |
| `connector_refresh`, when an agent asks | What changed since the session was last told |

- No count of tool calls reads the brain unless `BRAIN_REFRESH_TOOL_CALLS` names one, and nothing sets it: a session reads the brain at its start, and a prompt tells nothing. An open emergency signal, what `GET /signal` serves, is told to no session: an agent reads signals with the brain's tools. A profile that sets `every` for the connector brings a count back.
- The text goes to the session itself, never to a broadcast channel: a channel reaches the sessions of every project.
- A session of a project gets that project's arcs and lessons, and the operator's intent only when it names the project. A session outside any project gets the feed of the whole fleet, and so does every session with `BRAIN_PROJECT_SCOPE=off`.
- Five hot arcs are shown, one for each title. Titles that differ only in case, spaces or punctuation count as the same. Arcs of the session's own repository come before hotter ones.
- While the brain is away a session keeps what it has. A new session gets the last good answer from `~/.agentihooks/brain/connector`, for a day at most: project memory with a note that it is stale, a feed entry until its own `ttl` ends. An answer the brain refuses is never replaced by a kept one.
- The brain is asked for everything at the same time, and one request takes four seconds at most: agentihooks leaves a connector alone for five minutes when it takes longer than five seconds.

The contract has three severities, so `nuclear` arrives as `critical`, `warning` as `alert` and `resolved` as `info`. Project memory needs a brain-api that answers `GET /feed?project=`.

## Settings

The connector reads the environment, and below it the brain's own file, `~/.agentibrain/.env`. From that file it takes the client settings alone, the names in `CLIENT_KEYS` of `agentibrain.hooks_env`; `BRAIN_REFRESH_TOOL_CALLS`, `BRAIN_PROJECT_SCOPE`, `BRAIN_PROJECT_MEMORY_STALE_SECONDS`, `BRAIN_MCP_URL` and `MCP_PROXY_API_KEY` come from the environment only. The file stays closed for a session whose brain agentihooks decided, by a swarm binding or a route, because agentihooks takes the address out of the environment of a session it refuses.

| Variable | Default | Meaning |
|---|---|---|
| `BRAIN_ENABLED` | on when there is an address or a feed folder | Whether sessions are told anything |
| `BRAIN_URL`, `BRAIN_HTTP_TOKEN` | — | brain-api and its bearer; `KB_ROUTER_TOKEN` stands in for the second |
| `BRAIN_SOURCE_TYPE`, `BRAIN_SOURCE_PATH` | `file`, `~/.agentihooks/brain-feed` | The feed folder, read when there is no address |
| `BRAIN_HOT_ARCS_TOP_N` | `5` | Arcs shown; `0` shows all |
| `BRAIN_PAYLOAD_MAX_BYTES` | `1536` | Longest text of one entry and of all blocks of one event, in characters; `0` for no limit |
| `BRAIN_REFRESH_TOOL_CALLS` | — | Tool calls between two reads; unset means none. Never taken from the brain's file, where an older install left a count |
| `BRAIN_HTTP_TIMEOUT` | `3` | Seconds for one request, four at most |
| `BRAIN_PROJECT_SCOPE` | `strict` | `off` for the fleet's feed; any other word is `strict` |
| `BRAIN_PROJECT_MEMORY_STALE_SECONDS` | `86400` | How long a kept answer may stand in |
| `BRAIN_MCP_URL`, `MCP_PROXY_API_KEY` | — | The brain's [MCP server](MCP.md) and its key |

With `BRAIN_MCP_URL` in the environment of the shared agentihooks MCP daemon, that server offers the brain's tools under the connector's name to the homes that name it: `kb_search` is `brain_kb_search` there, the feed is `brain://brain/feed`, and arcs use `brain://brain/arc/{cluster_id}`. The overlay enables the connector and registers no direct server. Configure the address of the deployed service and `MCP_PROXY_API_KEY` in the daemon environment before starting brain sessions; see [rollout](MCP.md#rollout-and-rollback).

## What it does not do

Markers are still captured by the writer inside agentihooks at each Stop. The agentihooks metrics on delivered brain context count the adapter's deliveries only.

## Tests

`tests/unit/test_connector.py` runs the connector against a brain-api on loopback, on every supported Python, and compares its blocks with recorded adapter output. `tests/connector_host` checks discovery and lifecycle events inside the real agentihooks, at the release tag named in `.github/jobs/ci/lint-test/action.yml`. `feature-map.json` lists each behaviour with its tests.
