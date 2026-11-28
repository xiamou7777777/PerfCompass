# -*- coding: utf-8 -*-
"""验证表格导出范围：两个 HTTP 处理器、真实工作簿及多账号标识。"""
import asyncio
import io
import json
import unittest
from contextlib import closing
from unittest.mock import patch
from urllib.parse import quote

from fastapi import HTTPException
from openpyxl import load_workbook

import app as web
from core.fetch import ReportData, user_id
from core.table import output_view


class ExportScopeTests(unittest.TestCase):
    def setUp(self):
        self.tokens = ['offline-a', 'offline-b']
        self.uids = list(map(user_id, self.tokens))
        self.headers = quote(json.dumps([{'token': t, 'alias': name}
                                         for t, name in zip(self.tokens, ['一号账号', '二号账号'])]))
        self.reports = [ReportData('same-report'), ReportData('same-report')]
        for i, report in enumerate(self.reports):
            report.platform = 'Android'
            report.meta = {'case_name': '样例报告', 'device': '样例手机'}
            report.labels = [
                {'id': '1', 'name': '启动', 'start': 0, 'end': 10, 'duration': 10, 'stats': {'fps_avg': 61.0 + i}},
                {'id': '2', 'name': '搜索', 'start': 10, 'end': 20, 'duration': 10, 'stats': {'fps_avg': 47.0 + i}},
            ]
        self.template = {'platform': 'Android', 'columns': ['info:case_name', 'info:label', 'info:device', 'fps_avg'],
                         'hidden_columns': ['info:device'], 'rules': [{'metric': 'fps_avg', 'op': 'ge', 'v1': 55}],
                         'tiers': [{'name': '验收', 'devices': ['样例手机']}]}
        self.body = {'platform': 'Android', 'template': self.template,
                     'selection': [{'report_id': 'same-report', 'labels': ['1', '2']}]}
        for obj, name, value in [(web.STORE, 'require', lambda token, *_: [self.reports[self.tokens.index(token)]]),
                                 (web.storage, 'get_settings', lambda *_: {'aliases': {}})]:
            p = patch.object(obj, name, side_effect=value)
            p.start()
            self.addCleanup(p.stop)
        web._TABLE_CACHE.clear()
        self.addCleanup(web._TABLE_CACHE.clear)

    def xlsx(self, response):
        async def read():
            return b''.join([chunk async for chunk in response.body_iterator])
        return load_workbook(io.BytesIO(asyncio.run(read())), read_only=True)

    def test_row_scope_and_column_order_preserve_real_numeric_values(self):
        req = dict(self.body, row_keys=['|same-report|2'], column_ids=['fps_avg', 'info:label'],
                   include_auxiliary=False, filename='本周/性能.xlsx')
        out = web.export(req, self.tokens[0])
        self.assertEqual(out.headers['x-export-rows'], '1')
        self.assertEqual(out.headers['x-export-columns'], '2')
        self.assertIn(quote('本周性能.xlsx'), out.headers['content-disposition'])
        with closing(self.xlsx(out)) as book:
            self.assertEqual(book.sheetnames, ['性能数据'])
            self.assertEqual(list(book['性能数据'].values)[4:], [(47.0, '搜索')])

    def test_legacy_export_still_uses_old_row_keys_and_default_extra_sheets(self):
        out = web.export(dict(self.body, only_rows=['same-report|2', 'same-report|1']), self.tokens[0])
        with closing(self.xlsx(out)) as book:
            self.assertEqual(book.sheetnames, ['性能数据', '阈值规则', '档位'])
            self.assertEqual([row[1] for row in list(book['性能数据'].values)[4:]], ['搜索', '启动'])

    def test_invalid_scope_cannot_fall_back_to_all_rows_or_hidden_columns(self):
        for options in ({'row_keys': []}, {'row_keys': None}, {'row_keys': ['|same-report|2', '|stale|3']},
                        {'row_keys': ['|same-report|2'], 'only_rows': ['same-report|1']},
                        {'row_keys': ['|same-report|2', '|same-report|2']}, {'column_ids': []},
                        {'column_ids': None}, {'column_ids': ['info:device']},
                        {'column_ids': ['fps_avg', 'fps_avg']}, {'include_auxiliary': 'false'}):
            with self.subTest(options=options):
                with self.assertRaises((ValueError, HTTPException)) as err:
                    web.export(dict(self.body, **options), self.tokens[0])
                if isinstance(err.exception, HTTPException):
                    self.assertEqual(err.exception.status_code, 400)

    def test_same_report_id_from_two_accounts_uses_exact_source_and_baseline(self):
        a, b = self.uids
        req = dict(self.body, selection=[{'report_id': 'same-report', 'labels': ['1'], 'account_id': uid}
                                         for uid in (a, b)],
                   row_keys=[f'{b}|same-report|1'], column_ids=['fps_avg'],
                   baseline={'key': f'{a}|same-report|1', 'report_id': 'same-report', 'label_id': '1'},
                   include_auxiliary=False)
        out = web.multi_export(req, self.tokens[0], self.headers, None)
        with closing(self.xlsx(out)) as book:
            self.assertEqual(book.sheetnames, ['性能数据', '基线对比'])
            self.assertEqual(list(book['性能数据'].values)[4:], [(62.0,)])
            self.assertEqual(list(book['基线对比'].values)[1][2:5], ('基线值', '当前值', '差值'))
            self.assertEqual(list(book['基线对比'].values)[2][2:5], (61.0, 62.0, 1.0))

    def test_projection_does_not_mutate_cached_preview(self):
        table = web.table(self.body, self.tokens[0])
        scoped = output_view(table, self.template, row_keys=['|same-report|2'], column_ids=['fps_avg'])
        scoped['rows'][0]['cells'][0]['v'] = 1234
        self.assertEqual(table['rows'][1]['cells'][3]['v'], 47.0)
        self.assertEqual(len(table['columns']), 4)


if __name__ == '__main__':
    unittest.main()
