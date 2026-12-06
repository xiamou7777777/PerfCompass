# -*- coding: utf-8 -*-
"""三列固定语义：设备型号=报告原值，设备=可读名，设备序列号=独立参数。"""
import copy
import io
import unittest

from openpyxl import load_workbook
from core import catalog as C
from core.device_names import friendly_model
from core.excel import export_xlsx
from core.fetch import ReportData, gpu_display_text
from core.parse import parse_metadata
from core.snapshot import render_html
from core.storage import sanitize_template
from core.table import build_table, output_view

META = """## metadata
  case_name: 骑马跑图-iqoo neo6
  device: V2196A
  platform: Android
  device_id: 10AC610NUJ00108
  device_details:
    Device Name: V2196A
    Device Type: V2196A
    SerialNum: 10AC610NUJ00108
    OS: 15

metrics_available: fps,power_watt
"""
COLUMNS = ["info:device_model", "info:device", "info:serial"]


def make_report():
    rep = ReportData("r1")
    rep.meta = parse_metadata(META)
    rep.platform = "Android"
    return rep


def make_table(rep, columns=None, aliases=None, template=None):
    tpl = template or {"platform": rep.platform, "columns": columns or COLUMNS,
                       "rules": [], "tiers": []}
    sel = [{"report_id": rep.report_id, "all": True, "labels": []}]
    return build_table([rep], sel, tpl, aliases or {})


class DeviceFieldsTest(unittest.TestCase):
    def test_parse_device_details(self):
        meta = parse_metadata(META)
        self.assertEqual(meta["device_id"], "10AC610NUJ00108")
        self.assertEqual(meta["device_details"]["SerialNum"], "10AC610NUJ00108")
        self.assertEqual(meta["device_details"]["Device Name"], "V2196A")

    def test_serial_falls_back_to_details(self):
        rep = make_report()
        del rep.meta["device_id"]
        self.assertEqual(rep.serial, "10AC610NUJ00108")
        self.assertEqual(make_table(rep, ["info:serial"])["rows"][0]["cells"][0]["t"],
                         "10AC610NUJ00108")

    def test_missing_serial_does_not_remove_model_or_name(self):
        rep = make_report()
        rep.meta = {"device": "V2196A", "platform": "Android"}
        self.assertEqual([c["t"] for c in make_table(rep)["rows"][0]["cells"]],
                         ["V2196A", "iQOO Neo6", "—"])

    def test_known_model_mapping(self):
        self.assertEqual(friendly_model("V2196A"), "iQOO Neo6")
        self.assertEqual(friendly_model("V2183A"), "vivo X80")
        self.assertEqual(friendly_model("2509FPN0BC"), "Xiaomi 17 Pro Max")
        self.assertEqual(friendly_model("UNKNOWN-1"), "UNKNOWN-1")

    def test_three_columns_match_report_and_have_distinct_labels(self):
        tbl = make_table(make_report())
        self.assertEqual([(c["id"], c["label"]) for c in tbl["columns"]],
                         [("info:device_model", "设备型号"), ("info:device", "设备"),
                          ("info:serial", "设备序列号")])
        self.assertEqual([c["t"] for c in tbl["rows"][0]["cells"]],
                         ["V2196A", "iQOO Neo6", "10AC610NUJ00108"])
        self.assertEqual(tbl["rows"][0]["device"], "iQOO Neo6")
        self.assertEqual(tbl["rows"][0]["device_model"], "V2196A")

    def test_alias_changes_name_only_never_model_or_serial(self):
        tbl = make_table(make_report(), aliases={"V2196A": "我的测试机"})
        self.assertEqual([c["t"] for c in tbl["rows"][0]["cells"]],
                         ["V2196A", "我的测试机", "10AC610NUJ00108"])

    def test_ios_keeps_report_model_not_product_type_or_udid(self):
        rep = ReportData("r-ios")
        rep.meta = {"device": "iPhone 17", "platform": "iOS",
                    "device_id": "00008150-00144D1C019B401C",
                    "device_details": {"Device Type": "iPhone 17", "Product Type": "iPhone18,3"}}
        rep.platform = "iOS"
        self.assertEqual([c["t"] for c in make_table(rep)["rows"][0]["cells"]],
                         ["iPhone 17", "iPhone 17", "00008150-00144D1C019B401C"])

    def test_unknown_model_never_guessed_from_report_name_or_serial(self):
        rep = make_report()
        rep.meta["device"] = "UNKNOWN-1"
        self.assertEqual([c["t"] for c in make_table(rep)["rows"][0]["cells"]],
                         ["UNKNOWN-1", "UNKNOWN-1", "10AC610NUJ00108"])

    def test_each_parameter_can_be_selected_independently(self):
        rep = make_report()
        for cid, value in zip(COLUMNS, ["V2196A", "iQOO Neo6", "10AC610NUJ00108"]):
            with self.subTest(cid=cid):
                tbl = make_table(rep, [cid])
                self.assertEqual([c["id"] for c in tbl["columns"]], [cid])
                self.assertEqual(tbl["rows"][0]["cells"][0]["t"], value)

    def test_default_model_and_name_but_serial_is_opt_in(self):
        self.assertIn("info:device_model", C.DEFAULT_COLUMNS)
        self.assertIn("info:device", C.DEFAULT_COLUMNS)
        self.assertNotIn("info:serial", C.DEFAULT_COLUMNS)
        for platform in ("Android", "iOS", "Windows"):
            cols = C.default_columns_for(platform)
            self.assertIn("info:device_model", cols)
            self.assertIn("info:device", cols)
            self.assertNotIn("info:serial", cols)

    def test_old_template_preserves_order_width_hidden_and_styles(self):
        tpl = {"platform": "Android", "columns": ["info:device", "fps_avg", "info:device_model"],
               "hidden_columns": ["info:device_model"], "col_widths": {"info:device": 200},
               "cell_styles": {"|r1|all|info:device": {"bold": True}}}
        before = copy.deepcopy(tpl)
        clean = sanitize_template(tpl, "Android")
        self.assertEqual(tpl, before)
        self.assertEqual(clean["columns"], before["columns"])
        self.assertEqual(clean["hidden_columns"], ["info:device_model"])
        self.assertEqual(clean["col_widths"]["info:device"], 200)
        tbl = make_table(make_report(), template=clean)
        self.assertEqual(tbl["rows"][0]["cells"][0]["t"], "iQOO Neo6")
        self.assertTrue(tbl["rows"][0]["cells"][0]["cs"]["bold"])

    def test_serial_survives_template_roundtrip_and_view_projection(self):
        tpl = sanitize_template({"platform": "Android", "columns": COLUMNS,
                                 "col_widths": {"info:serial": 180},
                                 "hidden_columns": ["info:device"]})
        self.assertEqual(tpl["columns"], COLUMNS)
        self.assertEqual(tpl["col_widths"]["info:serial"], 180)
        tbl = make_table(make_report(), template=tpl)
        projected = output_view(tbl, tpl)
        self.assertEqual([c["id"] for c in projected["columns"]],
                         ["info:device_model", "info:serial"])
        self.assertEqual([c["t"] for c in projected["rows"][0]["cells"]],
                         ["V2196A", "10AC610NUJ00108"])

    def test_excel_and_snapshot_share_three_field_semantics(self):
        rep = make_report()
        rep.meta["device_id"] = "00001234"
        tpl = {"platform": "Android", "columns": COLUMNS}
        tbl = make_table(rep, template=tpl)
        ws = load_workbook(io.BytesIO(export_xlsx(tbl, tpl)))["性能数据"]
        self.assertEqual([ws.cell(4, col).value for col in range(1, 4)],
                         ["设备型号", "设备", "设备序列号"])
        self.assertEqual([ws.cell(5, col).value for col in range(1, 4)],
                         ["V2196A", "iQOO Neo6", "00001234"])
        self.assertEqual(ws.cell(5, 3).data_type, "s")
        html = render_html(tbl, tpl, {"title": "三字段验收", "expires": 0})
        for value in ("设备型号", "设备序列号", "V2196A", "iQOO Neo6", "00001234"):
            self.assertIn(value, html)


WIN_META = """## metadata
  case_name: PC跑图
  device: Windows
  platform: Windows
  gpu: NVIDIA GeForce RTX 3060,NVIDIA GeForce RTX 3060
  cpu: 12th Gen Intel(R) Core(TM) i7-12700KF
  device_details:
    Device Name: ZYCX-0102000437
    GPU0 Type: NVIDIA GeForce RTX 3060
    GPU1 Type: NVIDIA GeForce RTX 3060

metrics_available: fps
"""


def make_windows_report():
    rep = ReportData("r-pc")
    rep.meta = parse_metadata(WIN_META)
    rep.platform = "Windows"
    return rep


class WindowsHardwareDisplayTest(unittest.TestCase):
    """PC 顶层 device 只是 "Windows" 占位，设备列要显示真实显卡/机器名/CPU。"""

    def test_gpu_display_text_merges_identical_cards(self):
        self.assertEqual(gpu_display_text([]), "")
        self.assertEqual(gpu_display_text(["RTX 3060"]), "RTX 3060")
        self.assertEqual(gpu_display_text(["RTX 3060", "RTX 3060"]), "RTX 3060 ×2")
        self.assertEqual(gpu_display_text(["RTX 3060", "RTX 4090"]), "RTX 3060 / RTX 4090")
        # 多卡两同一异：去重后按出现顺序连接，不重复罗列同型号
        self.assertEqual(gpu_display_text(["A", "A", "B"]), "A / B")

    def test_windows_hardware_collects_gpus_and_machine_name(self):
        gpus, name = make_windows_report().windows_hardware()
        self.assertEqual(gpus, ["NVIDIA GeForce RTX 3060", "NVIDIA GeForce RTX 3060"])
        self.assertEqual(name, "ZYCX-0102000437")

    def test_windows_hardware_falls_back_to_top_gpu(self):
        rep = make_windows_report()
        # 没有 GPUx Type 明细时退回顶层 gpu（逗号分隔），机器名仍取 Device Name
        rep.meta["device_details"] = {"Device Name": "PC-01"}
        gpus, name = rep.windows_hardware()
        self.assertEqual(gpus, ["NVIDIA GeForce RTX 3060", "NVIDIA GeForce RTX 3060"])
        self.assertEqual(name, "PC-01")

    def test_device_columns_show_real_hardware(self):
        rep = make_windows_report()
        tbl = make_table(rep, ["info:device_model", "info:device", "info:gpu_type", "info:soc"])
        self.assertEqual([c["t"] for c in tbl["rows"][0]["cells"]],
                         ["NVIDIA GeForce RTX 3060 ×2", "ZYCX-0102000437",
                          "NVIDIA GeForce RTX 3060 ×2",
                          "12th Gen Intel(R) Core(TM) i7-12700KF"])
        self.assertEqual(tbl["rows"][0]["device_model"], "NVIDIA GeForce RTX 3060 ×2")
        self.assertEqual(tbl["rows"][0]["device"], "ZYCX-0102000437")

    def test_alias_overrides_machine_name_not_gpu_model(self):
        rep = make_windows_report()
        tbl = make_table(rep, ["info:device_model", "info:device"],
                         aliases={"Windows": "我的PC"})
        self.assertEqual([c["t"] for c in tbl["rows"][0]["cells"]],
                         ["NVIDIA GeForce RTX 3060 ×2", "我的PC"])

    def test_summary_device_uses_machine_name(self):
        self.assertEqual(make_windows_report().summary()["device"], "ZYCX-0102000437")

    def test_windows_default_columns_include_soc(self):
        self.assertIn("info:soc", C.default_columns_for("Windows"))


if __name__ == "__main__":
    unittest.main()
