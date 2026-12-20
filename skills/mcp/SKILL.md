---
name: mcp
description: MCP servers configured for A0 Lite appear as tools named mcp_<server>_<tool>. Use when a task needs an external MCP server's tools, when configuring a new MCP server, or when an mcp_* tool fails or is missing.
---

# MCP servers in A0 Lite

External MCP servers configured in `config.json` are connected by the
`local/a0_mcp` plugin. Each server tool becomes a model tool named
`mcp_<server>_<tool>` with the server's own description and argument schema
(non-name characters become `_`, names are capped at 64 characters).

## Configuration

In the `config.json` of a config root (closest wins, like every setting):

```json
{
  "mcp": {
    "servers": {
      "filesystem": {
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-filesystem", "/path/to/serve"]
      },
      "sqlite": {
        "command": "uvx",
        "args": ["mcp-server-sqlite", "--db-path", "/path/to/db.sqlite"]
      },
      "remote": {
        "url": "https://example.com/mcp",
        "headers": {"Authorization": "Bearer $MY_TOKEN"}
      }
    }
  }
}
```

- A spec with `url` is a streamable-HTTP server; a spec with `command` is a
  local process over stdio (`cwd` and `env` are optional).
- `enabled: false` parks a server. `timeout` (seconds) changes the per-call
  limit (default 120); connecting and listing tools allow 30.
- `$NAME` anywhere in a string (for example `Bearer $MY_TOKEN`) is the
  environment variable `NAME` (from `.env`), so secrets stay out of `config.json`.
- The `servers` key may also be spelled `mcpServers`, and `mcp` itself may be
  the server map.

## Commands

- `/mcp` — servers, connection state, tools, and the error of a failed one.
- `/mcp tools` — the same, tried connecting first.
- `/mcp reconnect` — disconnect everything and connect again, for instance
  after editing the configuration. Config edits alone need no `/reload`.

Servers connect in the background at boot and are retried before a turn if
never tried. A server that fails to start, answer, or list tools never blocks
a turn: it is simply absent, and `/mcp` names the error. A server that dies
mid-call is forgotten and reconnected before the next turn; the failed call
itself is not retried, because a tool call may have side effects.

## Limits

- Tools only: MCP resources, prompts, roots, sampling and elicitation are not
  implemented; a server asking for them gets an error answer (except `ping`).
- Image and audio tool results cannot ride a tool result in A0 Lite; the model
  receives a note with the mime type and size instead of the data.
- HTTP servers are spoken to with one POST per message (JSON or SSE reply).
  The server-to-client GET stream is not opened.
- MCP tools run without asking the user, like every A0 Lite tool. A server is
  code that runs with the user's permissions: only configure servers you trust.

## When a tool is missing or fails

Run `/mcp` (or `$A0LITE mcp`): a failed server shows its error there, with the
tail of the server's stderr for stdio servers. Fix the configuration, then
`/mcp reconnect`.
