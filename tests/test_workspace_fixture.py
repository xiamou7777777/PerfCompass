# -*- coding: utf-8 -*-
"""The optional browser fixture really produces 1,000 labelled rows through the production table builder."""
import unittest

from core.catalog import default_columns_for
from core.fetch import ReportData
from core.table import build_table
from tests.serve_workspace_fixture import LARGE_CASE_IDS, large_records


class LargeFixtureTests(unittest.TestCase):
    def test_large_fixture_preserves_demo_ids_and_builds_a_thousand_rows(self):
        by_id = large_records(ReportData)
        self.assertTrue({'101', '102', '201'}.isdisjoint(by_id))
        reports = [by_id[str(number)] for number in LARGE_CASE_IDS]
        self.assertEqual(len(reports), 20)
        for report in reports:
            self.assertIs(by_id[report.report_id], report)
            self.assertEqual(50, len({label['id'] for label in report.labels}))
        selection = [{'report_id': r.report_id, 'labels': [l['id'] for l in r.labels]} for r in reports]
        columns = default_columns_for('Android')
        table = build_table(reports, selection, {'platform': 'Android', 'columns': columns})
        self.assertEqual(len(table['rows']), 1000)
        self.assertEqual([c['id'] for c in table['columns']], columns)
        self.assertEqual(len({row['key'] for row in table['rows']}), 1000)
        self.assertEqual(table['rows'][0]['cells'][columns.index('fps_avg')]['v'], 60)
