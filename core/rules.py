# -*- coding: utf-8 -*-
"""阈值规则、样式预设、档位匹配。

【一条规则长这样】
    {
      "metric": "fps_avg",           # 对哪个指标判定（列 id）
      "scope":  "all" | "platform:Android" | "tier:高",   # 适用范围
      "op":     "ge" | "gt" | "le" | "lt" | "between" | "outside",
      "v1": 30, "v2": null,          # between / outside 才用 v2
      "fail_style": "default" | 预设名 | {"bold":true,"color":"#C00000"},
      "pass_style": 同上,
      "enabled": true
    }

【优先级：档位 > 平台 > 全部】
    同一指标可能同时命中「全部 FPS≥25」「iOS FPS≥55」「高档 FPS≥40」三条。
    做法是取「最具体」的那一层，而不是把所有规则叠加：
        iPhone 17 属于「高」档 → 只看档位规则（≥40）；
        iPhone 13 不在任何档位 → 退到平台规则（iOS ≥55）；
        没有平台规则的外设 → 才用「全部」规则（≥25）。
    同一层级里如果配了多条（比如 FPS≥40 且 FPS≥45），则需要全部满足。

【样式】
    预设名（红底白字、加粗绿字…）或自定义 {bold, color, fill}。
    fail_style/pass_style 写 "default" 时表示「沿用模板里的默认超阈值/达标样式」，
    这样改一次全局默认就能影响所有还没单独设置的规则。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

# 样式预设：color = 字色，fill = 单元格底色（都没写就是「不标记」）
STYLE_PRESETS: Dict[str, Dict[str, Any]] = {
    "none":        {},
    "red_bold":    {"bold": True, "color": "#C00000"},
    "red":         {"color": "#C00000"},
    "red_fill":    {"color": "#9C0006", "fill": "#FFC7CE"},
    "red_solid":   {"bold": True, "color": "#FFFFFF", "fill": "#C00000"},
    "orange_bold": {"bold": True, "color": "#ED7D31"},
    "yellow_fill": {"color": "#9C5700", "fill": "#FFEB9C"},
    "green_bold":  {"bold": True, "color": "#00B050"},
    "green":       {"color": "#00B050"},
    "green_fill":  {"color": "#006100", "fill": "#C6EFCE"},
    "bold":        {"bold": True},
}

DEFAULT_STYLES = {"fail": "red_bold", "pass": "none"}

OPS = {
    "ge": ("≥", lambda v, a, b: v >= a),
    "gt": (">", lambda v, a, b: v > a),
    "le": ("≤", lambda v, a, b: v <= a),
    "lt": ("<", lambda v, a, b: v < a),
    "between": ("介于", lambda v, a, b: min(a, b) <= v <= max(a, b)),
    "outside": ("不介于", lambda v, a, b: not (min(a, b) <= v <= max(a, b))),
}

_HEX = re.compile(r"^#?[0-9a-fA-F]{6}$")


def _hex(c: Any) -> Optional[str]:
    if isinstance(c, str) and _HEX.match(c.strip()):
        c = c.strip()
        return ("#" + c.lstrip("#")).upper()
    return None


def resolve_style(style: Any, fallback: Any = None) -> Dict[str, Any]:
    """把预设名/对象/"default" 统一成 {bold,color,fill}。"""
    if style in (None, "", "default"):
        if fallback is None:
            return {}
        return resolve_style(fallback, None)
    if isinstance(style, str):
        return dict(STYLE_PRESETS.get(style, {}))
    if isinstance(style, dict):
        out = {}
        if style.get("bold"):
            out["bold"] = True
        if _hex(style.get("color")):
            out["color"] = _hex(style.get("color"))
        if _hex(style.get("fill")):
            out["fill"] = _hex(style.get("fill"))
        return out
    return {}


def norm_device(s: str) -> str:
    return re.sub(r"\s+", "", (s or "")).lower()


def tier_of(device: str, tiers: List[Dict[str, Any]]) -> str:
    """设备型号 → 档位名；没分档返回空串。

    匹配时忽略空格和大小写（"iPhone 17" 与 "iphone17" 视为同一台），
    因为 PerfDog 里同一机型可能写法不一致。
    """
    d = norm_device(device)
    if not d:
        return ""
    for t in tiers or []:
        for dev in t.get("devices") or []:
            if norm_device(dev) == d:
                return t.get("name", "")
    return ""


def _scope_rank(scope: str, platform: str, tier: str) -> int:
    """规则与当前行的匹配程度：0=不适用 1=全部 2=平台 3=档位。

    返回 0 表示这条规则跟当前报告/设备无关（比如 iOS 的规则遇到 Android 报告）。
    数值越大越具体，最终只采用最大值的那些规则。
    """
    scope = scope or "all"
    if scope == "all":
        return 1
    kind, _, val = scope.partition(":")
    if kind == "platform" and val.lower() == (platform or "").lower():
        return 2
    if kind == "tier" and tier and val == tier:
        return 3
    return 0


def _to_float(v: Any) -> Optional[float]:
    try:
        if v is None or v == "":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def describe(rule: Dict[str, Any]) -> str:
    """把规则转成人话，用于「超标项」列：FPS=39.89（要求≥ 40）。"""
    sym = OPS.get(rule.get("op"), ("?",))[0]
    a, b = rule.get("v1"), rule.get("v2")
    if rule.get("op") in ("between", "outside"):
        return "%s [%s, %s]" % (sym, _fmtn(a), _fmtn(b))
    return "%s %s" % (sym, _fmtn(a))


def _fmtn(v: Any) -> str:
    f = _to_float(v)
    if f is None:
        return "?"
    return ("%g" % f)


def scope_text(scope: str) -> str:
    if not scope or scope == "all":
        return "全部"
    kind, _, val = scope.partition(":")
    return ("平台:" if kind == "platform" else "档位:") + val


class Evaluator:
    """对一份统计数据执行全部规则，算出每个单元格的样式和整行判定。

    构造时就把规则按指标分组、剔除无效规则（未知比较符、阈值没填），
    这样后面逐格判断时只做数值比较，不会反复校验。
    """

    def __init__(self, rules: List[Dict[str, Any]], styles: Dict[str, Any]) -> None:
        self.by_metric: Dict[str, List[Dict[str, Any]]] = {}
        for r in rules or []:
            if r.get("enabled", True) is False or not r.get("metric"):
                continue
            if r.get("op") not in OPS or _to_float(r.get("v1")) is None:
                continue
            if r["op"] in ("between", "outside") and _to_float(r.get("v2")) is None:
                continue
            self.by_metric.setdefault(r["metric"], []).append(r)
        styles = styles or {}
        self.fail_default = styles.get("fail", DEFAULT_STYLES["fail"])
        self.pass_default = styles.get("pass", DEFAULT_STYLES["pass"])

    def has_rules(self, metric: str) -> bool:
        return metric in self.by_metric

    def evaluate(self, metric: str, value: Optional[float], platform: str, tier: str
                 ) -> Tuple[Optional[str], Dict[str, Any], List[Dict[str, Any]]]:
        """对单个单元格做判定。

        返回 (verdict, style, 未通过的规则)：
            verdict  "fail" / "pass" / None（None = 没规则适用或没有数据）
            style    该单元格要套的样式（空 dict = 不标记）
            未通过   用于拼「超标项」列，例如 FPS=39.89（要求≥ 40）
        """
        rules = self.by_metric.get(metric)
        if not rules:                       # 这个指标没配任何规则
            return None, {}, []

        # 只保留最具体的一层规则（档位 > 平台 > 全部）
        ranked = [(r, _scope_rank(r.get("scope", "all"), platform, tier)) for r in rules]
        top = max((rk for _, rk in ranked), default=0)
        if top == 0:                        # 有规则，但都不适用于这个平台/档位
            return None, {}, []
        active = [r for r, rk in ranked if rk == top]

        if value is None:                   # 没数据不判（不能因为缺数据就标红）
            return None, {}, []

        failed = [r for r in active
                  if not OPS[r["op"]][1](value, _to_float(r["v1"]), _to_float(r.get("v2")) or 0.0)]
        if failed:
            # 用第一条失败规则的样式（同层规则通常样式一致）
            return "fail", resolve_style(failed[0].get("fail_style"), self.fail_default), failed
        return "pass", resolve_style(active[0].get("pass_style"), self.pass_default), []

    def verdict_style(self, verdict: Optional[str]) -> Dict[str, Any]:
        if verdict == "fail":
            return resolve_style(self.fail_default)
        if verdict == "pass":
            return resolve_style(self.pass_default)
        return {}
