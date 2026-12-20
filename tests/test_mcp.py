"""Stdlib-only tests for ../client.py: pure helpers, stdio, HTTP, failure paths."""

import asyncio
import importlib.util
import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("a0_mcp_client", ROOT / "client.py")
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)

sys.path.insert(0, str(ROOT / "tests"))
from fake_server import handle as fake_handle  # noqa: E402


class Helpers(unittest.TestCase):
    def test_sanitize(self):
        self.assertEqual(client.sanitize("my.server", "do/thing"), "mcp_my_server_do_thing")
        self.assertLessEqual(len(client.sanitize("s" * 40, "t" * 40)), 64)

    def test_format_result(self):
        text, err = client.format_result({"content": [{"type": "text", "text": "hi"}]})
        self.assertEqual((text, err), ("hi", False))
        text, err = client.format_result({"structuredContent": {"a": 1}})
        self.assertEqual((text, err), ('{"a": 1}', False))
        text, err = client.format_result({"content": [{"type": "image", "mimeType": "image/png", "data": "AAAA"}], "isError": True})
        self.assertIn("image content omitted", text)
        self.assertTrue(err)


class Stdio(unittest.IsolatedAsyncioTestCase):
    async def test_roundtrip(self):
        server = client.StdioClient("fake", sys.executable, [str(ROOT / "tests" / "fake_server.py")])
        await server.start()
        try:
            await server.initialize()
            tools = await server.list_tools()
            self.assertEqual([t["name"] for t in tools], ["echo", "fail"])
            text, err = client.format_result(await server.call_tool("echo", {"text": "ciao"}))
            self.assertEqual((text, err), ("echo:ciao", False))
            text, err = client.format_result(await server.call_tool("fail", {}))
            self.assertEqual((text, err), ("boom", True))
        finally:
            await server.close()

    async def test_dead_server(self):
        server = client.StdioClient("dead", sys.executable, ["-c", "import sys; sys.stderr.write('nope\\n'); sys.exit(3)"])
        await server.start()
        try:
            with self.assertRaises(client.TransportError) as raised:
                await server.initialize()
            self.assertIn("nope", str(raised.exception))
        finally:
            await server.close()

    async def test_missing_command(self):
        server = client.StdioClient("gone", "/nonexistent/mcp-server-binary")
        with self.assertRaises(client.TransportError):
            await server.start()


class HttpHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        message = json.loads(self.rfile.read(length) or b"{}")
        answer = fake_handle(message)
        if answer is None:
            self.send_response(202)
            self.end_headers()
            return
        body = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Mcp-Session-Id", "test-session")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class Http(unittest.IsolatedAsyncioTestCase):
    async def test_roundtrip(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), HttpHandler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            server = client.HttpClient("fake", f"http://127.0.0.1:{httpd.server_address[1]}/mcp")
            await server.initialize()
            self.assertEqual(server.session_id, "test-session")
            self.assertEqual([t["name"] for t in await server.list_tools()], ["echo", "fail"])
            text, err = client.format_result(await server.call_tool("echo", {"text": "http"}))
            self.assertEqual((text, err), ("echo:http", False))
        finally:
            httpd.shutdown()
            await server.close()


if __name__ == "__main__":
    unittest.main()
