# -*- coding: utf-8 -*-
"""把「报告 + 选中的 label + 模板」组装成表格（Web 预览与 Excel 共用）。"""
from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional

from . import catalog as C
from .device_names import friendly_model
from .fetch import ReportData, fmt_ts, gpu_display_text
from .parse import to_number
from .rules import Evaluator, describe, tier_of

ALL_LABEL = "all"


def row_key(rep: ReportData, label_id: Any) -> str:
    """单元格样式的行标识：账号 + 报告 + Label。

    不能用行下标：排序、筛选、分页、隐藏列都会变；也不能只用 report_id：
    多账号时同一个报告 id 可能来自不同账号。
    """
    return "%s|%s|%s" % (getattr(rep, "account_id", "") or "", rep.report_id, label_id)


def fmt_value(v: Any, decimals: int, thousands: bool = False,
              percent: bool = False) -> str:
    """显示值。保留原值 v 不变，只决定网页/复制时看到的文本。

    percent 只在指标本身以 % 为单位时使用：数值不乘 100，只补一个百分号。
    """
    if v is None:
        return ""
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, (int, float)):
        d = max(0, min(6, int(decimals or 0)))
        spec = ("," if thousands else "") + "." + str(d) + "f"
        text = format(v, spec)
        return text + ("%" if percent else "")
    return str(v)


def number_format_code(decimals: int, thousands: bool = False,
                       percent: bool = False) -> str:
    """Excel/mso-number-format 代码；百分号是字面量，不做 ×100。"""
    d = max(0, min(6, int(decimals or 0)))
    base = ("#,##0" if thousands else "0") + (("." + "0" * d) if d else "")
    return base + ('"%"' if percent else "")


def connection_mode(rep: ReportData, connections: Optional[Dict[str, str]] = None):
    """返回 (模式, 是否推断)。

    人工标记优先。没有人工标记时，临时用「有 Battery 功耗指标（功率/电流/电压）
    =无线，没有=有线」推断（有线充电时采不到功耗；电池温度/电量不算依据），
    并由界面标「（推断）」；PerfDog 没有可靠连接字段，这个推断不是权威值，
    非移动端不推断。
    """
    manual = str((connections or {}).get(rep.report_id) or "")
    if manual in ("wired", "wireless"):
        return manual, False
    auto = rep.detected_connection()
    if auto in ("wired", "wireless"):
        return auto, True
    return "", False


def column_defs(columns: List[str]) -> List[Dict[str, Any]]:
    out = []
    for cid in columns:
        if cid in C.INFO:
            d = C.INFO[cid]
            out.append({"id": cid, "label": d["label"], "group": "基础信息", "kind": "info",
                        "fmt": d.get("fmt"), "unit": ""})
        elif cid in C.VERDICT:
            d = C.VERDICT[cid]
            out.append({"id": cid, "label": d["label"], "group": "判定", "kind": "verdict",
                        "fmt": None, "unit": ""})
        else:
            m = C.metric_def(cid)
            if not m:
                continue
            unit = str(m.get("unit") or "")
            if not unit and "[%]" in str(m.get("label") or ""):
                unit = "%"
            out.append({"id": cid, "label": m["label"], "group": C.group_of(cid), "kind": "metric",
                        "fmt": m.get("fmt", 2), "unit": unit})
    return out


def _info_value(cid: str, rep: ReportData, lab: Optional[Dict[str, Any]], device_label: str,
                tier: str, connections: Optional[Dict[str, str]] = None, mode_info=None):
    m = rep.meta
    if cid == "info:case_name":
        return m.get("case_name", "")
    if cid == "info:label":
        return lab["name"] if lab else "整场(All)"
    if cid == "info:label_range":
        if lab:
            return "%s-%s" % (fmt_value(lab.get("start"), 0), fmt_value(lab.get("end"), 0))
        return "0-%s" % fmt_value(to_number(m.get("duration_sec")), 0)
    if cid == "info:device_model":
        # 移动端保留原始型号；PC 顶层 device 只是 "Windows" 占位，
        # 改用真实显卡型号（如 NVIDIA GeForce RTX 3060 ×2），多卡不漏。
        if rep.platform == "Windows":
            gpus, name = rep.windows_hardware()
            return gpu_display_text(gpus) or name or rep.device or "—"
        return rep.device or "—"
    if cid == "info:device":
        # 可读设备名称：用户别名优先，其次已确认的型号映射，未知型号保留原值。
        if rep.platform == "Windows" and device_label in ("", "Windows", rep.platform):
            # PC 没有别名/映射时显示机器名（Device Name，如 ZYCX-0102000437）
            _gpus, name = rep.windows_hardware()
            return name or device_label or "—"
        return device_label or "—"
    if cid == "info:serial":
        # 序列号是独立可选参数，不能替换设备名称或原始型号。
        return rep.serial or "—"
    if cid == "info:platform":
        return rep.platform
    if cid == "info:account":
        # 单账号时为空；多账号请求由 ReportStore.require_many 写入。
        return rep.account_alias or rep.account_id or ""
    if cid == "info:connection":
        mode, auto = mode_info if mode_info is not None else connection_mode(rep, connections)
        text = {"wired": "有线", "wireless": "无线"}.get(mode, "未标注")
        if auto and mode:
            text += "（推断）"
        return text
    if cid == "info:tier":
        return tier
    if cid == "info:os":
        return m.get("os_version", "")
    if cid == "info:soc":
        return m.get("cpu", "")
    if cid == "info:gpu_type":
        if rep.platform == "Windows":
            gpus, _name = rep.windows_hardware()
            return gpu_display_text(gpus) or m.get("gpu", "")
        return m.get("gpu", "")
    if cid == "info:app":
        return m.get("app_name", "")
    if cid == "info:app_version":
        return m.get("app_version", "")
    if cid == "info:version_code":
        return m.get("app_sub_version", "")
    if cid == "info:duration":
        if lab and lab.get("duration") is not None:
            return lab["duration"]
        return to_number(m.get("duration_sec"))
    if cid == "info:test_time":
        return fmt_ts(m.get("test_start_time"))
    if cid == "info:creator":
        return m.get("creator", "")
    if cid == "info:report_id":
        return rep.report_id
    return ""


def build_table(reports: List[ReportData], selection: List[Dict[str, Any]],
                template: Dict[str, Any], aliases: Optional[Dict[str, str]] = None,
                connections: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """组装最终表格。

    【行】每条 selection 里的每个被勾选的 Label 是一行；勾了「整场(All)」再多一行整场汇总。
         （页面默认就是「每个 Label 一行」，所以同一报告可能出现多行。）

    【列】由模板的 columns 决定，来自 core/catalog.py 的指标定义。

    【单元格结构】{"v": 原始值, "t": 显示文本, "s": 样式, "r": 判定}
        v 保留原始数字，Excel 导出时写数字而不是字符串（还能继续参与计算/排序）
        t 是已格式化的文本，网页直接显示、复制时用
        s 只有命中规则才会有，形如 {"bold":true,"color":"#C00000","fill":"#FFC7CE"}
        r 是 pass/fail，前端据此做「只看不合格」之类的过滤

    返回 {"columns": [...], "rows": [...], "summary": {...}}。
    """
    aliases = aliases or {}
    connections = connections or {}
    columns = template.get("columns") or C.DEFAULT_COLUMNS
    cols = column_defs(columns)
    formats = template.get("formats") or {}
    cell_style_values = template.get("cell_styles")
    raw_cell_styles = cell_style_values if isinstance(cell_style_values, dict) else {}
    # 只对目录里真有的数字指标生效；颜色/链接仍独立，不影响原始 v。
    def _fmt_for(cid: str):
        fm = formats.get(cid)
        return fm if isinstance(fm, dict) else None

    def _display(v: Any, col: Dict[str, Any], fm: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        dec = fm.get("decimals") if fm else None
        if dec is None:
            dec = col.get("fmt")
        if dec is None:
            dec = 2
        thousands = bool(fm.get("thousands")) if fm else False
        percent = bool(fm.get("percent")) if fm else False
        out = {"t": fmt_value(v, dec, thousands, percent)}
        if fm and (fm.get("decimals") is not None or thousands or percent):
            out["nf"] = number_format_code(dec, thousands, percent)
        return out
    # 动态指标里有一部分只有整场统计（多场景报告的线程 CPU / 能耗等）：
    # 在列上打标记，网页和 Excel 表头都加「整场」，避免用户以为按场景的行是坏了。
    label_keys: set = set()
    for _rep in reports:
        for _lab in _rep.labels:
            label_keys.update(_lab["stats"].keys())
    for col in cols:
        if not str(col["id"]).startswith(C.DYNAMIC_PREFIX):
            continue
        _m = C.metric_def(col["id"])
        _src = (_m or {}).get("src")
        if isinstance(_src, str) and _src not in label_keys:
            col["whole_only"] = True
    tiers = template.get("tiers") or []
    ev = Evaluator(template.get("rules") or [], template.get("styles") or {})
    by_id = {r.report_id: r for r in reports}
    by_account = {(r.report_id, r.account_id): r for r in reports if getattr(r, "account_id", "")}
    metric_defs = {c["id"]: C.metric_def(c["id"]) for c in cols if c["kind"] == "metric"}
    shown = {c["id"] for c in cols}
    hidden_rules = [(mid, C.metric_def(mid)) for mid in ev.by_metric if mid not in shown]

    rows: List[Dict[str, Any]] = []
    n_pass = n_fail = 0
    for sel in selection:
        # 单账号旧调用不带账号标识；多账号传了明确归属时不能回落到同 ID 的其他报告。
        rid, aid = str(sel.get("report_id") or ""), str(sel.get("account_id") or "")
        rep = by_account.get((rid, aid)) if aid else by_id.get(rid)
        if not rep:
            continue

        # 先决定这一份报告要出哪几行
        wanted = sel.get("labels")
        wanted_set = {str(x) for x in wanted} if wanted is not None else None
        targets: List[Optional[Dict[str, Any]]] = []
        if sel.get("all") or (not rep.labels and rep.all_stats):
            targets.append(None)                     # None 代表整场(All)
        for lab in rep.labels:
            # 前端/存储层的 label id 可能被规范成字符串，这里统一按字符串比较，
            # 否则「勾选具体 Label」会一行都选不中（只剩整场 All）。
            if wanted_set is None or str(lab["id"]) in wanted_set:
                targets.append(lab)

        # 只给「设备」名称应用别名/已确认映射；「设备型号」保留原始代码，
        # 序列号另由 info:serial 显示。档位匹配仍使用原始型号，不受显示名影响。
        device_label = aliases.get(rep.device) or friendly_model(rep.device)
        tier = tier_of(rep.device, tiers)
        # PC 行摘要的设备名/型号同样用真实硬件，保持与单元格一致
        if rep.platform == "Windows":
            _wg, _wn = rep.windows_hardware()
            row_device_model = gpu_display_text(_wg) or _wn or rep.device
            row_device = _wn if device_label in ("", "Windows", rep.platform) else device_label
            row_device = row_device or device_label
        else:
            row_device_model, row_device = rep.device, device_label
        mode_info = connection_mode(rep, connections) if "info:connection" in shown else ("", False)

        for lab in targets:
            stats = lab["stats"] if lab else rep.all_stats
            cells: List[Dict[str, Any]] = []
            fails: List[str] = []        # 收集本行所有超标项，用于「超标项」列
            any_pass = False             # 有任一指标达标 → 整行算合格（没有超标项时）
            metric_cells: Dict[int, Dict[str, Any]] = {}

            for i, col in enumerate(cols):
                if col["kind"] == "info":
                    v = _info_value(col["id"], rep, lab, device_label, tier, connections, mode_info)
                    entry = {"v": v, "t": fmt_value(v, col["fmt"] if col["fmt"] is not None else 2)
                             if isinstance(v, float) else str(v if v is not None else "")}
                    if col["id"] == "info:connection":
                        mode, auto = mode_info
                        if mode in ("wired", "wireless"):
                            entry["icon"] = mode
                            if auto:
                                entry["auto"] = True
                    if col["id"] == "info:case_name":
                        # 网页把报告名渲染成链接；Excel 也写 hyperlink，点一下回 PerfDog 原报告
                        entry["link"] = "https://perfdog.qq.com/case_detail/%s" % rep.report_id
                    cells.append(entry)
                elif col["kind"] == "metric":
                    mdef = metric_defs[col["id"]]
                    v = C.metric_value(mdef, stats, rep.platform) if mdef else None
                    fm = _fmt_for(col["id"])
                    shown_fmt = _display(v, col, fm)
                    verdict, style, failed = ev.evaluate(col["id"], v, rep.platform, tier)
                    if verdict == "fail":
                        # 形如：Avg(FPS)=39.89（要求档位:高 ≥ 40）
                        fails.append("%s=%s（要求%s）" % (col["label"], shown_fmt["t"],
                                                    "；".join(describe(r) for r in failed)))
                    elif verdict == "pass":
                        any_pass = True
                    cell = {"v": v, "t": shown_fmt["t"]}
                    if shown_fmt.get("nf"):
                        cell["nf"] = shown_fmt["nf"]
                    if style:
                        cell["s"] = style
                    if verdict:
                        cell["r"] = verdict
                    cells.append(cell)
                    metric_cells[i] = cell
                else:
                    # 判定列先占位，算完整行判定再回填
                    cells.append({"v": None, "t": ""})

            # 判定列：也统计未被勾选显示、但设置了规则的指标
            for mid, mdef in hidden_rules:
                if not mdef:
                    continue
                v = C.metric_value(mdef, stats, rep.platform)
                verdict, _style, failed = ev.evaluate(mid, v, rep.platform, tier)
                if verdict == "fail":
                    fails.append("%s=%s（要求%s）" % (mdef["label"], fmt_value(v, mdef.get("fmt", 2)),
                                                "；".join(describe(r) for r in failed)))
                elif verdict == "pass":
                    any_pass = True

            verdict = "fail" if fails else ("pass" if any_pass else None)
            if verdict == "fail":
                n_fail += 1
            elif verdict == "pass":
                n_pass += 1
            for i, col in enumerate(cols):
                if col["id"] == "v:verdict":
                    txt = "不合格" if verdict == "fail" else ("合格" if verdict == "pass" else "—")
                    cells[i] = {"v": txt, "t": txt, "r": verdict}
                    st = ev.verdict_style(verdict)
                    if st:
                        cells[i]["s"] = st
                elif col["id"] == "v:fails":
                    txt = "；".join(fails)
                    cells[i] = {"v": txt, "t": txt}
                    if fails:
                        st = ev.verdict_style("fail")
                        if st:
                            cells[i]["s"] = st

            rk = row_key(rep, lab["id"] if lab else ALL_LABEL)
            row = {
                "key": rk,
                "report_id": rep.report_id,
                "label_id": lab["id"] if lab else ALL_LABEL,
                "platform": rep.platform,
                "device": row_device,
                "device_model": row_device_model,
                "tier": tier,
                "verdict": verdict,
                "cells": cells,
            }
            # 单元格级样式按“行标识 + 列 id”挂到 cell["cs"]；网页、复制 HTML、
            # Excel、快照共用同一份数据，不把样式写进原始值 v。
            for i, col in enumerate(cols):
                cs = raw_cell_styles.get(rk + "|" + col["id"])
                if isinstance(cs, dict) and cs:
                    cells[i]["cs"] = cs
            rows.append(row)

    return {"columns": cols, "rows": rows,
            "summary": {"rows": len(rows), "pass": n_pass, "fail": n_fail,
                        "unjudged": len(rows) - n_pass - n_fail}}


def output_view(table: Dict[str, Any], template: Dict[str, Any],
                only_rows: Optional[List[str]] = None, *,
                row_keys: Optional[List[str]] = None,
                column_ids: Optional[List[str]] = None) -> Dict[str, Any]:
    """导出/分享当前视图，不修改预览缓存；[] 是空筛选，None 才是全部。

    旧接口的 only_rows 保留 report|label 格式；新导出用含账号的完全行标识，
    缺少任何请求的行/列都视为预览过期，不能部分导出或默默放宽范围。
    两类行参数都按传入顺序；指定列也按传入顺序，但不能重新引入隐藏列。
    """
    if only_rows is not None and not isinstance(only_rows, list):
        raise ValueError("only_rows 必须是行标识列表或 null")
    if row_keys is not None and only_rows is not None:
        raise ValueError("导出不能同时指定 row_keys 和 only_rows")
    rows = table["rows"]
    if row_keys is not None:
        if not isinstance(row_keys, list) or any(not isinstance(k, str) or not k for k in row_keys):
            raise ValueError("row_keys 必须是非空行标识组成的列表")
        if len(set(row_keys)) != len(row_keys):
            raise ValueError("导出范围包含重复行标识，请重新预览")
        by_key = {row.get("key"): row for row in rows}
        if any(k not in by_key for k in row_keys):
            raise ValueError("导出范围中的数据行已变化，请刷新表格后重新预览")
        rows = [by_key[k] for k in row_keys]
    elif only_rows is not None:
        ranks = {}
        for key in only_rows:
            ranks.setdefault(str(key), len(ranks))
        key_of = lambda row: "%s|%s" % (row["report_id"], row["label_id"])
        rows = sorted((r for r in rows if key_of(r) in ranks), key=lambda r: ranks[key_of(r)])
    hidden = set(template.get("hidden_columns") or [])
    visible = [i for i, c in enumerate(table["columns"]) if c["id"] not in hidden]
    if column_ids is None:
        indices = visible
    else:
        by_id = {table["columns"][i]["id"]: i for i in visible}
        if not isinstance(column_ids, list) or any(not isinstance(cid, str) or not cid for cid in column_ids):
            raise ValueError("column_ids 必须是非空列标识组成的列表")
        if len(set(column_ids)) != len(column_ids):
            raise ValueError("导出范围包含重复列标识，请重新预览")
        if any(cid not in by_id for cid in column_ids):
            raise ValueError("导出范围包含不可见或已变化的数据列，请重新预览")
        indices = [by_id[cid] for cid in column_ids]
    if not indices:
        raise ValueError("请至少显示一列后再导出或分享")
    # 先投影再拷贝：隐藏列和过滤掉的行无需复制；返回对象仍完全隔离。
    projected = dict(table)
    projected["columns"] = [table["columns"][i] for i in indices]
    projected["rows"] = [dict(row, cells=[row["cells"][i] for i in indices]) for row in rows]
    tbl = copy.deepcopy(projected)
    n_pass = sum(r.get("verdict") == "pass" for r in tbl["rows"])
    n_fail = sum(r.get("verdict") == "fail" for r in tbl["rows"])
    tbl["summary"] = {"rows": len(tbl["rows"]), "pass": n_pass, "fail": n_fail,
                      "unjudged": len(tbl["rows"]) - n_pass - n_fail}
    return tbl
