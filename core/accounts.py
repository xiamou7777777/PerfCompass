# -*- coding: utf-8 -*-
"""多账号请求信封。

多账号模式不把 token 存到服务端：浏览器每次请求用
``X-PerfDog-Accounts: [{"alias": "张三", "token": "..."}]`` 带上。
这里只负责校验、去重、生成本次请求内使用的账号标签。
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List
from urllib.parse import unquote

from core.fetch import user_id

MAX_ACCOUNTS = 5
_WS_RE = re.compile(r"^[A-Za-z0-9_-]{8,48}$")


def _clean_alias(value: Any, fallback: str) -> str:
    text = "".join(ch for ch in str(value or "") if ch.isprintable()).strip()
    return (text or fallback)[:20]


def normalize(raw: Any) -> List[Dict[str, str]]:
    """把前端传来的账号数组规范化；任何不安全/重复项都丢掉或报错。"""
    if not isinstance(raw, list) or not raw:
        raise ValueError("多账号模式至少需要 1 个账号")
    if len(raw) > MAX_ACCOUNTS:
        raise ValueError("最多只支持 %d 个账号" % MAX_ACCOUNTS)
    out: List[Dict[str, str]] = []
    seen = set()
    for idx, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            raise ValueError("账号格式不正确")
        token = str(item.get("token") or "").strip()
        if not token:
            raise ValueError("第 %d 个账号没有 token" % idx)
        if len(token) > 200:
            raise ValueError("第 %d 个账号 token 格式不正确" % idx)
        aid = user_id(token)
        if aid in seen:
            continue
        seen.add(aid)
        out.append({
            "account_id": aid,
            "alias": _clean_alias(item.get("alias"), "账号%d" % idx),
            "token": token,
        })
    if not out:
        raise ValueError("没有有效账号")
    return out


def parse_header(value: str) -> List[Dict[str, str]]:
    text = (value or "").strip()
    if not text:
        return []
    # 前端对可能含中文的备注名做了 percent-encode；无编码时 unquote 也不会改变 ASCII。
    text = unquote(text)
    try:
        raw = json.loads(text)
    except ValueError:
        raise ValueError("账号请求头不是合法 JSON")
    return normalize(raw)


def accounts_header(accounts: List[Dict[str, str]]) -> str:
    return json.dumps([{"alias": a["alias"], "token": a["token"]} for a in accounts],
                      ensure_ascii=False, separators=(",", ":"))


def workspace_uid(value: str) -> str:
    """工作区 id → 存储用 uid。只接受安全字符，避免路径穿越。"""
    value = (value or "").strip()
    if not value:
        return ""
    if not _WS_RE.match(value):
        raise ValueError("工作区标识格式不正确")
    return "ws_" + value


def account_map(accounts: List[Dict[str, str]]) -> Dict[str, Dict[str, str]]:
    return {a["account_id"]: a for a in accounts}


def alias_map(accounts: List[Dict[str, str]]) -> Dict[str, str]:
    return {a["account_id"]: a["alias"] for a in accounts}


def public(accounts: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """给前端/日志的账号信息，永远不带 token。"""
    return [{"account_id": a["account_id"], "alias": a["alias"]} for a in accounts]
