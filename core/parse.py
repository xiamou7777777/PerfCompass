# -*- coding: utf-8 -*-
"""解析 PerfDog MCP 返回的 TOON 文本。

【为什么需要这一层】
    PerfDog MCP 的工具结果不是标准 JSON，而是「TOON」——一种类 Markdown 的表格文本，
    例如：

        ## metadata
          case_name: 骑马跑图-iqoo neo6
          platform: Android
          ...
        ## statistics
        statistics[1]{name,count,avg,min,max,p50,p95,p99}:
          fps,233,28.0598,20.9894,32,28.12,30.03,31
        ## label2
          label_id: 1
          name: label2
          start_sec: 0
          end_sec: 232
          stats[201]{metric,value}:
          mem_native_pss_avg,375.9172
          ...

    表格的格式是「表头{列名,列名}:」+「缩进两格的 CSV 行」。

【两个必须注意的坑】
    1. 字段名里可能含逗号以外的一切字符（空格、斜杠、括号、中文），
       但值可能是含逗号的 JSON 统计块（ps_statistic 等），所以按「首个逗号」
       split(",", 1) 切：左边是字段名，右边整体是值，JSON 里的逗号不会被截断。
    2. 值可能是数字，也可能是 "map[]"、空串这类非数字，统一交给 to_number()
       返回 None，绝不能用 0 代替（0 会被当成真实测量值）。
"""
from __future__ import annotations

import json
import math
import re
from typing import Any, Dict, List, Optional

UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
CID_RE = re.compile(r"(?<![\d.])(\d{4,10})(?![\d.])")

PLATFORM_ALIASES = {
    "android": "Android", "ios": "iOS", "switch": "Switch", "windows": "Windows",
    "playstation": "PlayStation", "xbox": "Xbox", "harmony": "HarmonyOS",
    "harmonyos": "HarmonyOS", "ohos": "HarmonyOS",
}
PLATFORM_CODES = {1: "Android", 2: "iOS", 3: "Switch", 4: "Windows", 5: "PlayStation", 6: "Xbox", 7: "HarmonyOS"}


def to_number(text: Any) -> Optional[float]:
    if isinstance(text, (int, float)):
        return float(text)
    s = (str(text) if text is not None else "").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def normalize_platform(raw: str) -> str:
    """把平台名统一成目录里用的写法（Android / iOS / HarmonyOS …）。

    PerfDog 返回的是 "Android"、"iOS"，但工具/历史数据里也可能是 "android"、"Harmony"，
    统一成规范名后才能匹配 METRIC_CATALOG 里按平台配置的字段。
    """
    return PLATFORM_ALIASES.get((raw or "").strip().lower(), raw or "未知")


def extract_ref(raw: str):
    """从用户粘贴的任意文本里抠出报告标识。

    支持的输入：
        https://perfdog.qq.com/xxx/<36位UUID>?from=share   → ("uuid", uuid)
        裸 UUID                                            → ("uuid", uuid)
        数字 caseId（老报告）                               → ("cid", "4802227")
    找不到返回 (None, None)，由上层报「无法识别」。

    注意 CID 的正则排除了紧跟小数点的情况，避免把 "1.0.152" 里的数字误当 caseId。
    """
    s = (raw or "").strip().strip('"').strip("'")
    m = UUID_RE.search(s)
    if m:
        return "uuid", m.group(0).lower()
    m = CID_RE.search(s)
    if m:
        return "cid", m.group(1)
    return None, None


def extract_password(raw: str) -> str:
    """从分享链接里取出内嵌的 ?password=xxx；没有返回空。

    PerfDog 带密码的分享链接把密码放在查询参数里，粘贴整条链接即可解析，
    不必再手动填「分享密码」。只认 password 参数，不改动链接其它部分。
    """
    m = re.search(r"[?&]password=([^&#\s]+)", raw or "")
    return m.group(1) if m else ""


def parse_metadata(text: str) -> Dict[str, Any]:
    """解析 get_report_data 的 `## metadata` 块，外加单独一行的 metrics_available。

    顶层字段是两格缩进（case_name、platform、device…）；`device_details` 的子项
    是四格缩进，收进 `meta["device_details"]` 字典。设备序列号（device_id /
    SerialNum）就在这里，独立的「设备序列号」列使用它；缺失时显示「—」。
    metrics_available 是有用的：它告诉我们这份报告到底有哪些指标，
    后面挑趋势图指标时要靠它（不同平台/客户端的指标名不一样）。
    """
    meta: Dict[str, Any] = {}
    in_meta = False
    for line in (text or "").split("\n"):
        if line.startswith("metrics_available:"):
            meta["metrics_available"] = line.split(":", 1)[1].strip()
            continue
        if line.startswith("## "):
            in_meta = line[3:].strip() == "metadata"
            continue
        if not in_meta:
            continue
        if line.startswith("    "):
            s = line.strip()
            if not s or ":" not in s:
                continue
            k, v = s.split(":", 1)
            details = meta.get("device_details")
            if not isinstance(details, dict):
                details = {}
                meta["device_details"] = details
            details[k.strip()] = v.strip()
            continue
        s = line.strip()
        if not s or ":" not in s:
            continue
        k, v = s.split(":", 1)
        if k.strip() == "device_details":
            meta["device_details"] = {}
        else:
            meta[k.strip()] = v.strip()
    return meta


def parse_label_stats(text: str) -> List[Dict[str, Any]]:
    """解析 list_labels(include_statistics=True) 的结果。

    返回 [{id, name, start, end, duration, stats}]，每个元素就是一个场景(Label)。
    stats 是「字段名 -> 数值」的字典，直接就是表格一行的数据。

    解析要点：
      · 每个 "## xxx" 开一个新的 Label 段
      · "stats[N]{metric,value}:" 之后、缩进两格的行才是数据行
      · 遇到第一个非两格缩进的行就结束（进入下一个段落）
      · Label 名字里可能有空格、中文，不做任何假设
    """
    out: List[Dict[str, Any]] = []
    cur: Optional[Dict[str, Any]] = None
    in_stats = False
    for line in (text or "").split("\n"):
        if line.startswith("## "):
            cur = {"title": line[3:].strip(), "props": {}, "stats": {}}
            out.append(cur)
            in_stats = False
            continue
        if cur is None:
            continue
        s = line.strip()
        if not s:
            continue
        if s.startswith("stats[") and s.endswith(":"):
            in_stats = True
            continue
        if in_stats:
            if "," not in s:
                continue
            # 按「首个逗号」切：指标名不含逗号，而值可能是含逗号的 JSON 统计块
            # （ps_statistic/xbox_statistic/custom_statistic 等），用 rsplit 会截断。
            k, v = s.split(",", 1)
            k = k.strip()
            if k:
                num = to_number(v)
                cur["stats"][k] = num if num is not None else v.strip()
        elif ":" in s:
            k, v = s.split(":", 1)
            cur["props"][k.strip()] = v.strip()

    labels = []
    for sec in out:
        p = sec["props"]
        lid = p.get("label_id")
        labels.append({
            "id": int(float(lid)) if to_number(lid) is not None else None,
            "name": p.get("name") or sec["title"],
            "start": to_number(p.get("start_sec")),
            "end": to_number(p.get("end_sec")),
            "duration": to_number(p.get("duration_sec")),
            "stats": expand_statistic_blobs(sec["stats"]),
        })
    return labels


def expand_statistic_blobs(stats: Dict[str, Any]) -> Dict[str, Any]:
    """把 `*_statistic` 的 JSON 统计块展开成平铺字段（照 PerfDog Web 的合并口径）。

    PerfDog 把主机(PS/Xbox)、自定义、GPU Counter、线程 CPU 等数据塞在
    ps_statistic / xbox_statistic / custom_statistic / gpu_counter_statistic /
    thread_cpu_usage_statistic(_new) 这些 JSON 字符串里；Web 端解析后直接平铺合并。
    这里同样展开，里面的数值字段才能被目录/自适应列识别。空块/非 JSON 原样跳过，
    原块键保留（目录侧按噪声过滤，不会出列）。只合并「真实有限数字」，嵌套对象忽略。
    """
    if not stats:
        return stats
    extra: Dict[str, Any] = {}
    for k, v in stats.items():
        if not k.endswith("_statistic") or not isinstance(v, str):
            continue
        t = v.strip()
        if not t.startswith("{"):
            continue
        try:
            obj = json.loads(t)
        except (ValueError, TypeError):
            continue
        if not isinstance(obj, dict):
            continue
        for ik, iv in obj.items():
            if isinstance(iv, bool) or not isinstance(iv, (int, float)):
                continue
            if math.isfinite(iv):
                extra.setdefault(str(ik), iv)
    if extra:
        merged = dict(stats)
        merged.update(extra)
        return merged
    return stats


def parse_table_block(text: str, prefix: str) -> List[Dict[str, str]]:
    """通用表格解析：`prefix[N]{a,b,c}:` 后面跟 N 行 CSV。

    目前用于解析 labels 列表（每行是 label_id,name,start_sec,end_sec,duration_sec），
    搜索报告时也是用它判断「这个报告有几个 label」。
    """
    lines = (text or "").split("\n")
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith(prefix + "[") and "{" in s and s.endswith(":"):
            cols = [c.strip() for c in s[s.index("{") + 1:s.rindex("}")].split(",")]
            rows = []
            for row in lines[i + 1:]:
                if not row.startswith("  ") or not row.strip():
                    break
                parts = [p.strip() for p in row.strip().split(",")]
                rows.append(dict(zip(cols, parts)))
            return rows
    return []
