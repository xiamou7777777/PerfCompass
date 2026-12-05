# -*- coding: utf-8 -*-
"""多平台（Android / iOS / Switch / 主机 / 鸿蒙）指标目录与自适应回归测试。

覆盖：
  · Android 内存明细补齐 Cursor / Other mtrack（真实报告字段 mem_cursor_avg 等）
  · Switch 专属内存指标（官方命名/单位，MonoHeap 为 KB）
  · 通用标签动态族 td:：PlayStation/Xbox/CustomData/trafficData/GpuGroup 及未来新标签
  · 线程 CPU / TableName 标签不出列（洪水/字符串）
  · JSON 统计块（ps_statistic 等）展开成平铺字段
  · 鸿蒙不复用安卓 Memory Detail，未知内存字段走自适应 ad:
"""
from __future__ import annotations

import unittest

from core import catalog as C
from core import parse


class FakeReport:
    def __init__(self, platform="Android", labels=None, all_stats=None):
        self.platform = platform
        self.labels = labels or []
        self.all_stats = all_stats or {}


def _ids(cat):
    return [it["id"] for g in cat["groups"] for it in g["items"]]


def _item(cat, mid):
    for g in cat["groups"]:
        for it in g["items"]:
            if it["id"] == mid:
                return it
    return None


class AndroidMemoryDetailTest(unittest.TestCase):
    def test_cursor_and_other_mtrack_registered(self):
        self.assertEqual(C.METRICS["md_cursor"]["src"], "mem_cursor_avg")
        self.assertEqual(C.METRICS["md_cursor"]["label"], "Avg(Cursor) [MB]")
        self.assertEqual(C.METRICS["md_othermtrack"]["src"], "mem_other_mtrack_avg")
        self.assertEqual(C.METRICS["md_othermtrack"]["label"], "Avg(Other mtrack) [MB]")
        self.assertEqual(C.METRIC_GROUP["md_cursor"], "Memory Detail")

    def test_available_from_real_stats(self):
        rep = FakeReport("Android", all_stats={"mem_cursor_avg": 12.5, "mem_other_mtrack_avg": 3.0})
        cat = C.build_catalog([rep], "Android")
        self.assertEqual(_item(cat, "md_cursor")["available"], ["Android"])
        self.assertEqual(_item(cat, "md_othermtrack")["available"], ["Android"])
        # 不再以自适应列重复出现
        self.assertNotIn("ad:mem_cursor_avg", _ids(cat))

    def test_memory_detail_android_only(self):
        for plat in ("iOS", "HarmonyOS", "Windows", "Switch"):
            self.assertNotIn("md_cursor", _ids(C.build_catalog([], plat)), plat)


class SwitchMemoryTest(unittest.TestCase):
    def test_switch_metrics_and_units(self):
        cat = C.build_catalog([], "Switch")
        ids = _ids(cat)
        for mid in ("sw_avail", "sw_used", "sw_heap", "sw_heap_alloc", "sw_program",
                    "sw_threadstack", "sw_threads", "sw_mono_reserved", "sw_mono_used"):
            self.assertIn(mid, ids, mid)
        self.assertEqual(C.METRICS["sw_avail"]["label"], "Avg(TotalAvailableMemorySize) [MB]")
        self.assertEqual(C.METRICS["sw_mono_used"]["label"], "Avg(MonoHeapUsedSize) [KB]")
        self.assertEqual(C.METRICS["sw_threads"]["label"], "Avg(ThreadCount)")

    def test_switch_values(self):
        rep = FakeReport("Switch", all_stats={"avl_mem_avg": 1024.0, "unity_mono_heap_used_avg": 2048.5})
        cat = C.build_catalog([rep], "Switch")
        self.assertEqual(_item(cat, "sw_avail")["available"], ["Switch"])
        v = C.metric_value(C.METRICS["sw_mono_used"], rep.all_stats, "Switch")
        self.assertAlmostEqual(v, 2048.5)   # KB 原值，不换算


class TaggedFamilyTest(unittest.TestCase):
    def test_known_tags(self):
        cases = {
            "Title_PlayStationData_GpuUsage_avg": ("PlayStation", "[Title] GpuUsage (avg)"),
            "Game_XboxData_CpuUsage_avg": ("Xbox", "[Game] CpuUsage (avg)"),
            "App_CustomData_ConnectionCount_avg": ("Custom Data", "[App] ConnectionCount (avg)"),
            "eth0_trafficData_recv_bytes_avg": ("Traffic", "[eth0] recv_bytes (avg)"),
            "Node_GpuGroup_Busy_avg": ("GPU Group", "[Node] Busy (avg)"),
        }
        for key, (group, label) in cases.items():
            d = C.tagged_def(key)
            self.assertIsNotNone(d, key)
            self.assertEqual(d["id"], "td:" + key)
            self.assertEqual(d["group"], group, key)
            self.assertEqual(d["label"], label, key)

    def test_future_tag_auto_recognized(self):
        # 以后出现的新标签（_XxxData_）无需改代码即可出列
        d = C.tagged_def("Foo_NewSensorData_Bar_avg")
        self.assertIsNotNone(d)
        self.assertEqual(d["label"], "[Foo] Bar (avg)")
        self.assertTrue(C.is_tagged_key("Foo_NewSensorData_Bar_avg"))

    def test_skip_tags(self):
        for key in ("GPU General_GpuCounterData_% Busy_avg",   # 走 gc:
                    "123_ThreadCpuUsage_GameThread_avg",       # 线程洪水
                    "x_TableName_y_avg"):                      # 字符串
            self.assertIsNone(C.tagged_def(key), key)
            self.assertFalse(C.is_tagged_key(key), key)

    def test_build_catalog_tagged_columns(self):
        rep = FakeReport("PlayStation", all_stats={
            "Title_PlayStationData_GpuUsage_avg": 55.0,
            "Title_PlayStationData_CpuUsage_avg": 30.0,
            "fps_avg": 60.0,
        })
        cat = C.build_catalog([rep], "PlayStation")
        ids = _ids(cat)
        self.assertIn("td:Title_PlayStationData_GpuUsage_avg", ids)
        names = [g["name"] for g in cat["groups"]]
        self.assertIn("PlayStation", names)
        self.assertEqual(_item(cat, "td:Title_PlayStationData_GpuUsage_avg")["available"], ["PlayStation"])

    def test_thread_cpu_tag_not_column(self):
        rep = FakeReport("Android", all_stats={
            "123_ThreadCpuUsage_GameThread_avg": 10.0,
            "fps_avg": 60.0,
        })
        ids = _ids(C.build_catalog([rep], "Android"))
        self.assertFalse([i for i in ids if "ThreadCpuUsage" in i])

    def test_canonical_and_group(self):
        key = "Title_PlayStationData_GpuUsage_avg"
        mid = "td:" + key
        self.assertEqual(C.canonical_column_id(mid, "PlayStation"), mid)
        self.assertEqual(C.group_of(mid), "PlayStation")
        self.assertIsNotNone(C.metric_def(mid))
        # 旧 d: 迁移到 td:
        self.assertEqual(C.canonical_column_id("d:" + key, "PlayStation"), mid)

    def test_adaptive_does_not_claim_tagged(self):
        self.assertIsNone(C.adaptive_def("Title_PlayStationData_GpuUsage_avg"))
        self.assertIsNone(C.adaptive_def("GPU General_GpuCounterData_% Busy_avg"))


class StatisticBlobTest(unittest.TestCase):
    def test_expand_json_blob(self):
        stats = {
            "fps_avg": 60.0,
            "ps_statistic": '{"Title_PlayStationData_GpuUsage_avg": 55.5, "x": "str", "b": true}',
            "xbox_statistic": "",
        }
        out = parse.expand_statistic_blobs(stats)
        self.assertEqual(out["Title_PlayStationData_GpuUsage_avg"], 55.5)
        self.assertNotIn("x", out)          # 字符串不合并
        self.assertNotIn("b", out)          # bool 不合并
        self.assertEqual(out["fps_avg"], 60.0)

    def test_parse_label_stats_keeps_json_value(self):
        # 值含逗号：按首个逗号切，JSON 不被截断
        text = (
            "## All\n"
            "  label_id: 0\n"
            "  name: All\n"
            "  stats[2]{metric,value}:\n"
            "    fps_avg,60.0\n"
            '    ps_statistic,{"Title_PlayStationData_GpuUsage_avg":55.5,"n":1}\n'
        )
        labs = parse.parse_label_stats(text)
        st = labs[0]["stats"]
        self.assertEqual(st["fps_avg"], 60.0)
        self.assertEqual(st["Title_PlayStationData_GpuUsage_avg"], 55.5)
        self.assertEqual(st["n"], 1)

    def test_blob_flows_into_catalog(self):
        rep = FakeReport("Xbox", all_stats=parse.expand_statistic_blobs({
            "fps_avg": 60.0,
            "xbox_statistic": '{"Game_XboxData_CpuUsage_avg": 30.0}',
        }))
        cat = C.build_catalog([rep], "Xbox")
        self.assertIn("td:Game_XboxData_CpuUsage_avg", _ids(cat))


class HarmonyAdaptiveTest(unittest.TestCase):
    def test_harmony_unknown_memory_field_adaptive(self):
        rep = FakeReport("HarmonyOS", all_stats={"mem_arkts_heap_pss_avg": 88.0, "fps_avg": 60.0})
        cat = C.build_catalog([rep], "HarmonyOS")
        ids = _ids(cat)
        self.assertNotIn("md_native", ids)
        self.assertIn("ad:mem_arkts_heap_pss_avg", ids)
        self.assertEqual(C.group_of("ad:mem_arkts_heap_pss_avg"), "Memory")


if __name__ == "__main__":
    unittest.main()
