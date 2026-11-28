# -*- coding: utf-8 -*-
"""基线对比：把「其它行」和「基线行」的指标值做差，生成对比数据。

用于两处：
  1. 网页表格：单元格里显示 +3.2 (+8.1%) 这样的小字；
  2. 导出 Excel：单独一张「基线对比」工作表。

注意：只有「同一列、两边都是数字」才比较；缺失值不参与，避免把空白当成 0。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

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


def compare_rows(table: Dict[str, Any], baseline: Dict[str, Any]) -> List[Dict[str, Any]]:
    """生成对比明细（不含基线自己那一行）。"""
    cols = table.get("columns") or []
    out: List[Dict[str, Any]] = []
    for row in table.get("rows") or []:
        rk, bk = row.get("key"), baseline.get("key")
        same_row = rk == bk if rk and bk else (
            (row.get("report_id"), str(row.get("label_id"))) == (baseline.get("report_id"), str(baseline.get("label_id")))
        )
        if same_row:
            continue
        name = row_label(table, row)
        for ci, col in enumerate(cols):
            if col.get("kind") != "metric":
                continue
            cur = row["cells"][ci].get("v")
            base = baseline["cells"][ci].get("v")
            if not isinstance(cur, (int, float)) or not isinstance(base, (int, float)):
                continue
            diff = float(cur) - float(base)
            pct = (diff / float(base) * 100.0) if base not in (0, 0.0) else None
            out.append({
                "row": name, "metric": col.get("label"), "base": float(base),
                "cur": float(cur), "diff": diff, "pct": pct,
                "better": diff_style(col.get("id", ""), diff),
            })
    return out


def annotate_cells(table: Dict[str, Any], baseline: Dict[str, Any]) -> None:
    """给非基线行补上 diff / pct / diff_cls 三个字段（原地修改，网页直接用）。"""
    cols = table.get("columns") or []
    for row in table.get("rows") or []:
        if row is baseline:
            row["is_baseline"] = True
            continue
        for ci, col in enumerate(cols):
            if col.get("kind") != "metric":
                continue
            cur = row["cells"][ci].get("v")
            base = baseline["cells"][ci].get("v")
            if not isinstance(cur, (int, float)) or not isinstance(base, (int, float)):
                continue
            diff = float(cur) - float(base)
            row["cells"][ci]["diff"] = diff
            row["cells"][ci]["pct"] = (diff / float(base) * 100.0) if base not in (0, 0.0) else None
            row["cells"][ci]["diff_cls"] = diff_style(col.get("id", ""), diff)
