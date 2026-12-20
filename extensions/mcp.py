"""MCP support: servers in the `mcp.servers` config become tools of the model.

Each server's tools are registered as `mcp_<server>_<tool>` with the server's
own schema and description. Servers connect lazily (at the first turn after
boot, in the background), a server that fails is named by `/mcp` and never
blocks a turn, and its tools come back after `/mcp reconnect`.
"""

import asyncio
import os
import re

from core import config, ui
from core.commands import command
from core.extensions import Call, after, before

from extensions.tools import Result, Tool

try:
    from ..client import HttpClient, StdioClient, TransportError, format_result, sanitize
except ImportError:  # loaded outside a package: find client.py next to extensions/
    import importlib.util
    from pathlib import Path

    _spec = importlib.util.spec_from_file_location(
        "a0_mcp_client", Path(__file__).resolve().parent.parent / "client.py")
    _module = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_module)
    HttpClient, StdioClient, TransportError = _module.HttpClient, _module.StdioClient, _module.TransportError
    format_result, sanitize = _module.format_result, _module.sanitize

clients: dict[str, object] = {}
errors: dict[str, str] = {}
attempted: set[str] = set()
server_tools: dict[str, list[str]] = {}
cache: dict[str, Tool] = {}
_lock: asyncio.Lock | None = None


def _get_lock() -> asyncio.Lock:
    global _lock
    return _lock or (_lock := asyncio.Lock())


def specs() -> dict[str, dict]:
    """The configured servers: `mcp.servers` (or `mcpServers`, or `mcp` itself) in config.json.

    A spec is stdio (`command`, `args`, `env`, `cwd`) or HTTP (`url`, `headers`),
    with optional `enabled: false` and `timeout` seconds per call. `$NAME` in a
    string is the environment variable NAME, as everywhere in the config.
    """
    raw = config.load().get("mcp") or {}
    if not isinstance(raw, dict):
        return {}
    servers = raw.get("servers") or raw.get("mcpServers") or raw
    found = {}
    for name, spec in (servers.items() if isinstance(servers, dict) else []):
        if not isinstance(spec, dict) or spec.get("enabled") is False:
            continue
        def resolve(value):
            # $NAME anywhere in the string (config.resolve only expands a whole-string $NAME)
            if not isinstance(value, str):
                return value
            env = {**config.env(), **os.environ}
            return re.sub(r"\$([A-Za-z_][A-Za-z0-9_]*)", lambda m: env.get(m.group(1), ""), value)
        clean: dict = {}
        if spec.get("url"):
            clean = {"url": resolve(str(spec["url"])),
                     "headers": {k: resolve(str(v)) for k, v in (spec.get("headers") or {}).items()}}
        elif spec.get("command"):
            clean = {"command": resolve(str(spec["command"])),
                     "args": [resolve(str(a)) for a in spec.get("args") or []],
                     "env": {k: resolve(str(v)) for k, v in (spec.get("env") or {}).items()}}
            if spec.get("cwd"):
                clean["cwd"] = resolve(str(spec["cwd"]))
        if clean:
            if spec.get("timeout"):
                clean["timeout"] = float(spec["timeout"])
            found[str(name)] = clean
    return found


def _make(name: str, spec: dict):
    if "url" in spec:
        return HttpClient(name, spec["url"], spec.get("headers"), spec.get("timeout", 120.0))
    return StdioClient(name, spec["command"], spec.get("args"), spec.get("env"),
                       spec.get("cwd"), spec.get("timeout", 120.0))


async def _drop(name: str) -> None:
    for tool_name in server_tools.pop(name, []):
        cache.pop(tool_name, None)
    if client := clients.pop(name, None):
        try:
            await client.close()
        except Exception:
            pass


async def _connect(name: str, spec: dict) -> None:
    client = _make(name, spec)
    await client.start()
    try:
        await client.initialize()
        definitions = await client.list_tools()
    except Exception:
        try:
            await client.close()
        except Exception:
            pass
        raise
    clients[name] = client
    names = []
    for definition in definitions:
        if not definition.get("name"):
            continue
        tool_name = sanitize(name, definition["name"])
        for suffix in range(2, 100):  # two servers, or one server twice: keep both reachable
            if tool_name not in cache:
                break
            tool_name = sanitize(name, definition["name"])[:56] + f"_{suffix}"
        cache[tool_name] = Tool(
            tool_name,
            f"[MCP {name}] {definition.get('description') or definition['name']}",
            definition.get("inputSchema") or {"type": "object", "properties": {}},
            _run(name, client, definition["name"]),
        )
        names.append(tool_name)
    server_tools[name] = names
    errors.pop(name, None)


def _run(server: str, client, tool: str):
    async def run(**arguments):
        try:
            text, is_error = format_result(await client.call_tool(tool, arguments))
        except TransportError as e:  # the server is gone: forget it, the next turn reconnects
            errors[server] = str(e)
            clients.pop(server, None)
            attempted.discard(server)
            for tool_name in server_tools.pop(server, []):
                cache.pop(tool_name, None)
            return Result(f"Error: {e}", ok=False)
        except Exception as e:  # an RPC error from the server: the call failed, the server stays
            return Result(f"Error: MCP {server}/{tool}: {e}", ok=False)
        return Result(text, ok=not is_error)

    return run


async def _ensure_locked() -> None:
    wanted = specs()
    for name in list(clients):
        if name not in wanted:
            await _drop(name)
            attempted.discard(name)
    for name, spec in wanted.items():
        if name in clients or name in attempted:
            continue
        attempted.add(name)
        try:
            await _connect(name, spec)
        except Exception as e:
            errors[name] = str(e)


async def ensure() -> None:
    """Connect every configured server not yet tried; failures are kept for `/mcp`."""
    async with _get_lock():
        await _ensure_locked()


def _pending() -> bool:
    return any(name not in clients and name not in attempted for name in specs())


@after("core.kernel.start")
def started(call: Call) -> None:
    """Servers connect in the background at boot, so the first turn already has their tools."""
    if specs():
        try:
            asyncio.get_running_loop().create_task(ensure())
        except RuntimeError:
            pass


@before("extensions.agent.turn")
async def turn(call: Call) -> None:
    """A server configured after boot (or one that failed) is tried before the model is asked."""
    if _pending():
        await ensure()


@after("extensions.tools.list_tools")
def tools(call: Call) -> None:
    call.result.update(cache)
    if _pending():
        try:
            asyncio.get_running_loop().create_task(ensure())
        except RuntimeError:
            pass


def _status() -> str:
    wanted = specs()
    if not wanted:
        return ('No MCP servers configured. Add to config.json:\n'
                '  "mcp": {"servers": {"name": {"command": "...", "args": [...]}}}\n'
                'then /mcp reconnect. See the mcp skill or the plugin README.')
    lines = []
    for name in wanted:
        if name in clients:
            server = clients[name].server_info
            lines.append(f"{name}: connected" + (f" ({server.get('name')} {server.get('version')})" if server else ""))
            lines += [f"  {tool}" for tool in server_tools.get(name, [])] or ["  (no tools)"]
        elif name in errors:
            lines.append(f"{name}: failed: {errors[name]}")
        else:
            lines.append(f"{name}: not tried yet")
    return "\n".join(lines)


@command("mcp", "MCP servers: status, tools, reconnect",
         options={"status": "Servers and their tools", "tools": "Only the tools",
                  "reconnect": "Disconnect all and connect again"})
async def mcp(args: str) -> None:
    action = (args.split() or ["status"])[0]
    if action == "reconnect":
        async with _get_lock():
            for name in list(clients):
                await _drop(name)
            attempted.clear()
            await _ensure_locked()
        ui.write(_status())
    elif action == "tools":
        await ensure()
        await mcp("status")
    elif action in ("status", "servers", "list"):
        await ensure()
        ui.write(_status())
    else:
        raise ValueError(f"/mcp {action} is not known: status, tools, reconnect")
