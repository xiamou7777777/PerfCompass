# -*- coding: utf-8 -*-
"""core/catalog.py 的单元测试（不依赖网络 / token / Flask）。

覆盖：
  · 严格单平台：混平台报错、显式平台过滤、无报告时按平台出标准目录
  · 标准指标顺序与平台限制（Memory Detail / Normalized CPU / InterFrame / iOS 专属）
  · available 只认真实有限数字（0 有效，bool/NaN/Inf/字符串无效）
  · 不把 metrics_available / 未登记字段（线程 CPU、CPU 核心、iOS 能耗）造成新指标
  · 动态只保留真实 GPU Counter（gc: 原始字段）
  · 旧 d:/gc: 的 canonical 迁移、无匹配动态列移除、gpu_merged 不进新目录
  · fps_interframe 缺 inter_frame 时返回 None（不造假的 fps）
  · default_columns_for / template_for_platform（深拷贝、规则裁剪、tiers 保留）
"""
from __future__ import annotations

import copy
import unittest

from core import catalog as C


class FakeReport:
    """最小报告替身：测试只需要 platform / labels / all_stats / declared。"""

    def __init__(self, platform="Android", labels=None, all_stats=None, declared=None):
        self.platform = platform
        self.labels = labels or []
        self.all_stats = all_stats or {}
        self.declared = declared or []


def _ids(cat):
    return [it["id"] for g in cat["groups"] for it in g["items"]]


def _item(cat, mid):
    for g in cat["groups"]:
        for it in g["items"]:
            if it["id"] == mid:
                return it
    return None


def _group_items(cat, name):
    for g in cat["groups"]:
        if g["name"] == name:
            return g["items"]
    return []


class StrictPlatformCatalogTest(unittest.TestCase):
    # ------------------------------------------------------------------ 平台
    def test_mixed_reports_require_platform(self):
        android = FakeReport("Android", labels=[{"stats": {"fps_avg": 30.0}}])
        ios = FakeReport("iOS", labels=[{"stats": {"fps_avg": 60.0}}])
        with self.assertRaises(ValueError):
            C.build_catalog([android, ios])

    def test_explicit_platform_filters_reports(self):
        android = FakeReport("Android", labels=[{"stats": {"fps_avg": 30.0}}])
        ios = FakeReport("iOS", labels=[{"stats": {"fps_avg": 60.0}}])
        cat = C.build_catalog([android, ios], platform="Android")
        self.assertEqual(cat["platform"], "Android")
        self.assertEqual(cat["platforms"], ["Android"])
        self.assertEqual(_item(cat, "fps_avg")["available"], ["Android"])
        self.assertIsNone(_item(cat, "gpu_device"))
        self.assertIsNone(_item(cat, "real_avg"))

    def test_no_reports_requires_platform(self):
        with self.assertRaises(ValueError):
            C.build_catalog([])

    def test_no_reports_but_platform_gives_standard_groups(self):
        cat = C.build_catalog([], "iOS")
        ids = _ids(cat)
        self.assertNotIn("gpu_merged", ids)
        self.assertIn("gpu_tiler", ids)
        self.assertIn("real_avg", ids)
        self.assertIn("en_cpu", ids)
        self.assertNotIn("md_native", ids)
        self.assertNotIn("ncpu_app", ids)
        self.assertNotIn("inter_frame", ids)
        self.assertEqual(_item(cat, "fps_avg")["available"], [])
        names = [g["name"] for g in cat["groups"]]
        self.assertEqual(names[0], "基础信息")
        self.assertEqual(names[-1], "判定")
        self.assertEqual(names[1], "FPS")

    def test_pc_platform_alias(self):
        cat = C.build_catalog([], "PC")
        self.assertEqual(cat["platform"], "Windows")
        self.assertNotIn("gpu_usage", _ids(cat))
        # Windows 内存用专属字段（WorkingSet 等），不再复用移动端 Memory 列
        self.assertIn("win_ws_avg", _ids(cat))
        self.assertNotIn("mem_avg", _ids(cat))

    # -------------------------------------------------------------- 标准目录
    def test_no_unregistered_metrics_are_invented(self):
        rep = FakeReport(
            "Android",
            labels=[{"stats": {
                "thread_cpu_RenderThread_avg": 0.04,
                "cpu_core0_usage_avg": 85.39,
                "energy_cpu_avg": 900.0,
                "memory_java_heap_avg": 50.0,
                "mem_javaheap_avg": 50.0,
                "fps_avg": 30.0,
            }}],
            declared=["thread_cpu_RenderThread", "cpu_core0_usage",
                      "energy_cpu", "memory_real", "fps"],
        )
        cat = C.build_catalog([rep], "Android")
        ids = _ids(cat)
        self.assertFalse([i for i in ids if i.startswith("d:")])
        names = [g["name"] for g in cat["groups"]]
        for bad in ("线程 CPU", "CPU 核心", "能耗 (iOS)", "iOS 专属", "其他指标"):
            self.assertNotIn(bad, names)
        # memory_ 与 mem_ 只能归一成一条标准指标，不能重复
        self.assertEqual(ids.count("md_java"), 1)
        self.assertNotIn("memory_java_heap_avg", ids)
        self.assertNotIn("mem_javaheap_avg", ids)
        self.assertNotIn("real_avg", ids)          # iOS 专属，不应出现在 Android 目录

    def test_platform_restrictions(self):
        android_ids = _ids(C.build_catalog([], "Android"))
        ios_ids = _ids(C.build_catalog([], "iOS"))
        harmony_ids = _ids(C.build_catalog([], "HarmonyOS"))
        windows_ids = _ids(C.build_catalog([], "Windows"))

        for mid in ("md_native", "md_java", "ncpu_app", "inter_frame", "fps_interframe", "gpu_usage"):
            self.assertIn(mid, android_ids, mid)
            self.assertNotIn(mid, ios_ids, mid)
        for mid in ("real_avg", "xcode_avg", "gpu_tiler", "en_cpu", "ios_ctx"):
            self.assertIn(mid, ios_ids, mid)
            self.assertNotIn(mid, android_ids, mid)
        # 鸿蒙是另一套内存明细字段，不复用安卓 Memory Detail（未知字段走自适应 ad:）
        self.assertNotIn("md_native", harmony_ids)
        self.assertNotIn("md_java", harmony_ids)
        self.assertNotIn("ncpu_app", harmony_ids)
        self.assertNotIn("inter_frame", harmony_ids)
        self.assertIn("gpu_usage", harmony_ids)
        self.assertNotIn("md_native", windows_ids)
        self.assertNotIn("gpu_usage", windows_ids)
        # Switch 专属内存指标只在 Switch 目录
        switch_ids = _ids(C.build_catalog([], "Switch"))
        for mid in ("sw_avail", "sw_used", "sw_mono_used", "sw_threads"):
            self.assertIn(mid, switch_ids, mid)
            self.assertNotIn(mid, android_ids, mid)
            self.assertNotIn(mid, windows_ids, mid)

    # ------------------------------------------------------------ available
    def test_available_strict_numbers(self):
        stats = {
            "fps_avg": 0.0,                     # 0 有效
            "ftime_stability_avg": True,        # bool 拒绝
            "jank_per_hour": float("nan"),      # NaN 拒绝
            "fps_std": float("inf"),            # Inf 拒绝
            "fps_1_percent_low": "12.5",        # 字符串拒绝
            "fps_min": 3.5,
            "cpu_app_avg": None,
        }
        rep = FakeReport("Android", labels=[{"stats": stats}])
        cat = C.build_catalog([rep], "Android")
        self.assertEqual(_item(cat, "fps_avg")["available"], ["Android"])
        self.assertEqual(_item(cat, "fps_min")["available"], ["Android"])
        self.assertEqual(_item(cat, "smooth")["available"], [])
        self.assertEqual(_item(cat, "jank")["available"], [])
        self.assertEqual(_item(cat, "fps_std")["available"], [])
        self.assertEqual(_item(cat, "fps_1low")["available"], [])
        self.assertEqual(_item(cat, "cpu_app")["available"], [])

    def test_available_uses_all_stats_too(self):
        rep = FakeReport("Android", labels=[], all_stats={"cpu_app_avg": 10.0})
        cat = C.build_catalog([rep], "Android")
        self.assertEqual(_item(cat, "cpu_app")["available"], ["Android"])

    def test_fps_interframe_requires_both_values(self):
        m = C.METRICS["fps_interframe"]
        self.assertIsNone(C.metric_value(m, {"fps_avg": 30.0}, "Android"))
        self.assertEqual(C.metric_value(m, {"fps_avg": 30.0, "inter_frame_avg": 2.5},
                                        "Android"), 32.5)
        self.assertIsNone(C.metric_value(m, {"fps_avg": True, "inter_frame_avg": 2.5},
                                        "Android"))
        cat = C.build_catalog([FakeReport("Android", labels=[{"stats": {"fps_avg": 30.0}}])],
                              "Android")
        self.assertEqual(_item(cat, "fps_interframe")["available"], [])
        cat2 = C.build_catalog(
            [FakeReport("Android", labels=[{"stats": {
                "fps_avg": 30.0, "inter_frame_avg": 2.5}}])],
            "Android")
        self.assertEqual(_item(cat2, "fps_interframe")["available"], ["Android"])

    # --------------------------------------------------------- GPU Counter
    def test_only_real_gpu_counters_are_dynamic(self):
        stats = {
            "GPU A_GpuCounterData_Busy_avg": 3.2,
            "GPU A_GpuCounterData_Busy_delta": True,     # bool 忽略
            "GPU A_GpuCounterData_Ok_delta": 1.0,
            "GPU A_GpuCounterData_Str_avg": "x",         # 字符串忽略
            "thread_cpu_X_avg": 2.0,                     # 未登记字段忽略
        }
        rep = FakeReport("Android", labels=[{"stats": stats}])
        cat = C.build_catalog([rep], "Android")
        counters = _group_items(cat, "GPU Counter")
        self.assertEqual({it["id"] for it in counters}, {
            "gc:GPU A_GpuCounterData_Busy_avg",
            "gc:GPU A_GpuCounterData_Ok_delta",
        })
        for it in counters:
            self.assertEqual(it["available"], ["Android"])
        # iOS 没有 counter 时不出现空分组
        cat_ios = C.build_catalog([FakeReport("iOS", labels=[{"stats": {"fps_avg": 60.0}}])],
                                  "iOS")
        self.assertNotIn("GPU Counter", [g["name"] for g in cat_ios["groups"]])

    # ------------------------------------------------------------ 平台支持
    def test_supports_platform(self):
        self.assertTrue(C.supports_platform("info:case_name", "iOS"))
        self.assertTrue(C.supports_platform("fps_avg", "Android"))
        self.assertTrue(C.supports_platform("fps_avg", "iOS"))
        self.assertTrue(C.supports_platform("md_native", "Android"))
        self.assertFalse(C.supports_platform("md_native", "iOS"))
        self.assertTrue(C.supports_platform("ncpu_app", "Android"))
        self.assertFalse(C.supports_platform("ncpu_app", "iOS"))
        self.assertTrue(C.supports_platform("inter_frame", "Android"))
        self.assertFalse(C.supports_platform("inter_frame", "iOS"))
        self.assertTrue(C.supports_platform("real_avg", "iOS"))
        self.assertFalse(C.supports_platform("real_avg", "Android"))
        self.assertTrue(C.supports_platform("gpu_tiler", "iOS"))
        self.assertFalse(C.supports_platform("gpu_tiler", "Android"))
        self.assertFalse(C.supports_platform("gpu_merged", "iOS"))
        self.assertFalse(C.supports_platform("no_such_metric", "Android"))
        self.assertTrue(C.supports_platform("gc:GPU A_GpuCounterData_Busy_avg", "Android"))

    # -------------------------------------------------------------- 旧列迁移
    def test_canonical_legacy_aliases(self):
        cases_ios = {
            "d:memory_real_avg": "real_avg",
            "d:memory_xcode_avg": "xcode_avg",
            "d:energy_cpu_avg": "en_cpu",
            "d:energy_gpu_avg": "en_gpu",
            "d:ios_ctx_switch_avg": "ios_ctx",
            "d:ios_wakeup_avg": "ios_wakeup",
        }
        for old, want in cases_ios.items():
            self.assertEqual(C.canonical_column_id(old, "iOS"), want, old)

        cases_android = {
            "d:memory_java_heap_avg": "md_java",
            "d:cpu_normalized_app_avg": "ncpu_app",
            "d:cpu_normalized_total_avg": "ncpu_total",
            "d:frame_time_avg": "ftime_avg",
            "d:one_percent_low_avg": "fps_1low",
            "md_native": "md_native",
            "gpu_usage": "gpu_usage",
        }
        for old, want in cases_android.items():
            self.assertEqual(C.canonical_column_id(old, "Android"), want, old)

        self.assertIsNone(C.canonical_column_id("d:memory_real_avg", "Android"))
        self.assertIsNone(C.canonical_column_id("d:cpu_normalized_app_avg", "iOS"))
        self.assertIsNone(C.canonical_column_id("d:cpu_normalized_core0_avg", "Android"))
        # 自适应：未登记的数值字段不再丢弃，迁到通用自适应列 ad:（逐核/逐线程噪声除外）
        self.assertEqual(C.canonical_column_id("d:unknown_avg", "Android"), "ad:unknown_avg")
        self.assertEqual(C.canonical_column_id("d:big_jank_avg", "Android"), "ad:big_jank_avg")
        # 旧合并列按平台拆回真实 GPU 指标（它本身不进新目录）
        self.assertEqual(C.canonical_column_id("gpu_merged", "Android"), "gpu_usage")
        self.assertEqual(C.canonical_column_id("gpu_merged", "HarmonyOS"), "gpu_usage")
        self.assertEqual(C.canonical_column_id("gpu_merged", "iOS"), "gpu_device")
        self.assertIsNone(C.canonical_column_id("gpu_merged", "Windows"))
        self.assertIsNone(C.canonical_column_id("md_native", "iOS"))

    def test_canonical_gpu_counter(self):
        self.assertEqual(C.canonical_column_id("gc:GPU A_GpuCounterData_B_avg", "Android"),
                         "gc:GPU A_GpuCounterData_B_avg")
        self.assertEqual(C.canonical_column_id("d:GPU A_GpuCounterData_B_avg", "Android"),
                         "gc:GPU A_GpuCounterData_B_avg")
        self.assertEqual(C.canonical_column_id("d:dyn_GPU_ALU_EFU", "iOS"),
                         "gc:dyn_GPU_ALU_EFU")

    def test_metric_def_legacy(self):
        self.assertEqual(C.metric_def("d:memory_real_avg")["id"], "real_avg")
        self.assertEqual(C.metric_def("d:unknown_avg")["id"], "ad:unknown_avg")
        self.assertEqual(C.metric_def("gc:GPU A_GpuCounterData_B_avg")["id"],
                         "gc:GPU A_GpuCounterData_B_avg")
        # gpu_merged 仍可识别（老模板不 KeyError），但不会进新目录
        self.assertIsNotNone(C.metric_def("gpu_merged"))
        self.assertNotIn("gpu_merged", _ids(C.build_catalog([], "iOS")))

    # ---------------------------------------------------------------- 默认列
    def test_default_columns_for(self):
        android = C.default_columns_for("Android")
        ios = C.default_columns_for("iOS")
        windows = C.default_columns_for("Windows")
        for cols in (android, ios, windows):
            self.assertNotIn("gpu_merged", cols)
            self.assertIn("info:device_model", cols)
            self.assertIn("info:device", cols)
            self.assertNotIn("info:serial", cols)
        self.assertIn("gpu_usage", android)
        self.assertIn("mem_avg", android)
        self.assertIn("gpu_device", ios)
        self.assertIn("mem_avg", ios)
        self.assertIn("mem_peak", ios)
        self.assertNotIn("real_avg", ios)
        self.assertNotIn("gpu_device", android)
        self.assertNotIn("real_avg", android)
        self.assertNotIn("gpu_usage", windows)
        self.assertNotIn("gpu_device", windows)
        self.assertIn("win_ws_avg", windows)
        self.assertIn("win_ws_peak", windows)
        self.assertNotIn("mem_avg", windows)
        self.assertIn("fps_avg", windows)

    # ------------------------------------------------------------ 模板适配
    def test_template_for_platform_deepcopy_and_prune(self):
        tpl = {
            "name": "t",
            "columns": ["info:case_name", "gpu_merged", "md_native",
                        "d:memory_real_avg", "gc:abc", "fps_avg", "fps_avg"],
            "rules": [
                {"metric": "gpu_merged", "scope": "all", "op": "ge", "v1": 1},
                {"metric": "md_native", "scope": "all", "op": "ge", "v1": 1},
                {"metric": "fps_avg", "scope": "platform:Android", "op": "ge", "v1": 25},
                {"metric": "fps_avg", "scope": "platform:iOS", "op": "ge", "v1": 55},
                {"metric": "d:memory_real_avg", "scope": "all", "op": "le", "v1": 3000},
                {"metric": "jank", "scope": "tier:高", "op": "le", "v1": 60},
            ],
            "tiers": [{"name": "高", "devices": ["iPhone 17"]}],
            "styles": {"fail": "red_bold", "pass": "none"},
        }
        original = copy.deepcopy(tpl)
        out = C.template_for_platform(tpl, "iOS")

        self.assertEqual(out["platform"], "iOS")
        self.assertEqual(out["columns"],
                         ["info:case_name", "gpu_device", "real_avg", "gc:abc", "fps_avg"])
        self.assertEqual([r["metric"] for r in out["rules"]],
                         ["gpu_device", "fps_avg", "real_avg", "jank"])
        self.assertEqual([r["scope"] for r in out["rules"]],
                         ["all", "platform:iOS", "all", "tier:高"])
        self.assertEqual(out["tiers"], [{"name": "高", "devices": ["iPhone 17"]}])
        self.assertEqual(out["styles"], {"fail": "red_bold", "pass": "none"})
        # 原模板不被改动
        self.assertEqual(tpl, original)
        self.assertNotIn("platform", tpl)

    def test_template_dedupes_memory_aliases(self):
        tpl = {"columns": ["d:memory_real_avg", "d:mem_real_avg", "fps_avg"]}
        out = C.template_for_platform(tpl, "iOS")
        self.assertEqual(out["columns"], ["real_avg", "fps_avg"])

    def test_template_for_platform_android_legacy_memory(self):
        tpl = {"columns": ["d:memory_java_heap_avg", "md_native", "ncpu_app"]}
        out = C.template_for_platform(tpl, "Android")
        self.assertEqual(out["columns"], ["md_java", "md_native", "ncpu_app"])
        self.assertNotIn("gpu_merged", out["columns"])

    def test_template_for_platform_pc_scope_normalized(self):
        tpl = {"columns": ["fps_avg"],
               "rules": [{"metric": "fps_avg", "scope": "platform:PC",
                          "op": "ge", "v1": 30},
                         {"metric": "fps_avg", "scope": "platform:Android",
                          "op": "ge", "v1": 20}]}
        out = C.template_for_platform(tpl, "Windows")
        self.assertEqual(out["platform"], "Windows")
        self.assertEqual([r["scope"] for r in out["rules"]], ["platform:Windows"])

    # ---------------------------------------------------------- 指标定义保障
    def test_catalog_default_columns_match_helper(self):
        for p in ("Android", "iOS", "HarmonyOS", "Windows"):
            cat = C.build_catalog([], p)
            self.assertEqual(cat["default_columns"], C.default_columns_for(p))

    def test_standard_labels_and_order_preserved(self):
        cat = C.build_catalog([], "Android")
        self.assertEqual(_item(cat, "fps_avg")["label"], "Avg(FPS)")
        self.assertEqual(_item(cat, "jank")["label"], "Jank(卡顿) (/10min)")
        names = [g["name"] for g in cat["groups"]]
        self.assertEqual(names[:4], ["基础信息", "FPS", "CPU", "Memory"])


if __name__ == "__main__":
    unittest.main()
