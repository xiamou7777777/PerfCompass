# -*- coding: utf-8 -*-
"""把 build_table 的结果写成 xlsx。

【为什么不在导出时重新算一遍】
    表格数据、判定、样式全部来自 core/table.py 的 build_table()，
    网页预览和 Excel 导出用的是同一份结果——这样「网页上看到的」和「导出的」
    永远不会出现两套口径。本文件只负责把 cells 里的 v/t/s 画到 Excel 单元格上。

【工作表】
    性能数据   主表：3 行表头（标题 / 分组 / 指标）+ 数据行
    阈值规则   本次用到的规则明细，别人拿到表能看懂为什么标红
    档位       档位与设备对应关系（有配置时才生成）

【样式映射】
    网页的样式结构 {bold, color, fill} 直接映射到 openpyxl 的 Font/PatternFill。
"""
from __future__ import annotations

import datetime as _dt
import io
from functools import lru_cache
from typing import Any, Dict, List, Optional

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.properties import PageSetupProperties

from . import catalog as C
from .rules import STYLE_PRESETS, describe, resolve_style, scope_text
from .table import output_view

FONT = "Microsoft YaHei"
THIN = Side(style="thin", color="D9D9D9")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
GROUP_COLORS = {
    "基础信息": "44546A", "FPS": "2F5597", "CPU": "548235", "Memory": "BF8F00",
    "Memory Detail": "A6812B", "GPU": "7030A0", "GPU Counter": "5B2C83",
    "Network": "2E75B6", "Power": "C55A11", "Temperature": "C00000",
    "Render": "0F766E", "IO": "0E7490", "Process": "4D7C0F", "Disk": "9D174D",
    "PlayStation": "003791", "Xbox": "107C10", "Custom Data": "0D9488",
    "Traffic": "0891B2", "GPU Group": "8B5CF6",
    "Other": "7F7F7F", "其他指标": "7F7F7F", "判定": "262626",
}
STYLE_NAMES = {
    "none": "不标记", "red_bold": "加粗红字", "red": "红字", "red_fill": "浅红底",
    "red_solid": "红底白字", "orange_bold": "加粗橙字", "yellow_fill": "浅黄底",
    "green_bold": "加粗绿字", "green": "绿字", "green_fill": "浅绿底", "bold": "加粗",
}


@lru_cache(maxsize=256)
def _font(bold: bool = False, color: str = "000000", underline=None):
    return Font(name=FONT, size=10, bold=bold, color=color, underline=underline)


@lru_cache(maxsize=256)
def _fill(color: str):
    return PatternFill("solid", fgColor=color)


ALIGN_LEFT = Alignment(horizontal="left", vertical="center")
ALIGN_CENTER = Alignment(horizontal="center", vertical="center")
ALIGN_HEADER = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _hdr(cell, color: str) -> None:
    cell.font = _font(True, "FFFFFF")
    cell.fill = _fill(color)
    cell.alignment = ALIGN_HEADER
    cell.border = BORDER


def _apply(cell, style: Optional[Dict[str, Any]]) -> None:
    style = style or {}
    cell.font = _font(bool(style.get("bold")), (style.get("color") or "#000000").lstrip("#"))
    if style.get("fill"):
        cell.fill = _fill(style["fill"].lstrip("#"))


def _apply_cell_style(cell, cs: Optional[Dict[str, Any]]) -> None:
    """叠加单元格级样式，不覆盖原有阈值样式里未指定的属性。"""
    if not cs:
        return
    f = cell.font
    size = cs.get("size") or f.size or 10
    color = (cs.get("color") or "").lstrip("#") or None
    cell.font = Font(
        name=f.name or FONT, size=size,
        bold=bool(cs.get("bold")) or bool(f.bold),
        italic=bool(cs.get("italic")) or bool(f.italic),
        color=color or (f.color.rgb if f.color and f.color.rgb else "000000"),
        underline=f.underline,
    )
    fill = (cs.get("fill") or "").lstrip("#")
    if fill:
        cell.fill = PatternFill("solid", fgColor=fill)


def _number_format(fmt: Optional[Any]) -> str:
    if fmt is None:
        return "General"
    if isinstance(fmt, str):
        return fmt
    return "0" if fmt <= 0 else "0." + "0" * fmt


def _align(kind: str, wrap: bool = False):
    horizontal = "left" if kind in ("info", "fails") else "center"
    return Alignment(horizontal=horizontal, vertical="center", wrap_text=wrap)


def style_text(style: Any, default_name: str = "") -> str:
    if style in (None, "", "default"):
        return "默认(%s)" % default_name if default_name else "默认"
    if isinstance(style, str):
        return STYLE_NAMES.get(style, style)
    st = resolve_style(style)
    parts = []
    if st.get("bold"):
        parts.append("加粗")
    if st.get("color"):
        parts.append("字色" + st["color"])
    if st.get("fill"):
        parts.append("底色" + st["fill"])
    return "自定义(" + "、".join(parts) + ")" if parts else "不标记"


def write_data_sheet(ws, table: Dict[str, Any], title: str,
                     template: Optional[Dict[str, Any]] = None) -> None:
    """画主表。

    行布局：
        第 1 行  标题 + 汇总信息（多少行、合格/不合格数、导出时间）
        第 2 行  分组表头（基础信息 / FPS / CPU …，按分组合并单元格并配色）
        第 3 行  具体指标名
        第 4 行起 数据
    冻结第 3 行以上 + 第 1 列，这样横向滚到很右边时报告名还在。
    """
    if template and any(c["id"] in (template.get("hidden_columns") or []) for c in table["columns"]):
        table = output_view(table, template)
    cols = table["columns"]
    n = max(len(cols), 1)
    wrap = bool((template or {}).get("wrap_text"))
    row_height = (template or {}).get("row_height", "auto")
    if not isinstance(row_height, (int, float)):
        row_height = None
    ws.cell(row=1, column=1, value=title).font = Font(name=FONT, size=14, bold=True, color="1F3864")
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=n)
    ws.row_dimensions[1].height = 26
    s = table.get("summary") or {}
    ws.cell(row=2, column=1, value="共 %d 行 | 合格 %d | 不合格 %d | 未判定 %d | 导出时间 %s" % (
        s.get("rows", 0), s.get("pass", 0), s.get("fail", 0), s.get("unjudged", 0),
        _dt.datetime.now().strftime("%Y-%m-%d %H:%M"))).font = Font(name=FONT, size=9, color="595959")
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=n)

    g_row, h_row = 3, 4
    i = 0
    while i < len(cols):
        j = i
        while j + 1 < len(cols) and cols[j + 1]["group"] == cols[i]["group"]:
            j += 1
        color = GROUP_COLORS.get(cols[i]["group"], "7F7F7F")
        if j > i:
            ws.merge_cells(start_row=g_row, start_column=i + 1, end_row=g_row, end_column=j + 1)
        for k in range(i, j + 1):
            _hdr(ws.cell(row=g_row, column=k + 1), color)
        ws.cell(row=g_row, column=i + 1, value=cols[i]["group"])
        i = j + 1
    for ci, col in enumerate(cols, start=1):
        label = col["label"] + ("（整场）" if col.get("whole_only") else "")
        c = ws.cell(row=h_row, column=ci, value=label)
        _hdr(c, GROUP_COLORS.get(col["group"], "7F7F7F"))
    ws.row_dimensions[g_row].height = 18
    ws.row_dimensions[h_row].height = 42

    r = h_row + 1
    for row in table["rows"]:
        for ci, (col, cell) in enumerate(zip(cols, row["cells"]), start=1):
            v = cell.get("v")
            nf = cell.get("nf")
            # 数值列写「数字」而不是「文本」：这样在 Excel 里还能排序、做图、算平均；
            # 显示的小数位交给 number_format 控制（只影响显示，不丢精度）。
            if nf and isinstance(v, (int, float)) and not isinstance(v, bool):
                x = ws.cell(row=r, column=ci, value=v)
                x.number_format = _number_format(nf)
            elif col["kind"] == "metric" and isinstance(v, float):
                x = ws.cell(row=r, column=ci, value=round(v, max(col["fmt"] or 0, 0) + 2))
                x.number_format = _number_format(col["fmt"])
            elif col["id"] == "info:duration" and isinstance(v, float):
                x = ws.cell(row=r, column=ci, value=v)
                x.number_format = "0"
            else:
                x = ws.cell(row=r, column=ci, value=cell.get("t", ""))
            _apply(x, cell.get("s"))
            if cell.get("link"):
                # 报告名做成可点击的超链接：蓝色下划线，保留原有加粗等样式
                x.hyperlink = cell["link"]
                x.font = _font(x.font.bold, "0563C1", "single")
            _apply_cell_style(x, cell.get("cs"))
            x.border = BORDER
            align_kind = "fails" if col["id"] == "v:fails" else col["kind"]
            x.alignment = _align(align_kind, wrap)
        if row_height:
            ws.row_dimensions[r].height = row_height
        r += 1

    for ci, col in enumerate(cols, start=1):
        width = 14
        if col["id"] == "info:case_name":
            width = 32
        elif col["id"] in ("info:report_id", "v:fails"):
            width = 40
        elif col["id"] in ("info:test_time", "info:gpu_type"):
            width = 19
        elif col["kind"] == "metric":
            width = max(11, min(22, len(col["label"]) * 0.75))
        pixels = (template or {}).get("col_widths", {}).get(col["id"])
        if isinstance(pixels, (int, float)):
            width = max(8, min(92, (pixels - 5) / 7))
        ws.column_dimensions[get_column_letter(ci)].width = width
    # 用坐标字符串而不是 ws.cell；单列选区不能为了冻结创建一列空白数据。
    ws.freeze_panes = "%s%d" % ("B" if len(cols) > 1 else "A", h_row + 1)
    if table["rows"]:
        ws.auto_filter.ref = "A%d:%s%d" % (h_row, get_column_letter(n), r - 1)
    # 打印页面设置：方向 / 一页宽 / 重复表头 / 页边距 / 页脚页码。
    # 这些设置同时在网页打印和快照中生效，保证「所见即所得」。
    pc = (template or {}).get("print") or {}
    landscape = pc.get("orientation") != "portrait"
    ws.page_setup.orientation = "landscape" if landscape else "portrait"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    fit = pc.get("fit_width") is not False
    ws.page_setup.fitToWidth = 1 if fit else 0
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=fit)
    if pc.get("repeat_header") is not False:
        ws.print_title_rows = "%d:%d" % (g_row, h_row)
    narrow = pc.get("margin") == "narrow"
    ws.page_margins.left = 0.25 if narrow else 0.45
    ws.page_margins.right = 0.25 if narrow else 0.45
    ws.page_margins.top = 0.35 if narrow else 0.55
    ws.page_margins.bottom = 0.35 if narrow else 0.55
    if pc.get("footer") is not False:
        ws.oddFooter.center.text = "第 &P 页 / 共 &N 页"
        ws.oddFooter.center.size = 8
    if table["rows"]:
        ws.print_area = "A1:%s%d" % (get_column_letter(n), r - 1)


def write_rules_sheet(ws, template: Dict[str, Any]) -> None:
    styles = template.get("styles") or {}
    fail_d = style_text(styles.get("fail", "red_bold"))
    pass_d = style_text(styles.get("pass", "none"))
    headers = ["指标", "范围", "条件", "超阈值样式", "达标样式", "启用"]
    for ci, h in enumerate(headers, start=1):
        _hdr(ws.cell(row=1, column=ci, value=h), "44546A")
    r = 2
    for rule in template.get("rules") or []:
        m = C.metric_def(rule.get("metric", ""))
        vals = [m["label"] if m else rule.get("metric"), scope_text(rule.get("scope", "all")),
                describe(rule), style_text(rule.get("fail_style"), fail_d),
                style_text(rule.get("pass_style"), pass_d),
                "否" if rule.get("enabled") is False else "是"]
        for ci, v in enumerate(vals, start=1):
            c = ws.cell(row=r, column=ci, value=v)
            c.font = Font(name=FONT, size=10)
            c.border = BORDER
        r += 1
    r += 1
    ws.cell(row=r, column=1, value="默认超阈值样式").font = Font(name=FONT, size=10, bold=True)
    ws.cell(row=r, column=2, value=fail_d).font = Font(name=FONT, size=10)
    ws.cell(row=r + 1, column=1, value="默认达标样式").font = Font(name=FONT, size=10, bold=True)
    ws.cell(row=r + 1, column=2, value=pass_d).font = Font(name=FONT, size=10)
    ws.cell(row=r + 2, column=1, value="优先级").font = Font(name=FONT, size=10, bold=True)
    ws.cell(row=r + 2, column=2, value="档位 > 平台 > 全部；同一层级多条规则需同时满足").font = Font(name=FONT, size=10)
    for ci, w in enumerate([34, 16, 18, 22, 22, 8], start=1):
        ws.column_dimensions[get_column_letter(ci)].width = w
    ws.freeze_panes = "A2"


def write_tiers_sheet(ws, template: Dict[str, Any], aliases: Dict[str, str]) -> None:
    for ci, h in enumerate(["档位", "设备型号", "设备别名"], start=1):
        _hdr(ws.cell(row=1, column=ci, value=h), "44546A")
    r = 2
    for t in template.get("tiers") or []:
        devs = t.get("devices") or [""]
        for d in devs:
            for ci, v in enumerate([t.get("name", ""), d, aliases.get(d, "")], start=1):
                c = ws.cell(row=r, column=ci, value=v)
                c.font = Font(name=FONT, size=10)
                c.border = BORDER
            r += 1
    for ci, w in enumerate([12, 24, 24], start=1):
        ws.column_dimensions[get_column_letter(ci)].width = w


def write_compare_sheet(ws, compare: List[Dict[str, Any]], baseline_name: str) -> None:
    """「基线对比」工作表：每行是「某报告某场景某指标」相对基线的差值与变化率。"""
    ws.cell(row=1, column=1, value="基线：%s" % baseline_name).font = Font(name=FONT, size=11, bold=True, color="1F3864")
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=8)
    # 保留前六列的布局，末尾补可读名称和精确行标识，避免同名场景/账号混淆。
    headers = ["报告 · 场景", "指标", "基线值", "当前值", "差值", "变化率", "使用的基线", "基线行标识"]
    for ci, h in enumerate(headers, start=1):
        _hdr(ws.cell(row=2, column=ci, value=h), "44546A")
    r = 3
    for item in compare:
        vals = [item["row"], item["metric"], item["base"], item["cur"], item["diff"],
                (item["pct"] / 100.0) if item["pct"] is not None else None,
                item.get("baseline_label") or baseline_name, item.get("baseline_key")]
        for ci, v in enumerate(vals, start=1):
            c = ws.cell(row=r, column=ci, value=v)
            c.font = Font(name=FONT, size=10)
            c.border = BORDER
            if ci == 6:
                c.number_format = "0.0%"     # 变化率按百分比显示
            elif 3 <= ci <= 5:
                c.number_format = "0.00"
            if ci == 6 and item.get("better"):
                # 变好/变差用底色区分，和网页一致
                c.font = Font(name=FONT, size=10,
                              color="006100" if item["better"] == "better" else "9C0006")
                c.fill = PatternFill("solid", fgColor="C6EFCE" if item["better"] == "better" else "FFC7CE")
        r += 1
    for ci, w in enumerate([40, 30, 12, 12, 12, 12, 44, 42], start=1):
        ws.column_dimensions[get_column_letter(ci)].width = w
    ws.freeze_panes = "A3"


def neutralize_formulas(wb) -> None:
    """本工具不生成公式。所有以 '=' 起始的外部文本必须按文字存储。"""
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if cell.data_type == "f":
                    cell.data_type = "s"


def export_xlsx(table: Dict[str, Any], template: Dict[str, Any],
                aliases: Optional[Dict[str, str]] = None, title: str = "PerfDog 性能数据",
                compare: Optional[List[Dict[str, Any]]] = None,
                baseline_name: str = "", *, include_auxiliary: bool = True) -> bytes:
    """主表与判定保持一致；附加页开关只控制规则/档位说明，不改变已有数据。"""
    wb = Workbook()
    ws = wb.active
    assert ws is not None  # 新建工作簿一定包含首张工作表。
    ws.title = "性能数据"
    write_data_sheet(ws, table, title, template)
    if compare:
        write_compare_sheet(wb.create_sheet("基线对比"), compare, baseline_name)
    if include_auxiliary and template.get("rules"):
        write_rules_sheet(wb.create_sheet("阈值规则"), template)
    if include_auxiliary and template.get("tiers"):
        write_tiers_sheet(wb.create_sheet("档位"), template, aliases or {})
    buf = io.BytesIO()
    neutralize_formulas(wb)
    wb.save(buf)
    return buf.getvalue()
