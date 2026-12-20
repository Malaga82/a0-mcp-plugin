# a0-mcp-plugin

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

This repo ships only `config.example.json` with placeholders — never commit a real `config.json` or `.env`. `$NAME` is the environment variable `NAME` (from `.env`), so secrets stay out
of `config.json`. Optional per server: `enabled: false`, `timeout` seconds per
call (default 120), `cwd` and `env` for stdio servers. The map may also be
spelled `mcpServers`.

## Commands

- `/mcp` — servers, state, tools, errors.
- `/mcp tools` — connect, then list.
- `/mcp reconnect` — disconnect all and connect again (after a config edit;
  no `/reload` needed).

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

Tools only — no MCP resources, prompts, roots, sampling or elicitation.
Image/audio tool results become a note (the model cannot receive them as tool
results). HTTP uses one POST per message; the server-to-client GET stream is
not opened. A failed call is never retried automatically (side effects);
the server reconnects before the next turn. MCP tools run without asking,
like every A0 Lite tool — only configure servers you trust.

## Tests

```sh
python3 -m unittest tests.test_mcp
```

Covers the pure helpers plus a fake MCP server over stdio and HTTP.
