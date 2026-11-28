# -*- coding: utf-8 -*-
"""报告名超链接与列顺序的离线回归测试（不访问网络）。"""
import io
import unittest
from openpyxl import load_workbook

from core.excel import export_xlsx
from core.table import build_table


class FakeRep:
    report_id = 'abc-123'
    platform = 'Android'
    device = 'V2196A'
    meta = {'case_name': '骑马跑图-iqoo neo6', 'app_name': '白银之城',
            'app_version': '1.0', 'os_version': '15', 'duration_sec': 232,
            'test_start_time': 1794453049}
    labels = [{'id': 'label2', 'name': 'label2', 'start': 0, 'end': 232, 'duration': 232,
               'stats': {'fps_avg': 28.06, 'jank_per_hour': 103.4}}]
    all_stats = {'fps_avg': 28.06}

    def all_stat_dicts(self):
        yield self.all_stats
        for lab in self.labels:
            yield lab['stats']


class LinkOrderTests(unittest.TestCase):
    def setUp(self):
        self.rep = FakeRep()
        self.sel = [{'report_id': 'abc-123', 'labels': ['label2'], 'all': False}]
        self.tpl = {'platform': 'Android',
                    'columns': ['info:case_name', 'info:label', 'fps_avg', 'info:duration'],
                    'rules': [], 'tiers': [], 'styles': {'fail': 'red_bold', 'pass': 'none'}}

    def test_case_name_has_link_and_order_kept(self):
        t = build_table([self.rep], self.sel, self.tpl)
        self.assertEqual([c['id'] for c in t['columns']],
                         ['info:case_name', 'info:label', 'fps_avg', 'info:duration'])
        cell = t['rows'][0]['cells'][0]
        self.assertEqual(cell['t'], '骑马跑图-iqoo neo6')
        self.assertEqual(cell['link'], 'https://perfdog.qq.com/case_detail/abc-123')
        self.assertNotIn('link', t['rows'][0]['cells'][3])

    def test_excel_hyperlink_matches_order(self):
        tpl = dict(self.tpl, columns=['info:duration', 'fps_avg', 'info:case_name'])
        table = build_table([self.rep], self.sel, tpl)
        wb = load_workbook(io.BytesIO(export_xlsx(table, tpl)))
        ws = wb['性能数据']
        self.assertEqual(ws.cell(row=5, column=3).value, '骑马跑图-iqoo neo6')
        link = ws.cell(row=5, column=3).hyperlink
        self.assertIsNotNone(link)
        self.assertEqual(link.target, 'https://perfdog.qq.com/case_detail/abc-123')
        self.assertEqual(ws.cell(row=5, column=3).font.color.rgb, '000563C1')
        self.assertEqual(ws.cell(row=5, column=3).font.underline, 'single')


if __name__ == '__main__':
    unittest.main()
