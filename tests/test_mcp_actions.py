"""用录制客户端核验参数和执行边界；不触发真实 PerfDog 发布。"""
import unittest

from core.mcp_actions import ACTION_TOOLS, run_action
from perfdog_mcp import McpAuthError, McpError, McpToolError


FIRST = '00000000-0000-4000-8000-000000000002'
SECOND = '00000000-0000-4000-8000-000000000003'


class Recorder:
    def __init__(self, result=None):
        self.result = result if result is not None else {'success': True}
        self.calls = []

    def call(self, tool, **args):
        self.calls.append((tool, args))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class TestMcpActions(unittest.TestCase):
    def test_manifest_has_five_entries_and_explicit_confirmation(self):
        self.assertEqual(set(ACTION_TOOLS), {'create_compare', 'gen_snapshot', 'custom_template_query',
                                           'custom_template_set', 'custom_template_delete'})
        for tool, meta in ACTION_TOOLS.items():
            self.assertEqual(meta['id'], tool)
            self.assertEqual(bool(meta.get('confirmation')), tool != 'custom_template_query')

    def test_share_requires_confirmation_before_call(self):
        client = Recorder()
        for flag in (False, None, 'true', 1):
            with self.assertRaisesRegex(ValueError, '确认'):
                run_action(client, 'create_compare', {'report_ids': [FIRST, SECOND]}, confirmed=flag)
        self.assertFalse(client.calls)

    def test_compare_defaults_to_temporary_password_and_preserves_generated_password(self):
        client = Recorder({'success': True, 'password': 'fresh123', 'url': 'https://perfdog.qq.com/share'})
        result = run_action(client, 'create_compare', {'report_ids': [FIRST.upper(), SECOND]}, confirmed=True)
        self.assertEqual(result['password'], 'fresh123')
        self.assertEqual(client.calls, [('perfdog_create_compare', {
            'report_ids': [FIRST, SECOND], 'password_reports': [], 'need_pass': True, 'expire_time': 1440,
        })])

    def test_compare_unprotected_and_protected_as_distinct_inputs(self):
        client = Recorder()
        run_action(client, 'create_compare', {'report_ids': [FIRST],
                   'password_reports': [{'report_id': SECOND, 'pwd': ' source pass '}], 'expire_time': 0},
                   confirmed=True)
        self.assertEqual(client.calls[0][1]['password_reports'], [{'report_id': SECOND, 'pwd': ' source pass '}])
        self.assertEqual(client.calls[0][1]['expire_time'], 0)
        run_action(client, 'create_compare', {'report_ids': [FIRST, SECOND], 'need_pass': False}, confirmed=True)
        self.assertEqual(client.calls[1][1]['need_pass'], False)
        self.assertNotIn('expire_time', client.calls[1][1])

    def test_share_rejects_incomplete_duplicate_and_malformed_reports(self):
        client = Recorder()
        for args in (
            {}, {'report_ids': [FIRST]}, {'report_ids': [FIRST, FIRST.upper()]},
            {'report_ids': [FIRST, 'not-a-uuid']}, {'report_ids': [FIRST, SECOND], 'need_pass': 0},
            {'report_ids': [FIRST, SECOND], 'need_pass': False, 'expire_time': 100},
            {'report_ids': [FIRST], 'password_reports': [{'report_id': FIRST, 'pwd': 'duplicated'}]},
            {'report_ids': [FIRST], 'password_reports': [{'report_id': SECOND, 'pwd': ''}]},
            {'report_ids': [FIRST], 'password_reports': [{'report_id': SECOND, 'pwd': 'secret', 'tool': 'wrong'}]},
            {'report_ids': [FIRST, SECOND], 'mcp_token': 'blocked'},
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                run_action(client, 'create_compare', args, confirmed=True)
        self.assertFalse(client.calls)

    def test_upstream_failure_does_not_echo_a_report_password(self):
        secret = 'sensitive-report-password'
        args = {'report_ids': [FIRST], 'password_reports': [{'report_id': SECOND, 'pwd': secret}]}
        with self.assertRaises(McpToolError) as err:
            run_action(Recorder({'success': False, 'message': 'invalid password ' + secret}),
                       'create_compare', args, confirmed=True)
        self.assertNotIn(secret, str(err.exception))

    def test_confirmed_share_never_retries_and_keeps_only_new_password(self):
        secret = 'sensitive-report-password'
        args = {'report_ids': [FIRST], 'password_reports': [{'report_id': SECOND, 'pwd': secret}]}
        client = Recorder(McpError('network problem ' + secret))
        with self.assertRaisesRegex(McpError, '未能确认') as err:
            run_action(client, 'create_compare', args, confirmed=True)
        self.assertNotIn(secret, str(err.exception))
        self.assertEqual(len(client.calls), 1)

        response = {'data': {'password': 'new-group-password', 'source_reports': [{'pwd': secret}]}}
        sanitized = run_action(Recorder(response), 'create_compare', args, confirmed=True)
        self.assertEqual(sanitized['data']['password'], 'new-group-password')
        self.assertEqual(sanitized['data']['source_reports'], [{'pwd': '[已隐藏]'}])

    def test_auth_failure_keeps_separate_type_without_report_password(self):
        secret = 'sensitive-report-password'
        args = {'report_ids': [FIRST], 'password_reports': [{'report_id': SECOND, 'pwd': secret}]}
        with self.assertRaises(McpAuthError) as err:
            run_action(Recorder({'success': False, 'message': 'mcp token invalid: ' + secret}),
                       'create_compare', args, confirmed=True)
        self.assertNotIn(secret, str(err.exception))

    def test_snapshot_normalizes_label_list_and_validates_uuid(self):
        client = Recorder()
        run_action(client, 'gen_snapshot', {'report_id': FIRST, 'hide_labels': '1， 12, 001'}, confirmed=True)
        self.assertEqual(client.calls[0], ('perfdog_gen_snapshot', {'report_id': FIRST, 'hide_labels': '1,12'}))
        run_action(client, 'gen_snapshot', {'report_id': FIRST}, confirmed=True)
        self.assertEqual(client.calls[1][1]['hide_labels'], '')
        for args in ({'report_id': 'https://example.com/' + FIRST},
                     {'report_id': SECOND, 'hide_labels': '1,haha'}):
            with self.assertRaises(ValueError):
                run_action(client, 'gen_snapshot', args, confirmed=True)

    def test_template_actions_use_fixed_vendor_enum_values(self):
        client = Recorder()
        args = {'package_name': 'com.example.demo', 'keyword': 'FPS'}
        run_action(client, 'custom_template_query', args)
        with self.assertRaisesRegex(ValueError, '确认'):
            run_action(client, 'custom_template_delete', args)
        run_action(client, 'custom_template_delete', args, confirmed=True)
        configs = [{'name': 'fps', 'tip': '目标', 'referenceValue': 60, 'btb': True}]
        run_action(client, 'custom_template_set', dict(args, configs=configs), confirmed=True)
        self.assertEqual(client.calls, [('perfdog_custom_template', dict(args, action=2)),
                                        ('perfdog_custom_template', dict(args, action=3)),
                                        ('perfdog_custom_template', dict(args, action=1, configs=configs))])

    def test_template_cannot_override_action_or_pass_unrecognized_configs(self):
        client = Recorder()
        args = {'package_name': 'com.example.demo', 'keyword': 'FPS'}
        with self.assertRaises(ValueError):
            run_action(client, 'custom_template_query', dict(args, action=3))
        for configs in ([], [{'name': 'fps', 'provider': 'bad'}], [{'name': 'fps', 'referenceValue': float('nan')}],
                        [{'name': 'fps'}, {'name': 'fps'}], [{'tip': '缺少名字'}]):
            with self.subTest(configs=configs), self.assertRaises(ValueError):
                run_action(client, 'custom_template_set', dict(args, configs=configs), confirmed=True)
        with self.assertRaises(ValueError):
            run_action(client, 'perfdog_any_tool', {}, confirmed=True)
        self.assertFalse(client.calls)


if __name__ == '__main__':
    unittest.main()
