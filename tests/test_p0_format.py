# -*- coding: utf-8 -*-
"""P0 Excel 保真：数字格式、行高/换行、打印设置的后端契约。"""
import unittest

from openpyxl import Workbook

from core import storage
from core.excel import write_data_sheet
from core.fetch import ReportData
from core.snapshot import render_html
from core.table import build_table, fmt_value, number_format_code


class P0FormatTests(unittest.TestCase):
    def setUp(self):
        self.rep = ReportData('p0-rid')
        self.rep.platform = 'Android'
        self.rep.meta = {'case_name': 'P0 格式测试', 'device': 'device-a'}
        self.rep.declared = []
        self.rep.labels = [{'id': 1, 'name': 'A', 'start': 0, 'end': 10, 'duration': 10,
                            'stats': {'fps_avg': 1234.56, 'cpu_app_avg': 34.567}}]
        self.rep.all_stats = {'fps_avg': 1234.56, 'cpu_app_avg': 34.567}
        self.selection = [{'report_id': 'p0-rid', 'labels': [1], 'all': False}]
        self.template = {
            'platform': 'Android',
            'columns': ['info:case_name', 'fps_avg', 'cpu_app'],
            'rules': [], 'tiers': [], 'styles': {},
            'formats': {
                'fps_avg': {'decimals': 1, 'thousands': True},
                'cpu_app': {'decimals': 2, 'percent': True},
            },
            'wrap_text': True, 'row_height': 32,
            'print': {'orientation': 'landscape', 'fit_width': True,
                      'repeat_header': True, 'margin': 'narrow', 'footer': True},
        }

    def test_fmt_value(self):
        self.assertEqual(fmt_value(None, 2), '')
        self.assertEqual(fmt_value(1234.567, 1, thousands=True), '1,234.6')
        self.assertEqual(fmt_value(34.567, 2, percent=True), '34.57%')
        self.assertEqual(number_format_code(2, True, True), '#,##0.00"%"')

    def test_table_cell_has_display_and_nf(self):
        table = build_table([self.rep], self.selection, self.template)
        fps = table['rows'][0]['cells'][1]
        cpu = table['rows'][0]['cells'][2]
        self.assertEqual(fps['t'], '1,234.6')
        self.assertEqual(fps['nf'], '#,##0.0')
        self.assertEqual(fps['v'], 1234.56)       # 原始值不能改变
        self.assertEqual(cpu['t'], '34.57%')
        self.assertEqual(cpu['nf'], '0.00"%"')

    def test_excel_number_format_row_height_and_print(self):
        table = build_table([self.rep], self.selection, self.template)
        ws = Workbook().active
        write_data_sheet(ws, table, '标题', self.template)
        self.assertEqual(ws['B5'].value, 1234.56)
        self.assertEqual(ws['B5'].number_format, '#,##0.0')
        self.assertEqual(ws['C5'].number_format, '0.00"%"')
        self.assertTrue(ws['B5'].alignment.wrap_text)
        self.assertEqual(ws.row_dimensions[5].height, 32)
        self.assertEqual(ws.page_setup.orientation, 'landscape')
        self.assertEqual(ws.print_title_rows, '$3:$4')
        self.assertIn('第 &P 页 / 共 &N 页', ws.oddFooter.center.text)
        self.assertEqual(ws.page_margins.left, 0.25)

    def test_snapshot_print_css(self):
        table = build_table([self.rep], self.selection, self.template)
        html = render_html(table, self.template, {'title': 'P0', 'platform': 'Android'})
        self.assertIn('@page{size:A4 landscape;margin:8mm}', html)
        self.assertIn('height:32px', html)
        self.assertIn('white-space:normal', html)
        self.assertIn('table-layout:fixed', html)
        self.assertIn('table-header-group', html)

    def test_sanitize_formats(self):
        tpl = storage.sanitize_template({
            'columns': ['fps_avg', 'cpu_app', 'info:case_name'],
            'formats': {
                'fps_avg': {'decimals': 9, 'thousands': 'yes'},
                'cpu_app': {'decimals': 2, 'percent': True},
                'nope': {'decimals': 2},
            },
            'wrap_text': True, 'row_height': 999,
            'print': {'orientation': 'portrait', 'fit_width': False,
                      'repeat_header': False, 'margin': 'narrow', 'footer': False},
        }, 'Android')
        self.assertNotIn('fps_avg', tpl['formats'])   # 9 位越界，整条丢弃
        self.assertEqual(tpl['formats']['cpu_app'], {'decimals': 2, 'thousands': False, 'percent': True})
        self.assertNotIn('nope', tpl['formats'])
        self.assertTrue(tpl['wrap_text'])
        self.assertEqual(tpl['row_height'], 120)
        self.assertEqual(tpl['print']['orientation'], 'portrait')
        self.assertFalse(tpl['print']['fit_width'])
        self.assertFalse(tpl['print']['repeat_header'])
        self.assertFalse(tpl['print']['footer'])


if __name__ == '__main__':
    unittest.main()
