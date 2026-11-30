"""公开手册夹具的离线契约：只用合成报告，并按产品真实计算口径产生画面数据。"""
import json
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.serve_workspace_fixture import MANUAL_SCENES, manual_page, manual_payload


class ManualSceneTests(unittest.TestCase):
    def test_canonical_demo_values_and_visible_columns(self):
        # 模板选项是产品列 ID，不能错用上游原始统计字段；否则清洗时会无声丢列。
        table = manual_payload('results')['table']
        ids = [c['id'] for c in table['columns']]
        self.assertEqual(ids, ['info:case_name', 'info:label', 'info:device', 'info:app_version',
                               'fps_avg', 'fps_1low', 'mem_avg', 'v:verdict'])
        self.assertEqual([row['cells'][ids.index('fps_avg')]['v'] for row in table['rows']], [60, 46])
        self.assertEqual([row['verdict'] for row in table['rows']], ['pass', 'fail'])
        for row in table['rows']:
            self.assertTrue(all(row['cells'][ids.index(k)]['v'] is not None for k in ('fps_1low', 'mem_avg')))

    def test_rules_baseline_and_page_match_the_documented_examples(self):
        rule, = manual_payload('rules')['template']['rules']
        self.assertEqual((rule['metric'], rule['op'], rule['v1'], rule['scope']), ('fps_avg', 'ge', 55, 'all'))
        table = manual_payload('baseline')['table']
        i = [c['id'] for c in table['columns']].index('fps_avg')
        _, base, current = table['rows']
        self.assertEqual((base['device_model'], current['device_model']), ('Galaxy S24', 'Galaxy S24'))
        self.assertEqual(current['cells'][i]['v'] - base['cells'][i]['v'], 3)
        rows = manual_payload('pagination')['table']['rows']
        self.assertEqual(len(rows), 100)
        self.assertNotEqual(rows[49]['report_id'], rows[50]['report_id'])
        self.assertEqual(manual_payload('ios')['platform'], 'iOS')

    def test_every_scene_is_public_and_offline(self):
        with patch('requests.sessions.Session.request', side_effect=AssertionError('不可请求上游')), \
             patch('core.storage.get_settings', side_effect=AssertionError('不可读取本机账号设置')):
            for scene in MANUAL_SCENES:
                with self.subTest(scene=scene):
                    data = manual_payload(scene)
                    self.assertTrue(data['reports'] and data['selection'] and data['table']['rows'])
                    for report in data['reports']:
                        self.assertRegex(report['report_id'], r'^00000000-0000-4000-8000-\d{12}$')
                        self.assertTrue(all(not report[k] for k in ('creator', 'source', 'account_id', 'account_alias')))
                    text = json.dumps(data, ensure_ascii=False)
                    self.assertNotIn('mcp_offline_demo', text)
                    self.assertNotIn('X-PerfDog-Token', text)

    def test_device_fields_show_distinct_synthetic_values_and_format_does_not_change_numbers(self):
        table = manual_payload('device-fields')['table']
        values = {c['id']: cell['t'] for c, cell in zip(table['columns'], table['rows'][0]['cells'])}
        self.assertEqual([values[k] for k in ('info:device_model','info:device','info:serial')],
                         ['Pixel 8', '演示设备 A', 'DEMO-0101'])
        formatted = manual_payload('format-table')['table']
        i = [c['id'] for c in formatted['columns']].index('fps_avg')
        cell = formatted['rows'][0]['cells'][i]
        self.assertEqual(cell['t'], '60.0')
        self.assertEqual(cell['v'], 60)

    def test_scenes_do_not_change_the_public_index_and_bootstrap_is_safe(self):
        index = (Path(__file__).resolve().parents[1] / 'static/index.html').read_text(encoding='utf-8')
        self.assertNotIn('/fixture/manual', index)
        with self.assertRaises(ValueError):
            manual_page(index, '../static/docs/manual.pdf')
        with patch('tests.serve_workspace_fixture.manual_payload', return_value={'title':'示例 </script> 标题'}):
            html = manual_page(index, 'results')
        self.assertNotIn('示例 </script> 标题', html)
        match = re.search(r'id="manual-data">(.*?)</script>', html, re.S)
        assert match is not None, '夹具页面缺少 JSON 数据区'
        self.assertEqual(json.loads(match.group(1))['title'], '示例 </script> 标题')
        self.assertLess(html.index('src="/fixture/manual-scene.js"'), html.index('src="/static/app.js'))
