"""Minimal MCP client: stdio and streamable HTTP transports, stdlib only.

Implements the parts a tool consumer needs: initialize, tools/list, tools/call.
Nothing here knows about A0 Lite, so it is testable on its own (see tests/).
"""

import asyncio
import json
import os
import re
import urllib.error
import urllib.request
from collections import deque

PROTOCOL = "2025-03-26"
CLIENT_INFO = {"name": "a0lite-mcp", "version": "0.1.0"}
CONNECT_TIMEOUT = 30.0
CALL_TIMEOUT = 120.0


class McpError(Exception):
    """The server answered with a JSON-RPC error."""


class TransportError(McpError):
    """The server could not be reached, died, or did not answer in time."""


def sanitize(server: str, tool: str) -> str:
    """An A0 tool name for an MCP tool: mcp_<server>_<tool>, provider-safe."""
    name = re.sub(r"[^A-Za-z0-9_-]", "_", f"mcp_{server}_{tool}").strip("_")
    return name[:64].rstrip("_") or "mcp_tool"


def format_result(result: dict) -> tuple[str, bool]:
    """An MCP tools/call result as (text for the model, is_error).

    Image and audio content cannot ride a tool result back to the model in
    A0 Lite, so they become a note naming the kind and size instead of data.
    """
    parts = []
    for item in result.get("content") or []:
        kind = item.get("type")
        if kind == "text":
            parts.append(item.get("text", ""))
        elif kind in ("image", "audio"):
            data = item.get("data") or ""
            parts.append(f"[MCP {kind} content omitted: {item.get('mimeType', '?')}, {len(data)} base64 chars]")
        elif kind == "resource":
            resource = item.get("resource") or {}
            parts.append(resource.get("text") or json.dumps(resource))
        else:
            parts.append(json.dumps(item))
    if not parts and result.get("structuredContent") is not None:
        parts.append(json.dumps(result["structuredContent"]))
    return "\n".join(parts) or "[MCP tool returned no content]", bool(result.get("isError"))


class Client:
    """JSON-RPC plumbing shared by both transports."""

    def __init__(self, name: str, timeout: float = CALL_TIMEOUT):
        self.name = name
        self.timeout = timeout
        self.protocol = PROTOCOL
        self.server_info: dict = {}
        self._next = 0

    async def start(self) -> None:  # connect the transport
        raise NotImplementedError

    async def close(self) -> None:
        raise NotImplementedError

    async def request(self, method: str, params: dict, timeout: float | None = None) -> dict:
        raise NotImplementedError

    async def notify(self, method: str, params: dict) -> None:
        raise NotImplementedError

    def _payload(self, method: str, params: dict | None = None) -> dict:
        self._next += 1
        message = {"jsonrpc": "2.0", "id": self._next, "method": method}
        if params is not None:
            message["params"] = params
        return message

    @staticmethod
    def _unwrap(message: dict, method: str) -> dict:
        if message.get("error"):
            error = message["error"]
            raise McpError(f"{method} failed: {error.get('message') or error}")
        return message.get("result") or {}

    async def initialize(self) -> None:
        result = await self.request("initialize", {
            "protocolVersion": self.protocol,
            "capabilities": {},
            "clientInfo": CLIENT_INFO,
        }, timeout=CONNECT_TIMEOUT)
        self.protocol = result.get("protocolVersion") or self.protocol
        self.server_info = result.get("serverInfo") or {}
        await self.notify("notifications/initialized", {})

    async def list_tools(self) -> list[dict]:
        tools, cursor = [], None
        while True:
            params = {"cursor": cursor} if cursor else {}
            result = await self.request("tools/list", params, timeout=CONNECT_TIMEOUT)
            tools += result.get("tools") or []
            if not (cursor := result.get("nextCursor")):
                return tools

    async def call_tool(self, name: str, arguments: dict) -> dict:
        return await self.request("tools/call", {"name": name, "arguments": arguments}, timeout=self.timeout)


class StdioClient(Client):
    """An MCP server as a local process, newline-delimited JSON-RPC on its stdio."""

    def __init__(self, name: str, command: str, args: list[str] | None = None, env: dict | None = None,
                 cwd: str | None = None, timeout: float = CALL_TIMEOUT):
        super().__init__(name, timeout)
        self.command, self.args = command, list(args or [])
        self.env, self.cwd = dict(env or {}), cwd or None
        self.process: asyncio.subprocess.Process | None = None
        self.pending: dict[int, asyncio.Future] = {}
        self.stderr: deque[str] = deque(maxlen=50)
        self._reader: asyncio.Task | None = None
        self._drainer: asyncio.Task | None = None

    def _dead(self, why: str) -> TransportError:
        tail = "\n".join(list(self.stderr)[-5:])
        return TransportError(f"MCP server {self.name!r} {why}" + (f"; stderr: {tail}" if tail else ""))

    async def start(self) -> None:
        try:
            self.process = await asyncio.create_subprocess_exec(
                self.command, *self.args,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=self.cwd, env={**os.environ, **self.env},
                limit=16 * 1024 * 1024,
            )
        except OSError as e:
            raise TransportError(f"MCP server {self.name!r} cannot start {self.command!r}: {e}") from e
        self._reader = asyncio.create_task(self._read())
        self._drainer = asyncio.create_task(self._drain())

    async def _drain(self) -> None:
        try:
            async for line in self.process.stderr:
                self.stderr.append(line.decode("utf-8", "replace").rstrip())
        except Exception:
            pass

    async def _fail_pending(self, error: Exception) -> None:
        for future in self.pending.values():
            if not future.done():
                future.set_exception(error)
        self.pending.clear()

    async def _read(self) -> None:
        try:
            async for line in self.process.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except ValueError:
                    continue  # a server writing prose on stdout is not speaking MCP; ignore it
                mid, method = message.get("id"), message.get("method")
                if mid is not None and method:  # a request from the server (ping, roots, ...)
                    await self._answer(message)
                elif mid is not None and mid in self.pending:
                    future = self.pending.pop(mid)
                    if not future.done():
                        future.set_result(message)
                # notifications from the server: nothing a tool consumer must do
        except Exception as e:
            await self._fail_pending(self._dead(f"reader failed: {e}"))
            return
        await self._fail_pending(self._dead(f"exited with code {self.process.returncode}"))

    async def _answer(self, message: dict) -> None:
        reply = {"jsonrpc": "2.0", "id": message["id"]}
        if message.get("method") == "ping":
            reply["result"] = {}
        else:
            reply["error"] = {"code": -32601, "message": f"client does not handle {message['method']}"}
        await self._write(reply)

    async def _write(self, message: dict) -> None:
        if not self.process or self.process.returncode is not None:
            raise self._dead("is not running")
        self.process.stdin.write((json.dumps(message) + "\n").encode())
        await self.process.stdin.drain()

    async def request(self, method: str, params: dict, timeout: float | None = None) -> dict:
        message = self._payload(method, params)
        future = asyncio.get_running_loop().create_future()
        self.pending[message["id"]] = future
        try:
            await self._write(message)
            reply = await asyncio.wait_for(future, timeout or self.timeout)
        except asyncio.TimeoutError:
            self.pending.pop(message["id"], None)
            raise TransportError(f"MCP server {self.name!r} did not answer {method} in {timeout or self.timeout:g}s") from None
        except TransportError:
            self.pending.pop(message["id"], None)
            raise
        return self._unwrap(reply, method)

    async def notify(self, method: str, params: dict) -> None:
        try:
            await self._write({"jsonrpc": "2.0", "method": method, "params": params})
        except TransportError:
            pass  # a failed initialized notification is caught by the next request

    async def close(self) -> None:
        for task in (self._reader, self._drainer):
            if task and not task.done():
                task.cancel()
        if self.process and self.process.returncode is None:
            self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), 5)
            except asyncio.TimeoutError:
                self.process.kill()
                await self.process.wait()
        self.process = None


class HttpClient(Client):
    """A remote MCP server over streamable HTTP: one POST per JSON-RPC message.

    Responses may be plain JSON or an SSE stream; the answer is the message
    whose id matches. The long-lived GET stream for server notifications is
    not opened: a tool consumer does not need it.
    """

    def __init__(self, name: str, url: str, headers: dict | None = None, timeout: float = CALL_TIMEOUT):
        super().__init__(name, timeout)
        self.url = url
        self.headers = dict(headers or {})
        self.session_id: str | None = None

    async def start(self) -> None:
        pass  # stateless until the first POST

    def _post(self, message: dict, timeout: float) -> tuple[dict | None, dict]:
        request = urllib.request.Request(self.url, data=json.dumps(message).encode(), method="POST")
        request.add_header("Content-Type", "application/json")
        request.add_header("Accept", "application/json, text/event-stream")
        for key, value in self.headers.items():
            request.add_header(key, str(value))
        if self.session_id:
            request.add_header("Mcp-Session-Id", self.session_id)
        if message["method"] != "initialize":
            request.add_header("MCP-Protocol-Version", self.protocol)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return self._parse(response, message.get("id")), dict(response.headers.items())
        except urllib.error.HTTPError as e:
            raise TransportError(f"MCP server {self.name!r} answered HTTP {e.code} for {message['method']}: {e.read()[:200]!r}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise TransportError(f"MCP server {self.name!r} at {self.url} is not reachable: {e}") from e

    @staticmethod
    def _parse(response, mid) -> dict | None:
        body = response.read().decode("utf-8", "replace")
        if "text/event-stream" not in (response.headers.get("Content-Type") or ""):
            return json.loads(body) if body.strip() else None
        found, data = None, []
        for line in [*body.splitlines(), ""]:
            if line.startswith("data:"):
                data.append(line[5:].strip())
            elif data:
                try:
                    parsed = json.loads("\n".join(data))
                except ValueError:
                    parsed = None
                if isinstance(parsed, dict) and (mid is None or parsed.get("id") == mid):
                    found = parsed
                data = []
        return found

    async def request(self, method: str, params: dict, timeout: float | None = None) -> dict:
        message = self._payload(method, params)
        wait = timeout or self.timeout
        reply, headers = await asyncio.to_thread(self._post, message, wait + 5)
        if session := next((v for k, v in headers.items() if k.lower() == "mcp-session-id"), None):
            self.session_id = session
        if reply is None:
            raise TransportError(f"MCP server {self.name!r} gave no answer to {method}")
        return self._unwrap(reply, method)

    async def notify(self, method: str, params: dict) -> None:
        try:
            _, headers = await asyncio.to_thread(
                self._post, {"jsonrpc": "2.0", "method": method, "params": params}, CONNECT_TIMEOUT + 5)
            if session := next((v for k, v in headers.items() if k.lower() == "mcp-session-id"), None):
                self.session_id = session
        except Exception:
            pass  # a failed initialized notification is caught by the next request

    async def close(self) -> None:
        self.session_id = None
