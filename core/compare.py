# -*- coding: utf-8 -*-
"""基线对比：把「其它行」和「基线行」的指标值做差，生成对比数据。

用于两处：
  1. 网页表格：单元格里显示 +3.2 (+8.1%) 这样的小字；
  2. 导出 Excel：单独一张「基线对比」工作表。

注意：只有「同一列、两边都是数字」才比较；缺失值不参与，避免把空白当成 0。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from . import catalog as C


def metric_good(column_id: str) -> str:
    """指标是「越大越好」还是「越小越好」，用于决定差值红绿。"""
    m = C.metric_def(column_id)
    return (m or {}).get("good", "") if m else ""


def diff_style(column_id: str, diff: float) -> str:
    """返回 'better' / 'worse' / ''。good 未知时不上色。"""
    good = metric_good(column_id)
    if diff == 0 or not good:
        return ""
    if good == "high":
        return "better" if diff > 0 else "worse"
    return "better" if diff < 0 else "worse"


def baseline_of(table: Dict[str, Any], report_id: str, label_id: Any, key: str = "") -> Optional[Dict[str, Any]]:
    """导出如已指定完整行键，直接匹配账号/报告/场景；旧请求仍可只传报告和场景。"""
    for row in table.get("rows") or []:
        if key:
            if row.get("key") == key:
                return row
        elif row.get("report_id") == report_id and str(row.get("label_id")) == str(label_id):
            return row
    return None


def row_label(table: Dict[str, Any], row: Dict[str, Any]) -> str:
    values = {c["id"]: cell.get("t", "")
              for c, cell in zip(table.get("columns") or [], row.get("cells") or [])}
    return "%s · %s" % (values.get("info:case_name") or row.get("report_id", ""),
                        values.get("info:label") or row.get("label_id", ""))


def _key(row: Dict[str, Any]) -> str:
    return row.get("key") or "%s|%s|%s" % (row.get("account_id", ""), row["report_id"], row["label_id"])


def _devices(row: Dict[str, Any]):
    # 用原始型号，而不是可能重名的显示别名；与网页采用同样的拆分、去空白和大小写规则。
    return ["".join(part.split()).lower() for part in
            re.split(r"[;,，；]", row.get("device_model") or row.get("device") or "") if part.strip()]


def baselines_for(table: Dict[str, Any], primary: Any, devices: Any) -> Dict[str, Dict[str, Any]]:
    """在完整表上选基线，筛选/翻页不会改变结果。同型号多条时尊重选择顺序，不推断场景。"""
    if devices is not None and not isinstance(devices, list):
        raise ValueError("设备基线必须是有序列表")
    if not primary and not devices:
        return {}
    rows = table.get("rows") or []
    exact, legacy = {}, {}
    for row in rows:
        exact[_key(row)] = row
        old_key = (str(row["report_id"]), str(row["label_id"]))
        legacy[old_key] = None if old_key in legacy else row  # 旧键在多账号下若重名，不能猜测。

    def resolve(ref):
        if not isinstance(ref, dict):
            raise ValueError("基线必须包含报告行标识")
        key = str(ref.get("key") or "")
        row = exact.get(key) if key else legacy.get((str(ref.get("report_id") or ""), str(ref.get("label_id"))))
        if row is None:
            raise ValueError("基线已不在当前选择中或存在同名行，请重新选择基线")
        return row

    main = resolve(primary) if primary else None
    by_device = {}
    for ref in devices or []:
        base = resolve(ref)
        for code in _devices(base):
            by_device.setdefault(code, base)
    if not by_device:
        return {k: main for k in exact} if main else {}
    chosen = {}
    for key, row in exact.items():
        base = next((by_device[d] for d in _devices(row) if d in by_device), main)
        if base is not None:
            chosen[key] = base
    return chosen


def _delta(current, base):
    if not isinstance(current, (int, float)) or not isinstance(base, (int, float)):
        return None
    diff = float(current) - float(base)
    return diff, (diff / float(base) * 100.0 if base else None)


def compare_rows_by_baseline(table: Dict[str, Any], baselines: Dict[str, Dict[str, Any]], *,
                             source: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """只导出可见行、列；即使基线被隐藏，仍在完整表中按列 ID 取值、按行键确定身份。"""
    if not baselines:
        return []
    source = source if source is not None else table
    source_index = {c["id"]: i for i, c in enumerate(source["columns"])}
    source_rows = {_key(r): r for r in source["rows"]}
    metrics = [(i, source_index[c["id"]], c) for i, c in enumerate(table["columns"]) if c.get("kind") == "metric"]
    names, out = {}, []
    for row in table["rows"]:
        key = _key(row)
        base = baselines.get(key)
        if base is None or _key(base) == key:
            continue
        bk = _key(base)
        if bk not in names:
            device = base.get("device_model") or base.get("device") or ""
            names[bk] = row_label(source, base) + (" · " + device if device else "")
        name = row_label(source, source_rows[key])
        for ci, bi, col in metrics:
            cur, bv = row["cells"][ci].get("v"), base["cells"][bi].get("v")
            change = _delta(cur, bv)
            if change is not None:
                diff, pct = change
                out.append({"row": name, "metric": col.get("label"), "base": bv, "cur": cur,
                            "diff": diff, "pct": pct, "better": diff_style(col["id"], diff),
                            "baseline_label": names[bk], "baseline_key": bk})
    return out


def compare_rows(table: Dict[str, Any], baseline: Dict[str, Any]) -> List[Dict[str, Any]]:
    """保留单主基线调用。"""
    return compare_rows_by_baseline(table, {_key(r): baseline for r in table["rows"]})


def annotate_cells_by_baseline(table: Dict[str, Any], baselines: Dict[str, Dict[str, Any]]) -> None:
    """给非基线行补上 diff / pct / diff_cls 三个字段（原地修改，网页直接用）。"""
    cols = table.get("columns") or []
    for row in table.get("rows") or []:
        key = _key(row)
        baseline = baselines.get(key)
        if baseline is None:
            continue
        row["baseline_key"] = _key(baseline)
        if key == row["baseline_key"]:
            row["is_baseline"] = True
            continue
        for ci, col in enumerate(cols):
            if col.get("kind") != "metric":
                continue
            cur = row["cells"][ci].get("v")
            base = baseline["cells"][ci].get("v")
            change = _delta(cur, base)
            if change is None:
                continue
            diff, pct = change
            row["cells"][ci]["diff"] = diff
            row["cells"][ci]["pct"] = pct
            row["cells"][ci]["diff_cls"] = diff_style(col.get("id", ""), diff)


def annotate_cells(table: Dict[str, Any], baseline: Dict[str, Any]) -> None:
    annotate_cells_by_baseline(table, {_key(r): baseline for r in table["rows"]})
