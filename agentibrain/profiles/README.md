# profiles/

Agentihooks profile overlays owned by the brain.

| Profile | Purpose |
|---|---|
| `brain` | Generic brain overlay — adds marker emission rules (@lesson / @milestone / @signal / @decision) and broadcast protocol. Chainable on top of any base profile. |
| `brain-keeper` | Full behavioral profile for the brain-keeper agent itself. |

## Consumption

`agentihooks-bundle` clones these at install time instead of hosting its own
copies. See the top-level README for the full install pattern.

## What lives here

- `brain/CLAUDE.md` is a contract of at most 800 characters. The sections it names, for tools, markers and what a session is told, are the rules in `brain/.claude/rules/`; `brain/doctrine.yaml` describes them for a home that reads on demand. A home that does not loads them all at start.
- `brain/enforcements.json` keeps the tool-usage reminder active during autonomous runs.
- `brain/.claude/skills/brain-memory/` — the skill agents follow to write markers, ingest documents and search the brain.
- `brain/profile.yml` — overlay metadata + activation conditions.
- `brain-keeper/CLAUDE.md` — keeper agent behavioral guide.
- `brain-keeper/profile.yml` — keeper profile metadata.
