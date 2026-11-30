"""同一份离线样本验证预览接口、筛选/列投影后的真实 Excel 和报告集。"""
import asyncio
from contextlib import closing
import io
import tempfile
import unittest
from unittest.mock import patch

from openpyxl import load_workbook

import app as web
from core import storage
from core.fetch import ReportData, user_id


class DeviceBaselineTests(unittest.TestCase):
    def setUp(self):
        self.a, self.b = map(user_id, ('sample-a', 'sample-b'))
        reports = []
        for aid, rid, model, *fps in [(self.a, 'shared', 'A', 60, 50),
                                       (self.b, 'shared', 'B', 45, 48),
                                       (self.a, 'other', 'C', 66)]:
            report = ReportData(rid)
            report.account_id, report.platform = aid, 'Android'
            report.meta = {'case_name': '运行 ' + model, 'device': model}
            report.labels = [{'id': str(i), 'name': '片段' + str(i), 'stats': {'fps_avg': value},
                              'start': 1, 'end': 2, 'duration': 1} for i, value in enumerate(fps, 1)]
            reports.append(report)
        self.ctx = {'multi': True, 'settings_uid': self.a, 'accounts': [{'account_id': self.a}]}
        self.body = {'platform': 'Android', 'template': {'columns': ['info:case_name', 'info:label', 'fps_avg']},
                     'selection': [{'report_id': r.report_id, 'account_id': r.account_id,
                                    'labels': [s['id'] for s in r.labels]} for r in reports]}
        self.a1 = f'{self.a}|shared|1'
        self.b1, self.b2 = [f'{self.b}|shared|{n}' for n in (1, 2)]
        for p in (patch.object(web, '_require_selected', return_value=reports),
                  patch.object(web.storage, 'get_settings', return_value={'aliases': {'A': '同一昵称', 'B': '同一昵称'}}),
                  patch.object(web, '_TABLE_CACHE', {})):
            p.start()
            self.addCleanup(p.stop)

    def book(self, **changes):
        response = web._export_result(self.ctx, dict(self.body, **changes))

        async def collect():
            return b''.join([chunk async for chunk in response.body_iterator])

        return load_workbook(io.BytesIO(asyncio.run(collect())), read_only=True)

    def test_filtered_export_and_preview_use_exact_account_and_device_not_display_alias(self):
        refs = {'baseline': {'key': self.a1}, 'device_baselines': [{'key': self.b1}]}
        table, *_ = web._table_ctx(self.ctx, dict(self.body, **refs))
        rows = {r['key']: r for r in table['rows']}
        self.assertEqual(rows[self.b2]['cells'][-1]['diff'], 3)
        self.assertEqual(rows[f'{self.a}|other|1']['cells'][-1]['diff'], 6)  # C 无设备基线，回到主基线
        with closing(self.book(row_keys=[self.b2], column_ids=['fps_avg'], **refs)) as book:
            record = list(book['基线对比'].values)[2]
            self.assertEqual(record[2:5], (45, 48, 3))
            self.assertIn('运行 B', record[6])  # 只导出指标也不丢报告/场景名称
            self.assertIn('片段1', record[6])
            self.assertEqual(record[7], self.b1)

    def test_device_only_does_not_compare_unmatched_or_self_and_cache_tracks_order(self):
        for ordered, expected in [([self.b1, self.b2], 3), ([self.b2, self.b1], -3)]:
            with self.subTest(ordered=ordered), closing(self.book(
                device_baselines=[{'key': k} for k in ordered], column_ids=['fps_avg'])) as book:
                self.assertIn('基线对比', book.sheetnames)
                records = list(book['基线对比'].values)[2:]
                self.assertEqual([(r[4], r[7]) for r in records], [(expected, ordered[0])])

    def test_report_set_roundtrip_and_legacy_primary(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(storage, 'BASE', tmp):
            base = {'id': 'rs', 'name': '回归', 'report_ids': ['shared'], 'baseline': 'shared|1'}
            storage.save_report_set(self.a, dict(base, device_baseline_keys=[self.b1, self.a1, self.b1]))
            item = storage.list_report_sets(self.a)[0]
            self.assertEqual(item['baseline'], 'shared|1')
            self.assertEqual(item.get('device_baseline_keys'), [self.b1, self.a1])
            updated = storage.save_report_set(self.a, base)
            self.assertEqual(updated.get('device_baseline_keys'), [])


if __name__ == '__main__':
    unittest.main()
