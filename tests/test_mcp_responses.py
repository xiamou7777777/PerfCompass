"""Exercise streamable HTTP response handling without contacting PerfDog."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from perfdog_mcp import McpClient, McpError


def sse(*messages):
    return "".join("event: message\r\ndata: " + json.dumps(msg, ensure_ascii=False) + "\r\n\r\n"
                   for msg in messages)


def response(body="", content_type="text/event-stream", status=200, headers=None):
    return SimpleNamespace(content=body.encode("utf-8"), status_code=status,
                           headers={"Content-Type": content_type, **(headers or {})})


class McpResponsesTests(unittest.TestCase):
    def setUp(self):
        self.client = McpClient(token="offline", use_local_config=False)
        self.addCleanup(self.client.close)

    def list_tools(self, *messages):
        with patch.object(self.client._http, "post", return_value=response(sse(*messages))):
            return self.client.list_tools()

    def test_exact_sse_id_wins_over_later_idless_response(self):
        tool = {"name": "匹配\u2028响应"}
        self.assertEqual(self.list_tools(
            {"id": 1, "result": {"tools": [tool]}},
            {"result": {"tools": [{"name": "旧响应"}]}},
        ), [tool])

    def test_unmatched_sse_id_is_never_consumed(self):
        with self.assertRaises(McpError):
            self.list_tools({"id": 2, "result": {"tools": [{"name": "另一个请求"}]}})

    def test_conflicting_sse_id_disables_idless_fallback(self):
        with self.assertRaises(McpError):
            self.list_tools({"id": 2, "result": {"tools": []}}, {"result": {"tools": []}})

    def test_multiple_idless_sse_responses_are_ambiguous(self):
        with self.assertRaises(McpError):
            self.list_tools({"result": {"tools": []}}, {"result": {"tools": []}})

    def test_unique_idless_sse_result_ignores_non_response_messages(self):
        tool = {"name": "旧版工具"}
        self.assertEqual(self.list_tools(None, {"method": "notifications/progress"},
                                         {"result": {"tools": [tool]}}, []), [tool])

    def test_sse_boolean_id_is_not_an_integer_request_id(self):
        with self.assertRaises(McpError):
            self.list_tools({"id": True, "result": {"tools": []}})

    def test_plain_json_cannot_use_an_unmatched_id(self):
        body = json.dumps({"id": 2, "result": {"tools": []}})
        with patch.object(self.client._http, "post", return_value=response(body, "application/json")):
            with self.assertRaises(McpError):
                self.client.list_tools()

    def test_sse_rpc_error_is_preserved(self):
        with self.assertRaisesRegex(McpError, "工具不可用"):
            self.list_tools({"id": 1, "error": {"code": -32601, "message": "工具不可用"}})

    def test_initialize_and_empty_notification_keep_negotiated_headers(self):
        initial = response(sse({"id": 1, "result": {"protocolVersion": "2025-06-18"}}),
                           headers={"Mcp-Session-Id": "offline-session"})
        tools = response(json.dumps({"id": 2, "result": {"tools": []}}), "application/json")
        with patch.object(self.client._http, "post", side_effect=[initial, response(status=202), tools]) as post:
            self.client.initialize()
            self.assertEqual(self.client.list_tools(), [])
            self.assertEqual(post.call_count, 3)
            for request in post.call_args_list[1:]:
                headers = request.kwargs["headers"]
                self.assertEqual(headers["Mcp-Session-Id"], "offline-session")
                self.assertEqual(headers["MCP-Protocol-Version"], "2025-06-18")
