# -*- coding: utf-8 -*-
"""任务级批量导出：按任务/筛选条件一次拉取全部报告，生成多工作表 Excel。

【两种用法】
    · Web：「导出任务全部报告」按钮 → POST /api/task-export；
    · CLI：python perfdog_export.py --task 123 --filter "devices=xxx" --all-pages。

【工作簿结构】
    汇总          每个报告一行：设备/版本/场景数/合格/不合格
    性能数据      所有报告合并后的大表（和网页预览同一套 build_table）
    每个报告       单独一张表（报告数 ≤ 30 时；可在 CLI 用 --no-split 关闭）
    阈值规则/档位  模板里的规则与设备档位
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from . import storage
from .excel import (BORDER, FONT, GROUP_COLORS, _hdr, export_xlsx,
                    write_data_sheet, write_rules_sheet, write_tiers_sheet)
from .fetch import ReportData, make_client, check
from .table import build_table

CASE_FILTER_KEYS = ("case_name", "devices", "project_name", "app_versions", "version_codes",
                    "cpu_types", "gpu_types", "os_versions", "package_name", "case_type")


def list_cases(token: str, task_id: int = 0, platform: int = 0,
               filters: Optional[Dict[str, Any]] = None,
               all_pages: bool = True, max_cases: int = 300,
               use_local_config: bool = False) -> List[Dict[str, Any]]:
    """按 PerfDog 案例搜索条件拉取报告；all_pages=True 时翻页直到 count 用尽。"""
    filters = filters or {}
    client = make_client(token, use_local_config=use_local_config)
    out: List[Dict[str, Any]] = []
    page = 1
    try:
        while True:
            args: Dict[str, Any] = {"page_no": page, "page_size": 100}
            if task_id > 0:
                args["task_id"] = int(task_id)
            if platform > 0:
                args["platform"] = int(platform)
            for key in CASE_FILTER_KEYS:
                val = filters.get(key)
                if val not in (None, "", 0):
                    args[key] = val
            try:
                r = check(client.call("perfdog_search_cases", **args), "perfdog_search_cases")
            except Exception as exc:
                if "no case" in str(exc).lower():
                    break
                raise
            items = r.get("cases") or []
            for c in items:
                rid = c.get("report_id")
                if not rid:
                    continue
                out.append({
                    "report_id": str(rid),
                    "case_name": c.get("case_name") or "",
                    "device": c.get("device_model") or "",
                    "platform": c.get("platform"),
                    "app_version": c.get("app_version") or "",
                    "project": c.get("project_name") or "",
                    "report_time": c.get("report_time"),
                })
                if len(out) >= max_cases:
                    return out
            total = int(r.get("count") or 0)
            if not all_pages or not items or len(items) < 100 or (total and len(out) >= total):
                break
            page += 1
    finally:
        client.close()
    return out


def _sheet_title(base: str, used: set) -> str:
    """Excel 工作表名：≤31 字、不能含 []:*?/\\，重名自动加序号。"""
    name = "".join(ch for ch in str(base or "报告") if ch not in '[]:*?/\\')[:28] or "报告"
    n = name
    i = 2
    while n in used:
        suffix = "(%d)" % i
        n = name[:28 - len(suffix)] + suffix
        i += 1
    used.add(n)
    return n


def _summary_sheet(wb: Workbook, reports: List[ReportData], tables: Dict[str, Dict[str, Any]],
                   title: str) -> None:
    ws = wb.active
    assert ws is not None  # export_task_xlsx 的新建工作簿一定含有首张工作表。
    ws.title = "汇总"
    ws.cell(row=1, column=1, value=title).font = Font(name=FONT, size=14, bold=True, color="1F3864")
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=7)
    headers = ["报告", "设备", "平台", "版本", "场景数", "合格", "不合格"]
    for ci, h in enumerate(headers, start=1):
        _hdr(ws.cell(row=2, column=ci, value=h), "44546A")
    r = 3
    for rep in reports:
        tbl = tables.get(rep.report_id) or {}
        s = tbl.get("summary") or {}
        vals = [rep.meta.get("case_name") or rep.report_id, rep.device, rep.platform,
                rep.meta.get("app_version") or "", len(rep.labels),
                s.get("pass", 0), s.get("fail", 0)]
        for ci, v in enumerate(vals, start=1):
            c = ws.cell(row=r, column=ci, value=v)
            c.font = Font(name=FONT, size=10)
            c.border = BORDER
        r += 1
    for ci, w in enumerate([38, 22, 12, 14, 10, 10, 10], start=1):
        ws.column_dimensions[get_column_letter(ci)].width = w
    ws.freeze_panes = "A3"
    if r > 3:
        ws.auto_filter.ref = "A2:G%d" % (r - 1)


def export_task_xlsx(reports: List[ReportData], selections: List[Dict[str, Any]],
                     template: Dict[str, Any], aliases: Optional[Dict[str, str]] = None,
                     connections: Optional[Dict[str, str]] = None,
                     title: str = "PerfDog 任务批量导出", split: bool = True, *,
                     failures: Optional[List[Dict[str, str]]] = None) -> bytes:
    """生成多工作表工作簿。reports 与 selections 一一对应（同一报告的所有 Label）。"""
    aliases = aliases or {}
    connections = connections or {}
    tables = {r.report_id: build_table([r], [s], template, aliases, connections)
              for r, s in zip(reports, selections)}
    combined = build_table(reports, selections, template, aliases, connections)
    wb = Workbook()
    _summary_sheet(wb, reports, tables, title)
    if failures:
        # 只有明确接受部分结果才会到达这里；让转发出去的文件也能独立说明缺了什么。
        missing = wb.create_sheet("缺失清单")
        missing.append(["请求报告数", "成功报告数", "缺失报告数"])
        missing.append([len(reports) + len(failures), len(reports), len(failures)])
        missing.append([])
        missing.append(["报告 ID", "来源账号", "未导出原因"])
        for failure in failures:
            missing.append([failure["report_id"], failure.get("account_alias") or failure.get("account_id") or "当前账号",
                            failure["reason"]])
        for header in (*missing[1], *missing[4]):
            _hdr(header, "44546A")
        for ci, width in enumerate((40, 22, 66), 1):
            missing.column_dimensions[get_column_letter(ci)].width = width
        missing.freeze_panes = "A5"
        missing.auto_filter.ref = "A4:C%d" % missing.max_row
    ws = wb.create_sheet("性能数据")
    write_data_sheet(ws, combined, title, template)
    used = set(wb.sheetnames)
    # 单报告表最多 30 张，避免一个任务几百份报告把 Excel 撑爆
    if split and 1 < len(reports) <= 30:
        for rep in reports:
            tbl = tables.get(rep.report_id)
            if not tbl or not tbl.get("rows"):
                continue
            sheet = wb.create_sheet(_sheet_title(rep.meta.get("case_name") or rep.device, used))
            write_data_sheet(sheet, tbl, "%s · %s" % (title, rep.meta.get("case_name") or rep.report_id), template)
    if template.get("rules"):
        write_rules_sheet(wb.create_sheet("阈值规则"), template)
    if template.get("tiers"):
        write_tiers_sheet(wb.create_sheet("档位"), template, aliases)
    import io
    buf = io.BytesIO()
    from .excel import neutralize_formulas
    neutralize_formulas(wb)
    wb.save(buf)
    return buf.getvalue()


def selections_for(reports: Iterable[ReportData], whole: bool = False,
                   whole_only: bool = False) -> List[Dict[str, Any]]:
    out = []
    for r in reports:
        labels = [] if whole_only else [lab["id"] for lab in r.labels]
        out.append({"report_id": r.report_id, "labels": labels,
                    "all": whole or whole_only or not r.labels})
    return out
