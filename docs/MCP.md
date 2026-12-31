---
title: MCP Server
parent: Reference
nav_order: 2
---

# Brain MCP server

The kernel ships an MCP server — `agentibrain-mcp` — that exposes brain + KB retrieval tools to agents. It lives in `services/mcp/` and is the canonical retrieval surface. Agents do not query Postgres, Obsidian, or the inference-gateway directly; they call these tools.

One Python process on FastMCP 4 serves streamable HTTP on `/mcp`, port 8080. It is the second reference server for the [FastMCP manifesto of agentihooks](https://github.com/The-Cloud-Clockwork/agentihooks/blob/dev/profiles/package/manifestos/FASTMCP-MANIFESTO.md), after the shared agentihooks server, and passes the same lint in CI.

| File in `services/mcp/` | Holds |
|---|---|
| `app/server.py` | `build_server`, which composes the server; `mcp`, the server `fastmcp inspect` reads; `main`, which runs it |
| `app/auth.py` | The inbound key and its check on each request |
| `app/tools/` | The ten tools |
| `app/content.py` | The resources and the `recall` prompt |
| `__main__.py` | `python -m services.mcp --transport http --port 8080`, the entry point of the image |

## Identity

The server names itself `agentibrain`, with the version of the installed `agentibrain` package and instructions that tell an agent when to ask the brain. A second tool, resource or prompt of one name is an error at start, the detail of an unexpected error stays in the server's log, and lists come in pages of 50. Every tool, resource and prompt carries the tag `brain`.

Callers have no identity of their own. Whoever holds the inbound key is the same client, without scopes, and sees every tool. What a caller may see is decided before this server: by the shared agentihooks server, which offers the brain only to homes that name it, or by a gateway such as LiteLLM, which signs in with the same key.

## Auth

Two keys, one for each direction:

1. The caller proves itself to the server with the inbound key.
2. The tools prove themselves to brain-api, embeddings and the inference gateway with the server's own tokens. No header of a caller is passed on.

`MCP_AUTH_MODE` decides whether the inbound key is needed, and `MCP_PROXY_API_KEY` which one it is:

| `MCP_AUTH_MODE` | `MCP_PROXY_API_KEY` | A caller sends |
|---|---|---|
| `required` | set | `X-API-Key` with that key; an `Authorization` header counts for nothing |
| `required` | not in the environment | `Authorization: Bearer` with the value of `KB_ROUTER_TOKEN`; `X-API-Key` is not read |
| `required` | in the environment but empty | Nothing helps: the server refuses to start |
| `local` | set | `X-API-Key` with that key |
| `local` | empty or not in the environment | Nothing: every caller is answered |

`required` holds when the variable is not set, and the chart sets it. Compose sets `local` with an empty key and publishes the port on the loopback address only. With `required` and neither key, and with any other word as the mode, the server refuses to start. `/ping` returns `pong` and needs no key in any mode.

In the second row the inbound key is the token the server itself sends to brain-api, so a caller could use it there too. Set `MCP_PROXY_API_KEY` to keep the two apart. The proxy mount below needs it.

## Tools

| Tool | Purpose |
|---|---|
| `brain_search_arcs` | Semantic search over arcs in `clusters/`. Filters by `min_heat` and `min_score`, ranked by cosine similarity. |
| `brain_get_arc` | Fetch a preview and the metadata of one arc by `cluster_id`. |
| `brain_read_detail` | Read the full sections of an arc or lesson at one revision. |
| `kb_search` | Federated retrieval across embeddings (semantic) + brain-api vault search (text). Normalised, score-ranked. |
| `kb_brief` | Runs `kb_search`, synthesises a 3-5 line brief via inference-gateway, returns `candidate_refs` ready to feed downstream. |
| `brain_feed` | The live feed: hot arcs, lessons, signals, operator intent. |
| `vault_read` | Read one vault file by its path. |
| `vault_list` | List vault files under a prefix. |
| `brain_ingest` | Write text to the vault inbox. |
| `brain_tick` | Force a tick so new content becomes retrievable. |

Tool source: `services/mcp/app/tools/`. `brain_ingest` and `brain_tick` write; every other tool carries the read only hint. `kb_search` and `brain_feed` ask the client to load them at once, the others may wait until a search finds them.

## Resources and prompt

| Address | Type | Content |
|---|---|---|
| `brain://feed` | `application/json` | The live feed, as `brain_feed` answers it |
| `brain://arc/{cluster_id}` | `application/json` | The preview of one arc, as `brain_get_arc` answers it |
| `brain://vault/{path*}` | `text/markdown` | The text of one vault file, its path of any depth, cut at 100,000 bytes with a note when it was longer |

A read that brain-api refuses is an error that names the next step. A path that leaves the vault is refused before brain-api is asked. The prompt `recall` takes a `query` and an optional `project` and tells an agent how to search, open and report what the brain holds.

`kb_dispatch` and `kb_converse` are Phase 2 — they need bundle + theme assembler packages that currently live in the upstream `artifact-store` MCP.

## Proxy mount

Sessions reach the brain through the shared agentihooks daemon. The brain overlay enables the [`brain` connector](CONNECTOR.md) and registers no MCP server of its own; the connector hands the daemon the address of this server, and the daemon mounts it under the name `brain`:

| Here | Through the daemon |
|---|---|
| `kb_search` | `brain_kb_search` |
| `brain_feed` | `brain_brain_feed` |
| `brain://feed` | `brain://brain/feed` |
| `brain://arc/{cluster_id}` | `brain://brain/arc/{cluster_id}` |
| `recall` | `brain_recall` |

The daemon's environment needs two settings, and the portable overlay supplies neither:

- `BRAIN_MCP_URL`: the deployed service, its cluster address for a daemon inside the cluster and its gateway route for one outside.
- `MCP_PROXY_API_KEY`: the inbound key, from the deployment's secret reference. The mount sends it as `X-API-Key` and has no other way to sign in, so the server must run with the same key. With a wrong key the daemon lists no brain tools.

Only a home that names the connector lists, reads or calls the mount. A session bound to a swarm brain gets it only where `BRAIN_MCP_URL` has the bound origin. The [connector reference of agentihooks](https://github.com/The-Cloud-Clockwork/agentihooks/blob/dev/docs/reference/connectors.md#the-brain) tells the cases in which a direct server stays beside it.

## Image

`ghcr.io/the-cloud-clockwork/agentibrain-mcp:dev`

Built from `services/mcp/Dockerfile` by the kernel `docker-build` workflow on every push to `dev` (→ `:dev`).

## Runtime

`/sse` is gone. A client that still names it moves to `/mcp` with the transport `http`.

| Var | Purpose |
|---|---|
| `BRAIN_API_URL` | agentibrain-brain-api service base URL |
| `KB_ROUTER_TOKEN` | bearer for brain-api, and the inbound key where `MCP_PROXY_API_KEY` is not set, see [Auth](#auth) |
| `EMBEDDINGS_URL` | agentibrain-embeddings service base URL |
| `EMBEDDINGS_API_KEY` | bearer for embeddings — same token the kernel-internal services use |
| `INFERENCE_URL`, `INFERENCE_API_KEY` | inference-gateway endpoint and its bearer (used by `kb_brief`) |
| `BRAIN_BRIEF_MODEL` | model name `kb_brief` asks the inference-gateway for |
| `MCP_AUTH_MODE`, `MCP_PROXY_API_KEY` | see [Auth](#auth) |
| `MCP_PROXY_PORT`, `MCP_PROXY_STATELESS` | port, 8080, when `--port` is not given; `false` keeps a session for each client, `true` by default |

A request holds at most 16 MiB; a larger document goes to `brain_ingest` in parts, and the tool splits long text itself. An argument a tool does not know is an error.

## Rollout and rollback

Restart existing sessions after rendering the updated overlay so their server list contains the daemon alone.

Verify the chart's StatefulSet rollout, list the deployed server with `fastmcp list`, and confirm `claude mcp list` shows only agentihooks. Through the daemon, call `brain_kb_search` and read the namespaced arc resource `brain://brain/arc/{cluster_id}`; its upstream template is `brain://arc/{cluster_id}`. Keep the rollout incomplete until these checks succeed against the deployed service.

To go back to an earlier transport, `git revert` its merge on `dev`: the image is published again from there.

## Install — Kubernetes

The kernel ships a first-class Helm chart at `helm/mcp/`. Same pattern as the
other charts: depends on `tcc-k8s-service-template` v0.3.8, ships generic
defaults, accepts a per-env values overlay.

```bash
helm dep update helm/mcp
helm install agentibrain-mcp ./helm/mcp \
  -n <your-namespace> --create-namespace \
  -f your-overlay-values.yaml
```

Sample ArgoCD `Application` CR ships at
[`examples/argocd/dev/agentibrain-mcp.yaml.example`](../examples/argocd/dev/agentibrain-mcp.yaml.example).

### Optional — bring-your-own MCP-proxy chart

If your platform already standardises on a generic mcp-proxy chart for every
MCP server, the snippet below shows how to point that chart at the kernel
image instead of using `helm/mcp/`. Skip this section if you don't have such
a chart.

```yaml
spec:
  source:
    path: k8s/charts/mcp-proxy        # your generic mcp-proxy chart
    helm:
      valuesObject:
        tpl:
          fullnameOverride: mcp-agentibrain
          env:
            variables:
              BRAIN_API_URL: http://agentibrain-brain-api.<ns>.svc:8080
              EMBEDDINGS_URL: http://agentibrain-embeddings.<ns>.svc:8080
              INFERENCE_URL: http://<inference-gateway-ip>:8103
              KB_BRIEF_ROUTE: kb-brief
          app:
            image:
              repository: ghcr.io/the-cloud-clockwork/agentibrain-mcp
              tag: dev   # or latest
          secrets:
            external:
              secretName: mcps-secrets   # supplies KB_ROUTER_TOKEN, EMBEDDINGS_API_KEY, MCP_PROXY_API_KEY
```

Pod listens on port 8080. Expose as `ClusterIP` for in-cluster consumers (e.g. LiteLLM gateway).

## Wiring Claude Code (laptop)

After `docker compose up -d` from the repo root, the MCP server listens on
`http://localhost:8104/mcp`, without a key and for this machine only. Add it to
Claude Code's MCP config — typically `~/.claude/.mcp.json` or your
project-local `.mcp.json`:

```json
{
  "mcpServers": {
    "agentibrain": {
      "type": "http",
      "url": "http://localhost:8104/mcp"
    }
  }
}
```

Restart Claude Code, then verify the tools are wired:

```
/mcp                                # lists registered MCP servers
                                    # expect "agentibrain" with 10 tools
```

The tools appear in your tool surface as `mcp__agentibrain__<tool>`.

## Wiring Claude Code agent mode (Kubernetes)

For an in-cluster agent (brain-keeper, agenticore, or any agent pod that
ships Claude Code with `AGENT_MODE=true`), point at the MCP Service URL of
the chart you deployed in the previous section:

```json
{
  "mcpServers": {
    "agentibrain": {
      "type": "http",
      "url": "http://agentibrain-mcp.<your-namespace>.svc:8080/mcp",
      "headers": {
        "X-API-Key": "${MCP_PROXY_API_KEY}"
      }
    }
  }
}
```

The key comes from the K8s Secret backing `helm/mcp/values.yaml`'s
`secrets.external.secretName` (default `agentibrain-mcp-secrets`). Inject
it via `envFrom: secretRef:` on the agent pod, or mount it explicitly.

## Wiring through LiteLLM

Register `agentibrain` as an MCP server pointing at the in-cluster service URL. Bind it to the relevant unit (e.g. `tools-knowledge`) so agents see the tools as `mcp__<unit>__agentibrain-<tool>`.

GitOps path (in your `litellm-state` repo):
1. `servers/agentibrain.json` — server entry with `url: http://mcp-agentibrain.<ns>:8080/mcp`, `transport: http`, `auth_type: api_key`.
2. `teams/<team>.json` — add `agentibrain` to the team's server allowlist.
3. `units/<unit>.json` — add `agentibrain` under `servers` and list the tool names you want under `tools.agentibrain`.

Reconcile workflow handles the rest. After reconcile, restart `litellm-0` once so it refreshes its in-process MCP tool cache.

## Local dev

```bash
cd services/mcp
pip install -r requirements.txt && pip install --no-deps ../..
BRAIN_API_URL=http://localhost:8102 \
KB_ROUTER_TOKEN=... \
EMBEDDINGS_URL=http://localhost:18080 \
EMBEDDINGS_API_KEY=... \
MCP_AUTH_MODE=local \
python app/server.py    # http://localhost:8080/mcp
```

Tests: `pytest services/mcp/tests/` on Python 3.12 (needs `helm` on PATH). `services/mcp/tests/inventory.json` records the tools and their arguments; a change there is a change for every caller. The lint and the proxy of agentihooks: `tests/connector_host`. Transport authentication of a built image: `pytest services/mcp/image_tests --mcp-image=<image>` (needs Docker).
