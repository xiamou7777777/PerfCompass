# -*- coding: utf-8 -*-
"""表格 Label 选择回归：前端/存储层把 label id 规范成字符串后仍能命中行。"""
import unittest
from types import SimpleNamespace

from core.table import build_table


def make_report():
    label = {"id": 1, "name": "场景A", "start": 0, "end": 10, "duration": 10,
             "stats": {"fps_avg": 60.0}}
    return SimpleNamespace(
        report_id="r-1", device="device-x", platform="Android",
        labels=[label], all_stats={"fps_avg": 55.0},
        meta={"case_name": "报告A", "duration_sec": 10},
    )


class TableLabelTests(unittest.TestCase):
    def tpl(self):
        return {"columns": ["info:case_name", "info:label"], "rules": [], "tiers": [],
                "styles": {}}

    def test_numeric_label_id_matches(self):
        tbl = build_table([make_report()],
                          [{"report_id": "r-1", "labels": [1], "all": False}], self.tpl())
        self.assertEqual(len(tbl["rows"]), 1)
        self.assertEqual(tbl["rows"][0]["label_id"], 1)

    def test_string_label_id_matches(self):
        tbl = build_table([make_report()],
                          [{"report_id": "r-1", "labels": ["1"], "all": False}], self.tpl())
        self.assertEqual(len(tbl["rows"]), 1)
        self.assertEqual(tbl["rows"][0]["label_id"], 1)

    def test_other_label_id_skipped(self):
        tbl = build_table([make_report()],
                          [{"report_id": "r-1", "labels": ["2"], "all": False}], self.tpl())
        self.assertEqual(tbl["rows"], [])

    def test_all_plus_label_adds_two_rows(self):
        tbl = build_table([make_report()],
                          [{"report_id": "r-1", "labels": ["1"], "all": True}], self.tpl())
        self.assertEqual(len(tbl["rows"]), 2)
        self.assertEqual({r["label_id"] for r in tbl["rows"]}, {1, "all"})


if __name__ == "__main__":
    unittest.main()
