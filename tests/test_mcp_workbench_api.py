"""MCP 工作台路由：只允许登记操作，选择明确账号，错误不反射凭据。"""
import json
import unittest
from unittest.mock import Mock, patch
from urllib.parse import quote

from fastapi import HTTPException

import app as web
from perfdog_mcp import McpToolError


class McpWorkbenchApiTests(unittest.TestCase):
    def test_manifest_has_all_current_operation_ids(self):
        expected = {
            'analyze_root_cause', 'compare_reports', 'create_compare', 'custom_template_query',
            'custom_template_set', 'custom_template_delete', 'gen_snapshot', 'get_drop_context',
            'get_filter_options', 'get_metrics', 'get_report_data', 'get_time_range_detail',
            'get_time_series', 'list_labels', 'list_projects', 'list_tasks', 'resolve_report_id', 'search_cases',
        }
        data = json.loads(bytes(web.mcp_manifest().body))['capabilities']
        self.assertEqual({item['id'] for item in data}, expected)
        self.assertEqual(len(data), len(expected))
        self.assertEqual({item['category'] for item in data}, {'报告检索', '统计与场景', '时序与诊断', '分享与模板'})

    @patch.object(web, 'make_client')
    def test_bad_tool_and_unconfirmed_write_do_not_connect(self, client):
        with self.assertRaises(ValueError):
            web.mcp_run({'operation': 'tools/call', 'arguments': {}}, 'primary', None)
        with self.assertRaises((ValueError, PermissionError)):
            web.mcp_run({'operation': 'gen_snapshot', 'arguments': {
                'report_id': '11111111-2222-4333-8444-555555555555', 'hide_labels': '',
            }, 'confirmed': 'true'}, 'primary', None)
        client.assert_not_called()

    @patch.object(web, 'make_client')
    def test_uses_selected_account_closes_client_and_does_not_cache(self, client):
        connected = Mock()
        connected.call.return_value = {'success': True, 'data': {'example': 1}}
        client.return_value = connected
        accounts = quote(json.dumps([{'token': 'primary', 'alias': '主'}, {'token': 'secondary', 'alias': '次'}]))
        body = {'operation': 'list_tasks', 'arguments': {}, 'account_id': web.user_id('secondary')}
        result = web.mcp_run(body, 'primary', accounts)
        self.assertEqual(result.headers['cache-control'], 'no-store')
        self.assertEqual(json.loads(bytes(result.body))['result']['data'], {'example': 1})
        self.assertEqual(client.call_args.args[0], 'secondary')
        connected.call.assert_called_once_with('perfdog_list_tasks')
        connected.close.assert_called_once()
        with self.assertRaises(PermissionError):
            web.mcp_run(dict(body, account_id='not-available'), 'primary', accounts)

    @patch.object(web, 'make_client')
    def test_missing_token_and_upstream_errors(self, client):
        with self.assertRaises(HTTPException) as ctx:
            web.mcp_run({'operation': 'list_tasks'}, None, None)
        self.assertEqual(ctx.exception.status_code, 401)
        client.assert_not_called()
        client.return_value.call.side_effect = McpToolError('primary-secret and report-secret rejected')
        with self.assertRaises(McpToolError) as ctx:
            web.mcp_run({'operation': 'get_metrics', 'arguments': {
                'report_id': '11111111-2222-4333-8444-555555555555', 'password': 'report-secret',
            }}, 'primary-secret', None)
        self.assertNotIn('secret', str(ctx.exception))
        client.return_value.close.assert_called_once()

    @patch.object(web, 'make_client')
    def test_time_series_requests_inline_images_only_on_opt_in(self, client):
        client.return_value.call_tool.return_value = {'data': {'example': 1}}
        body = {'operation': 'get_time_series', 'arguments': {
            'report_id': '11111111-2222-4333-8444-555555555555', 'include_screenshots': True,
        }}
        web.mcp_run(body, 'primary', None)
        client.return_value.call_tool.assert_called_once_with('perfdog_get_time_series', body['arguments'], include_image_content=True)
