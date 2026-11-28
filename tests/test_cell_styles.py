# -*- coding: utf-8 -*-
"""单元格级样式的后端契约：稳定行标识、模板清洗、Excel 与快照一致。"""
import unittest

from openpyxl import Workbook

from core import storage
from core.excel import write_data_sheet
from core.fetch import ReportData
from core.snapshot import render_html
from core.table import build_table, row_key


class CellStyleTests(unittest.TestCase):
    def setUp(self):
        self.rep = ReportData('cr1')
        self.rep.account_id = 'acc'
        self.rep.platform = 'Android'
        self.rep.meta = {'case_name': '样式测试', 'device': 'device-a'}
        self.rep.declared = []
        self.rep.labels = [{'id': 7, 'name': 'A', 'start': 0, 'end': 10, 'duration': 10,
                            'stats': {'fps_avg': 29.6}}]
        self.rep.all_stats = {'fps_avg': 29.6}
        self.selection = [{'report_id': 'cr1', 'labels': [7], 'all': False}]
        self.key = 'acc|cr1|7|fps_avg'
        self.template = {
            'platform': 'Android', 'columns': ['info:case_name', 'fps_avg'],
            'rules': [], 'tiers': [], 'styles': {},
            'cell_styles': {
                self.key: {'bold': True, 'italic': True, 'size': 16,
                           'color': '#C00000', 'fill': '#FFF2CC'},
                'acc|cr1|7|info:case_name': {'bold': True},
            },
        }

    def test_row_key_is_stable(self):
        self.assertEqual(row_key(self.rep, 7), 'acc|cr1|7')
        self.assertEqual(row_key(self.rep, 'all'), 'acc|cr1|all')

    def test_build_table_attaches_cell_styles(self):
        table = build_table([self.rep], self.selection, self.template)
        row = table['rows'][0]
        self.assertEqual(row['key'], 'acc|cr1|7')
        self.assertTrue(row['cells'][0]['cs']['bold'])
        self.assertEqual(row['cells'][1]['cs']['size'], 16)
        self.assertEqual(row['cells'][1]['t'], '29.60')

    def test_sanitize_cell_styles(self):
        tpl = storage.sanitize_template({
            'columns': ['fps_avg'],
            'cell_styles': {
                'a|r|1|fps_avg': {'bold': True, 'italic': True, 'size': 16,
                                  'color': '#c00000', 'fill': '#fff2cc'},
                'a|r|1|not_a_column': {'bold': True},
                'bad-key': {'bold': True},
                'a|r|1|fps_avg|bad': {'bold': True},
                'a|r|2|fps_avg': {'color': 'red', 'size': 99, 'bold': 'yes'},
            },
        }, 'Android')
        styles = tpl['cell_styles']
        self.assertEqual(styles['a|r|1|fps_avg']['color'], '#C00000')
        self.assertEqual(styles['a|r|1|fps_avg']['fill'], '#FFF2CC')
        self.assertNotIn('a|r|1|not_a_column', styles)
        self.assertNotIn('bad-key', styles)
        self.assertNotIn('a|r|2|fps_avg', styles)

    def test_excel_applies_cell_style(self):
        table = build_table([self.rep], self.selection, self.template)
        ws = Workbook().active
        write_data_sheet(ws, table, '样式', self.template)
        x = ws['B5']
        self.assertEqual(x.value, 29.6)
        self.assertTrue(x.font.bold)
        self.assertTrue(x.font.italic)
        self.assertEqual(x.font.size, 16)
        self.assertIn('C00000', str(x.font.color.rgb))
        self.assertIn('FFF2CC', str(x.fill.fgColor.rgb))

    def test_snapshot_includes_cell_style(self):
        table = build_table([self.rep], self.selection, self.template)
        html = render_html(table, self.template, {'title': '样式', 'platform': 'Android'})
        self.assertIn('font-size:16px', html)
        self.assertIn('font-style:italic', html)
        self.assertIn('background:#FFF2CC', html)


if __name__ == '__main__':
    unittest.main()
