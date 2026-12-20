# a0-mcp-plugin

[![CI](https://github.com/Malaga82/a0-mcp-plugin/actions/workflows/ci.yml/badge.svg)](https://github.com/Malaga82/a0-mcp-plugin/actions/workflows/ci.yml) [![A0 Lite Plugin](https://api.agent-zero.ai/lite/plugins/badge.svg?repo=malaga82/a0-mcp-plugin)](https://www.agent-zero.ai/p/lite/plugins/?repo=malaga82/a0-mcp-plugin)

MCP client plugin for [A0 Lite](https://www.agent-zero.ai): MCP servers
configured in `config.json` appear as tools of the model, named
`mcp_<server>_<tool>`.

- Stdio servers (local processes: `npx`, `uvx`, `python`, …) and remote
  streamable-HTTP servers.
- No dependencies: the client (`client.py`) is stdlib-only.
- A server that fails never blocks a turn; `/mcp` names its error.

## Configuration

Add to the `config.json` of any config root (closest root wins):

```json
{
  "mcp": {
    "servers": {
      "filesystem": {
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-filesystem", "/path/to/serve"]
      },
      "remote": {
        "url": "https://example.com/mcp",
        "headers": {"Authorization": "Bearer $MY_TOKEN"}
      }
    }
  }
}
```

This repo ships only `config.example.json` with placeholders — never commit a real `config.json` or `.env`. `$NAME` anywhere in a string (url, headers, command, args, env, cwd) is the
environment variable `NAME` (from `.env`, then the process environment; an
undefined variable becomes empty), so secrets stay out of `config.json`.
Optional per server: `enabled: false` (the server is skipped entirely),
`timeout` seconds per call (default 120; connecting and listing tools allow
30), `cwd` and `env` for stdio servers. A spec with `url` is an HTTP server
(it wins if both are set); a spec with neither `url` nor `command` is skipped.
The map may also be spelled `mcpServers`, or `mcp` itself may be the map.

## Connection lifecycle

Servers connect in the background at boot, so the first turn already has their
tools. A server configured after boot (or never tried) is connected before the
next turn, and `/mcp` triggers a connection attempt too. A server that fails
to start, answer `initialize`, or list tools is recorded with its error and
not retried until `/mcp reconnect`. A server that dies mid-call is forgotten
and reconnected before the next turn; the failed call itself is never retried
(side effects). Tool names are sanitized to `mcp_<server>_<tool>` (characters
outside `[A-Za-z0-9_-]` become `_`, capped at 64 chars; collisions get a `_2`,
`_3`, … suffix so both stay reachable), carrying the server's own description
(prefixed `[MCP <server>]`) and input schema. For stdio servers, death/call
errors include the tail of the server's stderr.

## Commands

- `/mcp` — servers, state, tools, errors (`status`, `servers` and `list`
  are aliases).
- `/mcp tools` — connect, then show the same status (tools listed per server).
- `/mcp reconnect` — disconnect all and connect again (after a config edit;
  no `/reload` needed). Servers removed from the config are dropped.

## Install

This folder is plugin `local/a0_mcp`. Installed here by symlink into the
global config root (like `local/a0_hermes_memory`):

```sh
git clone https://github.com/Malaga82/a0-mcp-plugin.git
ln -s "$PWD/a0-mcp-plugin" \
      ~/.a0lite/config/.a0lite/plugins/local/a0_mcp
```

A copy works too: put the folder at
`~/.a0lite/config/.a0lite/plugins/local/a0_mcp` instead of the symlink.
Then `/reload` (or restart) and `/mcp`.

## Limits

- Tools only — no MCP resources, prompts, roots, sampling or elicitation. A
  server-to-client `ping` is answered; any other server request gets a
  JSON-RPC error answer.
- Tool results are flattened to text: text parts joined, `resource` content by
  its text, other content types as JSON, and `structuredContent` when there
  are no content parts (an empty result becomes a note). Image/audio results
  become a note with mime type and base64 size instead of data (the model
  cannot receive them as tool results). A result with `isError: true` is
  reported as a failed tool call.
- HTTP uses one POST per message; the server-to-client GET stream is not
  opened.
- MCP tools run without asking, like every A0 Lite tool — only configure
  servers you trust.

## Tests

```sh
python3 -m unittest tests.test_mcp
```

Covers the pure helpers plus a fake MCP server over stdio and HTTP.
