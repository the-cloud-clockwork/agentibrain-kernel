---
title: MCP Server
parent: Reference
nav_order: 2
---

# Brain MCP server

The kernel ships an MCP server — `agentibrain-mcp` — that exposes brain + KB retrieval tools to agents. It lives in `services/mcp/` and is the canonical retrieval surface. Agents do not query Postgres, Obsidian, or the inference-gateway directly; they call these tools.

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

Tool source: `services/mcp/app/tools/`. `brain_ingest` and `brain_tick` write; every other tool carries the read only hint.

## Resources and prompt

| Address | Content |
|---|---|
| `brain://feed` | The live feed, as `brain_feed` answers it |
| `brain://arc/{cluster_id}` | The preview of one arc, as `brain_get_arc` answers it |
| `brain://vault/{path}` | The text of one vault file, cut at 100,000 bytes with a note when it was longer |

A read that brain-api refuses is an error that names the next step. A path that leaves the vault is refused before brain-api is asked. The prompt `recall` takes a `query` and an optional `project` and tells an agent how to search, open and report what the brain holds.

`kb_dispatch` and `kb_converse` are Phase 2 — they need bundle + theme assembler packages that currently live in the upstream `artifact-store` MCP.

## Image

`ghcr.io/the-cloud-clockwork/agentibrain-mcp:dev`

Built from `services/mcp/Dockerfile` by the kernel `docker-build` workflow on every push to `dev` (→ `:dev`).

## Runtime

One Python process on FastMCP 4 serves streamable HTTP on `/mcp`, port 8080. `/ping` returns `pong` and needs no key. `app/server.py` holds `build_server`, which composes the tools, resources and prompt, and `main`, which runs it. It is the second reference server for the FastMCP manifesto of agentihooks, after the shared agentihooks server, and passes the same lint in CI.

`/sse` is gone. A client that still names it moves to `/mcp` with the transport `http`.

Required env vars:

| Var | Purpose |
|---|---|
| `BRAIN_API_URL` | agentibrain-brain-api service base URL |
| `KB_ROUTER_TOKEN` | bearer for brain-api |
| `EMBEDDINGS_URL` | agentibrain-embeddings service base URL |
| `EMBEDDINGS_API_KEY` | bearer for embeddings — same token the kernel-internal services use |
| `INFERENCE_URL` | inference-gateway endpoint (used by `kb_brief`) |
| `BRAIN_BRIEF_MODEL` | model name `kb_brief` asks the inference-gateway for |
| `MCP_PROXY_API_KEY` | the key a caller sends in `X-API-Key`; an `Authorization` header counts for nothing |
| `MCP_AUTH_MODE` | `required` (image default, set by the chart): refuse to start without `MCP_PROXY_API_KEY`. `local` (set by Compose): the key is optional, and enforced when it is set. Any other word refuses to start |
| `MCP_PROXY_PORT`, `MCP_PROXY_STATELESS` | port, 8080; `false` keeps a session for each client, `true` by default |

Auth is two-layered:
1. The server authenticates the caller (LiteLLM gateway) with `MCP_PROXY_API_KEY`.
2. The tools authenticate themselves to brain-api + embeddings with their own bearer tokens. The inbound key is never sent there.

A request holds at most 16 MiB; a larger document goes to `brain_ingest` in parts. An argument a tool does not know is an error.

## Rollout and rollback

The brain overlay enables the [`brain` connector](CONNECTOR.md) and registers no separate MCP server. Sessions reach the brain through the shared agentihooks daemon. Set `BRAIN_MCP_URL` in the daemon's environment to the deployed service, its cluster address for a daemon inside the cluster and its gateway route for one outside, and supply `MCP_PROXY_API_KEY` through the deployment's secret reference. The portable overlay supplies neither a deployment address nor a key. Restart existing sessions after rendering the updated overlay so their server list contains the daemon alone.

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
`http://localhost:8104/mcp`. Add it to Claude Code's MCP config — typically
`~/.claude/.mcp.json` or your project-local `.mcp.json`:

```json
{
  "mcpServers": {
    "agentibrain": {
      "url": "http://localhost:8104/mcp",
      "headers": {
        "X-API-Key": "${MCP_PROXY_API_KEY}"
      }
    }
  }
}
```

Get the bearer value from `.env` (generated by `local/bootstrap.sh`):

```bash
grep ^MCP_PROXY_API_KEY .env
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
      "url": "http://agentibrain-mcp.<your-namespace>.svc:8080/mcp",
      "headers": {
        "X-API-Key": "${MCP_PROXY_API_KEY}"
      }
    }
  }
}
```

The bearer comes from the K8s Secret backing `helm/mcp/values.yaml`'s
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
pip install -r requirements.txt
BRAIN_API_URL=http://localhost:8102 \
KB_ROUTER_TOKEN=... \
EMBEDDINGS_URL=http://localhost:18080 \
EMBEDDINGS_API_KEY=... \
MCP_AUTH_MODE=local \
python app/server.py    # http://localhost:8080/mcp
```

Tests: `pytest services/mcp/tests/` on Python 3.12 (needs `helm` on PATH). `services/mcp/tests/inventory.json` records the tools and their arguments; a change there is a change for every caller. The lint and the proxy of agentihooks: `tests/connector_host`. Transport authentication of a built image: `pytest services/mcp/image_tests --mcp-image=<image>` (needs Docker).
