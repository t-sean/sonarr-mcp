import asyncio
import json
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch

import requests
import uvicorn
from fastmcp import Client
from fastmcp.exceptions import ToolError

import tools


def response(data=None, status=200):
    result = Mock()
    result.status_code = status
    result.content = b"" if data is None else json.dumps(data).encode()
    result.json.return_value = data
    return result


class SonarrRequestTests(unittest.TestCase):
    @patch("tools.requests.request")
    def test_request_timeout_and_successful_results(self, request):
        request.return_value = response({"records": [], "page": 1})
        self.assertEqual(tools.get_download_queue(1)["records"], [])
        self.assertEqual(request.call_args.kwargs["timeout"], (3.05, 20))
        request.return_value = response([{"id": 42, "title": "Example"}])
        self.assertEqual(tools.lookup_series("Example")[0]["seriesId"], 42)
        request.return_value = response({"status": "queued"})
        self.assertEqual(tools.download_episodes([4]), "queued")
        request.return_value = response(status=204)
        self.assertEqual(tools.clear_download_queue_items([7]), {"success": True})

    @patch("tools.requests.request")
    def test_all_tools_propagate_upstream_timeout_without_retry(self, request):
        request.side_effect = requests.exceptions.ReadTimeout("private URL")
        calls = [
            lambda: tools.get_download_queue(1),
            lambda: tools.clear_download_queue_items([1]),
            lambda: tools.download_episodes([1]),
            lambda: tools.download_series(1, None),
            lambda: tools.lookup_series("example"),
            lambda: tools.get_episodes_by_series(1),
            lambda: tools.delete_episode_files([1]),
        ]
        for call in calls:
            with self.subTest(call=call):
                request.reset_mock()
                with self.assertRaisesRegex(ToolError, "request timed out") as caught:
                    call()
                self.assertNotIn("private URL", str(caught.exception))
                self.assertEqual(request.call_count, 1)

    @patch("tools.requests.request")
    def test_http_and_invalid_response_errors_are_not_empty_successes(self, request):
        error_response = response(status=401)
        error_response.raise_for_status.side_effect = requests.HTTPError(
            "secret", response=error_response
        )
        request.return_value = error_response
        with self.assertRaisesRegex(ToolError, "HTTP 401"):
            tools.lookup_series("example")
        request.return_value = response({"unexpected": "object"})
        with self.assertRaisesRegex(ToolError, "expected a JSON array"):
            tools.get_episodes_by_series(1)
        with self.assertRaisesRegex(ToolError, "expected a records array"):
            tools.get_download_queue(1)
        request.return_value = response()
        with self.assertRaisesRegex(ToolError, "empty response"):
            tools.get_download_queue(1)
        request.return_value = response({"ok": True})
        request.return_value.json.side_effect = ValueError("invalid")
        with self.assertRaisesRegex(ToolError, "invalid JSON"):
            tools.lookup_series("example")
        request.return_value = response({})
        with self.assertRaisesRegex(ToolError, "check Sonarr before retrying"):
            tools.download_episodes([1])

    def test_invalid_timeout_configuration(self):
        for value in ("0", "-1", "nan", "inf"):
            with self.subTest(value=value), patch.dict("os.environ", {"TEST_TIMEOUT": value}):
                with self.assertRaises(ValueError):
                    tools._timeout_setting("TEST_TIMEOUT", "20")


class MCPTimeoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_slow_sonarr_returns_mcp_error(self):
        class SlowHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                time.sleep(0.3)
                try:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{"records":[]}')
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

            def log_message(self, format, *args):
                pass

        sonarr = ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
        sonarr_thread = threading.Thread(target=sonarr.serve_forever, daemon=True)
        sonarr_thread.start()
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(tools.mcp.http_app(), log_level="critical"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                await asyncio.sleep(0.01)
            self.assertTrue(server.started, "MCP HTTP server failed to start")
            with patch.object(tools, "SONARR_URL", f"http://127.0.0.1:{sonarr.server_port}"), \
                    patch.object(tools, "SONARR_READ_TIMEOUT", 0.1):
                async with Client(f"http://127.0.0.1:{port}/mcp") as client:
                    result = await asyncio.wait_for(
                        client.call_tool("get_download_queue", {"page": 1}, raise_on_error=False),
                        timeout=2,
                    )
                self.assertTrue(result.is_error)
                self.assertIn("request timed out", result.content[0].text)
        finally:
            server.should_exit = True
            await asyncio.to_thread(thread.join, 5)
            listener.close()
            await asyncio.to_thread(sonarr.shutdown)
            sonarr.server_close()
            sonarr_thread.join()


if __name__ == "__main__":
    unittest.main()
