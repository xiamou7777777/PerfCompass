# -*- coding: utf-8 -*-
"""Windows(PC) 报告指标目录回归测试。

数值取自真实 PC 报告 0f263179-d8f1-4b04-a6e8-14eddd2ac676
（Windows 11 / i7-12700KF / RTX 3060×2）的整场统计，
字段名与单位换算口径对照 PerfDog Web Windows 端前端定义。
"""
import unittest

from core import catalog as C


class FakeReport:
    def __init__(self, platform="Windows", labels=None, all_stats=None):
        self.platform = platform
        self.labels = labels or []
        self.all_stats = all_stats or {}


# 真实报告整场统计的关键字段（节选）
PC_STATS = {
    "fps_avg": 59.2525,
    "cpu_app_avg": 10.7349,
    "cpu_sys_avg": 22.7105,
    "cpu_sys_le_60_avg": 100.0,
    "cpu_sys_utility_avg": 27.8298,
    "cpu_app_user_avg": 8.516,
    "cpu_app_kernel_avg": 2.2189,
    "cpu_clock_avg": 4310316885.4828,          # Hz
    "tree_cpu_app_avg": 10.7397,
    "tree_cpu_app_kernel_avg": 2.2214,
    "working_set_avg": 6600.5575,              # MB
    "working_set_max": 8456.5273,
    "private_working_set_avg": 3850.5438,
    "shareable_working_set_avg": 2750.0136,
    "private_bytes_avg": 7149.2035,
    "private_bytes_max": 9453.3594,
    "virtual_bytes_avg": 169328.0429,
    "sys_avai_mem_avg": 47653.7647,
    "sys_avai_mem_max": 49972.5977,
    "page_faults_avg": 8090.7744,
    "page_faults_max": 262448.0,
    "heap_allocated_avg": 0.0,
    "heap_committed_avg": 0.0,
    "heap_count_avg": 0.0,
    "heap_reserved_avg": 0.0,
    "draw_call_avg": 782.5253,
    "primitive_count_avg": 2074513.6761,
    "thread_count_avg": 133.1335,
    "io_read_bytes_avg": 25626521.9677,        # 字节
    "io_write_bytes_avg": 18412.026,
    "io_read_opt_count_avg": 106.2067,
    "io_write_opt_count_avg": 14.5799,
    "gpu_temp_avg_0": 57.8919,
    "gpu_temp_avg_1": 57.8919,
    "gpu_mem_dedicated_avg_0": 4305857786.1896,      # 字节
    "gpu_mem_shared_avg_0": 480359931.215,
    "gpu_mem_app_dedicated_avg_0": 3102643223.2417,
    "gpu_mem_app_shared_avg_0": 371392626.8411,
    "disk_read_speed_avg_0": 711.4326,               # KB/s
    "disk_write_speed_avg_0": 53.4028,
    "disk_queue_length_avg_0": 0.2243,
    "AppGUsage3D(0)_avg_0": 49.7538,
    "TotalGUsage3D(0)_avg_0": 54.5756,
    "AppGUsageCopy(4)_avg_0": 0.2263,
    "TotalGUsageCopy(9)_avg_0": 0.3032,
    # 非数据字段，不应进目录
    "id": 0.0,
    "processStats": "map[]",
    "ps_statistic": "",
    "xbox_statistic": "",
}


def _ids(cat):
    return [it["id"] for g in cat["groups"] for it in g["items"]]


class WindowsCatalogTest(unittest.TestCase):
    def setUp(self):
        self.rep = FakeReport("Windows", all_stats=PC_STATS)
        self.cat = C.build_catalog([self.rep], "Windows")
        self.ids = _ids(self.cat)

    # ---------------------------------------------------------- 目录完整性
    def test_windows_entries_present(self):
        for mid in ("cpu_app_user", "cpu_app_kernel", "cpu_clock", "tree_cpu",
                    "tree_cpu_user", "tree_cpu_kernel", "cpu_utility",
                    "win_ws_avg", "win_ws_peak", "win_ws_private", "win_ws_shareable",
                    "win_pb_avg", "win_pb_peak", "win_vb_avg", "win_vb_peak",
                    "win_avail_avg", "win_avail_peak", "win_pf_avg", "win_pf_peak",
                    "win_heap_committed", "win_heap_allocated", "win_heap_reserved",
                    "win_heap_count", "draw_call", "primitive_count",
                    "io_read_cnt", "io_read_bytes", "io_write_cnt", "io_write_bytes",
                    "thread_count", "handle_count"):
            self.assertIn(mid, self.ids, mid)

    def test_mobile_only_entries_absent(self):
        # PC 没有电池/屏幕/移动端温度，也不复用移动端内存字段
        for mid in ("mem_avg", "mem_peak", "virt_avg", "virt_peak", "avail_avg", "avail_max",
                    "pw_current", "pw_voltage", "pw_power", "pw_sum", "pw_fpower",
                    "pw_level", "pw_bright", "pw_refresh",
                    "t_cpu", "t_gpu", "t_battery", "t_thermal",
                    "md_native", "ncpu_app", "gpu_usage", "gpu_device"):
            self.assertNotIn(mid, self.ids, mid)

    def test_no_fake_columns_for_non_data_fields(self):
        for bad in ("id", "processStats", "ps_statistic", "xbox_statistic"):
            self.assertNotIn(bad, self.ids)
            self.assertNotIn("wd:" + bad, self.ids)

    # ---------------------------------------------------------- 取值正确性
    def test_total_cpu_reads_cpu_sys_on_windows(self):
        m = C.metric_def("cpu_total")
        self.assertAlmostEqual(C.metric_value(m, PC_STATS, "Windows"), 22.7105)
        # 移动端仍读 cpu_avg
        self.assertAlmostEqual(
            C.metric_value(m, {"cpu_avg": 35.0, "cpu_sys_avg": 22.7}, "Android"), 35.0)

    def test_memory_values(self):
        self.assertAlmostEqual(
            C.metric_value(C.metric_def("win_ws_avg"), PC_STATS, "Windows"), 6600.5575)
        self.assertAlmostEqual(
            C.metric_value(C.metric_def("win_ws_peak"), PC_STATS, "Windows"), 8456.5273)
        self.assertAlmostEqual(
            C.metric_value(C.metric_def("win_avail_avg"), PC_STATS, "Windows"), 47653.7647)

    def test_cpu_clock_hz_to_ghz(self):
        v = C.metric_value(C.metric_def("cpu_clock"), PC_STATS, "Windows")
        self.assertAlmostEqual(v, 4.310316885, places=6)

    def test_io_bytes_to_mb(self):
        v = C.metric_value(C.metric_def("io_read_bytes"), PC_STATS, "Windows")
        self.assertAlmostEqual(v, 25626521.9677 / 1048576, places=6)

    def test_heap_zero_is_valid(self):
        self.assertEqual(
            C.metric_value(C.metric_def("win_heap_allocated"), PC_STATS, "Windows"), 0.0)

    # ---------------------------------------------------------- wd: 动态列
    def test_dynamic_gpu_disk_groups(self):
        names = [g["name"] for g in self.cat["groups"]]
        self.assertIn("GPU", names)
        self.assertIn("Disk", names)
        for cid in ("wd:gpu_temp_avg_0", "wd:gpu_temp_avg_1",
                    "wd:gpu_mem_dedicated_avg_0", "wd:gpu_mem_app_dedicated_avg_0",
                    "wd:disk_read_speed_avg_0", "wd:disk_queue_length_avg_0",
                    "wd:AppGUsage3D(0)_avg_0", "wd:TotalGUsageCopy(9)_avg_0"):
            self.assertIn(cid, self.ids, cid)
        # delta（极差）不是 Web 统计表口径，不进目录
        self.assertNotIn("wd:gpu_temp_delta_0", self.ids)

    def test_dynamic_labels_and_units(self):
        cases = {
            "wd:gpu_temp_avg_0": "Avg(GTemp0) [℃]",
            "wd:gpu_temp_avg_1": "Avg(GTemp1) [℃]",
            "wd:gpu_mem_dedicated_avg_0": "Avg(Dedicated0) [MB]",
            "wd:gpu_mem_app_dedicated_avg_0": "Avg(AppDedicated0) [MB]",
            "wd:gpu_mem_app_shared_avg_0": "Avg(AppShared0) [MB]",
            "wd:disk_read_speed_avg_0": "Avg(DiskRead0) [KB/s]",
            "wd:disk_write_speed_avg_0": "Avg(DiskWrite0) [KB/s]",
            "wd:disk_queue_length_avg_0": "Avg(DiskQueueLength0)",
            "wd:AppGUsage3D(0)_avg_0": "Avg(AppGUsage3D(0)) [%]",
            "wd:TotalGUsage3D(0)_avg_0": "Avg(TotalGUsage3D(0)) [%]",
        }
        for cid, label in cases.items():
            self.assertEqual(C.metric_def(cid)["label"], label, cid)

    def test_dynamic_gpu_mem_bytes_to_mb(self):
        m = C.metric_def("wd:gpu_mem_dedicated_avg_0")
        v = C.metric_value(m, PC_STATS, "Windows")
        self.assertAlmostEqual(v, 4305857786.1896 / 1048576, places=4)
        self.assertEqual(C.group_of("wd:gpu_mem_dedicated_avg_0"), "GPU")
        self.assertEqual(C.group_of("wd:disk_read_speed_avg_0"), "Disk")

    def test_dynamic_multi_gpu_engine_label(self):
        key = "AppGUsage3D(0)_avg_1"
        self.assertTrue(C.is_windows_device_key(key))
        self.assertEqual(C.metric_def("wd:" + key)["label"],
                         "Avg(AppGUsage3D(0) [GPU1]) [%]")

    def test_dynamic_platform_restriction(self):
        self.assertTrue(C.supports_platform("wd:gpu_temp_avg_0", "Windows"))
        self.assertFalse(C.supports_platform("wd:gpu_temp_avg_0", "Android"))
        self.assertIsNone(C.canonical_column_id("wd:gpu_temp_avg_0", "Android"))
        self.assertEqual(C.canonical_column_id("wd:gpu_temp_avg_0", "Windows"),
                         "wd:gpu_temp_avg_0")
        # 非法键不进目录
        self.assertFalse(C.is_windows_device_key("gpu_temp_avg"))
        self.assertFalse(C.is_windows_device_key("working_set_avg"))
        self.assertIsNone(C.metric_def("wd:working_set_avg"))

    def test_android_catalog_has_no_windows_groups(self):
        rep = FakeReport("Android", all_stats={"fps_avg": 30.0, "cpu_avg": 20.0})
        cat = C.build_catalog([rep], "Android")
        names = [g["name"] for g in cat["groups"]]
        self.assertNotIn("Disk", names)
        self.assertNotIn("Render", names)
        self.assertNotIn("IO", names)
        self.assertNotIn("Process", names)
        ids = _ids(cat)
        self.assertIn("mem_avg", ids)
        self.assertIn("pw_power", ids)
        self.assertNotIn("win_ws_avg", ids)

    # ---------------------------------------------------------- 老模板迁移
    def test_legacy_windows_memory_columns_migrate(self):
        self.assertEqual(C.canonical_column_id("mem_avg", "Windows"), "win_ws_avg")
        self.assertEqual(C.canonical_column_id("mem_peak", "Windows"), "win_ws_peak")
        self.assertEqual(C.canonical_column_id("virt_avg", "Windows"), "win_vb_avg")
        self.assertEqual(C.canonical_column_id("avail_max", "Windows"), "win_avail_peak")
        self.assertEqual(C.canonical_column_id("d:mem_use_avg", "Windows"), "win_ws_avg")
        # 移动端不受影响
        self.assertEqual(C.canonical_column_id("mem_avg", "Android"), "mem_avg")

    def test_legacy_d_windows_key_migrates_to_wd(self):
        self.assertEqual(C.canonical_column_id("d:gpu_temp_avg_0", "Windows"),
                         "wd:gpu_temp_avg_0")

    def test_template_for_windows_prunes_mobile_rules(self):
        tpl = {"columns": ["fps_avg", "mem_avg", "pw_power", "t_gpu"],
               "rules": [{"metric": "mem_avg", "op": "lt", "value": 4000, "scope": "all"},
                         {"metric": "pw_power", "op": "lt", "value": 5000, "scope": "all"}]}
        out = C.template_for_platform(tpl, "Windows")
        self.assertIn("win_ws_avg", out["columns"])
        self.assertNotIn("pw_power", out["columns"])
        self.assertNotIn("t_gpu", out["columns"])
        self.assertEqual([r["metric"] for r in out["rules"]], ["win_ws_avg"])

    def test_default_columns_windows(self):
        cols = C.default_columns_for("Windows")
        self.assertIn("win_ws_avg", cols)
        self.assertIn("win_ws_peak", cols)
        self.assertIn("cpu_total", cols)
        self.assertNotIn("mem_avg", cols)
        self.assertNotIn("info:connection", cols)


if __name__ == "__main__":
    unittest.main()
