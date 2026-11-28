import json
import unittest
from unittest.mock import patch

from perfdog_mcp import McpAuthError, McpClient, McpToolError

import core.mcp_capabilities as cap


RID = '00000000-0000-4000-8000-000000000004'
OTHER = '00000000-0000-4000-8000-000000000005'


class Recorder:
    def __init__(self, result=None):
        self.calls = []
        self.result = {'data': '原始结果'} if result is None else result

    def call(self, tool, **arguments):
        self.calls.append((tool, arguments))
        return self.result

    def call_tool(self, tool, arguments, *, include_image_content=False):
        self.calls.append((tool, arguments, include_image_content))
        return self.result


class CapabilityTests(unittest.TestCase):
    def test_manifest_names_match_live_read_only_contract(self):
        rows = cap.manifest()
        self.assertEqual({row['id'] for row in rows}, {
            'list_projects', 'list_tasks', 'get_filter_options', 'search_cases',
            'resolve_report_id', 'get_metrics', 'get_report_data', 'list_labels',
            'compare_reports', 'get_time_series', 'get_time_range_detail',
            'get_drop_context', 'analyze_root_cause',
        })
        next(row for row in rows if row['id'] == 'list_projects')['fields'].clear()
        self.assertTrue(next(row for row in cap.manifest() if row['id'] == 'list_projects')['fields'])

    def test_invalid_method_and_ambiguous_args_cannot_reach_mcp(self):
        client = Recorder()
        invalid = [
            ('create_compare', {}), ('get_metrics', {'report_id': RID, 'token': 'not-a-field'}),
            ('get_metrics', {'report_id': 'x' + RID}), ('get_metrics', {}),
            ('search_cases', {'platform': 8}), ('search_cases', {'case_type': True}),
            ('search_cases', {'page_size': 101}), ('get_filter_options', {}),
            ('resolve_report_id', {'cid': 10, 'cids': ['11']}),
            ('resolve_report_id', {'cids': []}),
            ('resolve_report_id', {'cids': [1] * 51}),
            ('get_time_series', {'report_id': RID, 'include_screenshots': 'false'}),
            ('get_time_series', {'report_id': RID, 'max_points': 10001}),
            ('get_time_range_detail', {'report_id': RID, 'start_sec': 10, 'end_sec': 131}),
            ('analyze_root_cause', {'report_id': RID, 'start_sec': 45, 'end_sec': 10}),
            ('analyze_root_cause', {'report_id': RID, 'start_sec': float('inf')}),
            ('get_report_data', {'report_id': RID, 'thresholds': '{"fps": NaN}'}),
            ('compare_reports', {'report_configs': [{'report_id': RID, 'name': 'A', 'pwd': 'surprise'}]}),
        ]
        for tool, arguments in invalid:
            with self.subTest(tool=tool, arguments=arguments), self.assertRaises(ValueError):
                cap.run(client, tool, arguments)
        self.assertEqual(client.calls, [])

    def test_uses_declared_vendor_transport_shapes(self):
        client = Recorder()
        vendor = cap.run(client, 'compare_reports', {'report_configs': [
            {'report_id': RID.upper(), 'name': ' v1 '}, {'report_id': OTHER, 'name': 'v2'},
        ], 'metrics': 'fps, cpu', 'password': ' exact pass '})
        self.assertIs(vendor, client.result)
        method, args = client.calls[-1]
        self.assertEqual(method, 'perfdog_compare_reports')
        self.assertEqual(json.loads(args['report_configs']), [
            {'report_id': RID, 'name': 'v1'}, {'report_id': OTHER, 'name': 'v2'},
        ])
        self.assertEqual(args['password'], ' exact pass ')
        cap.run(client, 'resolve_report_id', {'cids': '[12,"34",12]'})
        self.assertEqual(client.calls[-1], ('perfdog_resolve_report_id', {'cids': ['12', '34']}))
        cap.run(client, 'list_labels', {'report_id': RID, 'include_statistics': False,
                                       'thresholds': {'fps': 45}})
        _, args = client.calls[-1]
        self.assertIs(args['include_statistics'], False)
        self.assertEqual(json.loads(args['thresholds']), {'fps': 45})

    def test_detail_bounds_window_and_explicit_screenshot_collection(self):
        client = Recorder()
        cap.run(client, 'get_time_range_detail', {'report_id': RID, 'start_sec': '12.5'})
        self.assertEqual(client.calls[-1], ('perfdog_get_time_range_detail', {'report_id': RID, 'start_sec': 12.5, 'end_sec': 132.5}))
        cap.run(client, 'get_time_series', {'report_id': RID, 'include_screenshots': True})
        self.assertEqual(client.calls[-1], ('perfdog_get_time_series', {'report_id': RID, 'include_screenshots': True}, True))

    def test_each_whitelisted_read_operation_reaches_exact_vendor_tool(self):
        client = Recorder()
        args_by_tool = {
            'list_tasks': {},
            'list_projects': {'platform': '4', 'case_name': ' Windows '},
            'search_cases': {'platform': 7, 'page_no': '2', 'page_size': 100},
            'get_filter_options': {'platform': 1, 'task_id': '25'},
            'resolve_report_id': {'cid': 12},
            'compare_reports': {'report_configs': [{'report_id': RID, 'name': 'A'}, {'report_id': OTHER, 'name': 'B'}]},
        }
        for op in cap.CAPABILITIES:
            with self.subTest(operation=op):
                vendor = cap.run(client, op, args_by_tool.get(op, {'report_id': RID}))
                self.assertEqual(client.calls[-1][0], 'perfdog_' + op)
                self.assertEqual(vendor, client.result)

    def test_vendor_auth_error_and_report_password_redaction(self):
        client = Recorder({'success': False, 'message': 'mcp token invalid'})
        with self.assertRaises(McpAuthError):
            cap.run(client, 'list_tasks', {})
        gateway = Recorder({'success': False, 'error': 'Mcp_token 未配置'})
        with self.assertRaises(McpAuthError):
            cap.run(gateway, 'list_tasks', {})
        private = Recorder({'success': False, 'message': '错误，密码 example-pass 无效'})
        with self.assertRaises(McpToolError) as error:
            cap.run(private, 'get_metrics', {'report_id': RID, 'password': 'example-pass'})
        self.assertNotIn('example-pass', str(error.exception))

    def test_rpc_inline_images_are_explicit_opt_in_and_safe(self):
        png = ('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlE'
               'QVR42mP8z8BQDwAFgQIAWP6i/gAAAABJRU5ErkJggg==')
        image = {'type': 'image', 'mimeType': 'image/png', 'data': png}
        payload = {'structuredContent': {'data': {'screenshots': ['https://example.com/frame.png']}},
                   'content': [{'type': 'image', 'mimeType': 'image/svg+xml', 'data': png},
                               {'type': 'image', 'mimeType': 'image/jpeg', 'data': png}, *[image] * 8]}
        client = McpClient(token='offline', use_local_config=False)
        self.addCleanup(client.close)
        with patch.object(client, '_rpc', return_value=payload):
            plain = client.call_tool('times', {})
            result = client.call_tool('times', {}, include_image_content=True)
        self.assertNotIn('_mcp_images', plain)
        self.assertEqual(result['data'], plain['data'])
        self.assertNotIn('_mcp_images', payload['structuredContent'])
        self.assertEqual(result['_mcp_images'], [{'mimeType': 'image/png', 'data': png}] * 5)


if __name__ == '__main__':
    unittest.main()
