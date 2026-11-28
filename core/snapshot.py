# -*- coding: utf-8 -*-
"""只读分享快照：把当前表格渲染成自带样式的 HTML，存到 data/snapshots/。

【安全设计】
  · 快照只包含表格数据（含报告名链接），不包含 token、cookie 或 MCP 配置；
  · 访问快照不需要 token，适合发给没有 PerfDog 账号的同事；
  · 可选访问密码：PBKDF2-HMAC-SHA256 加盐存储，不保存明文；
  · 限时快照最长 30 天；显式 expires=0 表示永久，默认仍为 24 小时；
  · 永久只表示不自动过期，仍需服务运行并保留快照文件；
  · 所有单元格文本都做 HTML 转义，链接只允许 https://perfdog.qq.com/；
  · 关闭开关（环境变量 PERFDOG_ALLOW_SNAPSHOT=0）时创建接口直接拒绝。

【存储】
    data/snapshots/index.json   索引：id / 标题 / 平台 / 创建时间 / 过期时间 / 密码哈希
    data/snapshots/<id>.html    完整静态页面（无脚本）
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import secrets
import threading
import time
from typing import Any, Dict, Optional

from . import storage

_lock = threading.RLock()
SNAP_DIR = os.path.join(storage.BASE, "snapshots")
INDEX = os.path.join(SNAP_DIR, "index.json")
ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
MAX_AGE_HOURS = 24 * 30


def _read_index() -> Dict[str, Any]:
    try:
        with open(INDEX, "r", encoding="utf-8") as fh:
            data = json.load(fh)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_index(data: Dict[str, Any]) -> None:
    os.makedirs(SNAP_DIR, exist_ok=True)
    tmp = INDEX + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, INDEX)


def is_permanent(meta: Dict[str, Any]) -> bool:
    """只有明确的 expires=0 才永久；旧索引缺少该字段不能变成永久。"""
    return meta.get("expires") == 0 and not isinstance(meta.get("expires"), bool)


def _cleanup(data: Dict[str, Any]) -> bool:
    """清理过期/损坏的索引；返回是否变化，让读取也同步持久化清理结果。"""
    now = int(time.time())
    dead = []
    for sid, meta in data.items():
        if not ID_RE.fullmatch(sid) or not isinstance(meta, dict):
            dead.append(sid)
            continue
        if is_permanent(meta):
            continue
        try:
            expired = int(meta.get("expires") or 0) <= now
        except (ValueError, TypeError, OverflowError):
            expired = True
        if expired:
            dead.append(sid)
    for sid in dead:
        data.pop(sid, None)
        # 损坏的索引不能把删除路径带出快照目录。
        if not ID_RE.fullmatch(sid):
            continue
        try:
            os.remove(os.path.join(SNAP_DIR, sid + ".html"))
        except OSError:
            pass
    return bool(dead)


def _hash(password: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000).hex()


def _esc(v: Any) -> str:
    return html.escape("" if v is None else str(v))


def _safe_link(url: Any) -> str:
    s = str(url or "")
    if s.startswith("https://perfdog.qq.com/"):
        return _esc(s)
    return ""


def render_html(table: Dict[str, Any], template: Dict[str, Any], meta: Dict[str, Any]) -> str:
    """把 build_table 的结果渲染成一份无脚本、可打印的静态页。"""
    cols = table.get("columns") or []
    rows = table.get("rows") or []
    title = _esc(meta.get("title") or "PerfDog 性能数据")
    plat = _esc(meta.get("platform") or "")
    created = time.strftime("%Y-%m-%d %H:%M", time.localtime(meta.get("created") or time.time()))
    expires = ("永久有效" if is_permanent(meta) else
               time.strftime("%Y-%m-%d %H:%M", time.localtime(meta.get("expires") or time.time())))
    summary = table.get("summary") or {}
    pc = template.get("print") if isinstance(template.get("print"), dict) else {}
    landscape = pc.get("orientation") != "portrait"
    fit_width = pc.get("fit_width") is not False
    repeat_header = pc.get("repeat_header") is not False
    margin = "8mm" if pc.get("margin") == "narrow" else "12mm"
    wrap = template.get("wrap_text") is True
    row_height = template.get("row_height", "auto")
    if not isinstance(row_height, (int, float)):
        row_height = None

    # 分组表头：连续同组列合并；同时算出每页表格的列宽风格
    group_cells = []
    i = 0
    while i < len(cols):
        j = i
        while j + 1 < len(cols) and cols[j + 1].get("group") == cols[i].get("group"):
            j += 1
        group_cells.append((cols[i].get("group") or "", j - i + 1))
        i = j + 1
    group_colors = {
        "基础信息": "#4B5563", "FPS": "#1D4ED8", "帧率稳定性": "#0E7490",
        "CPU": "#B45309", "GPU": "#7C3AED", "内存": "#047857", "判定": "#B91C1C",
    }

    out = [
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width,initial-scale=1'>",
        "<meta name='robots' content='noindex,nofollow'>",
        "<title>" + title + "</title><style>",
        "body{font-family:'Microsoft YaHei',system-ui,sans-serif;margin:0;padding:24px;background:#f5f7fa;color:#1F2733}",
        ".card{max-width:1600px;margin:0 auto;background:#fff;border:1px solid #e5e7eb;border-radius:10px;padding:20px 22px;box-shadow:0 1px 3px rgba(0,0,0,.05)}",
        "h1{font-size:20px;margin:0 0 6px}",
        ".meta{font-size:12px;color:#6b7280;margin-bottom:14px;line-height:1.8}",
        ".chips span{display:inline-block;background:#eef2ff;color:#3730a3;border-radius:10px;padding:1px 8px;margin-right:6px;font-size:12px}",
        ".wrap{overflow:auto;border:1px solid #e5e7eb;border-radius:6px}",
        "table{border-collapse:collapse;font-size:12px;white-space:" + ("normal" if wrap else "nowrap") +
        ";min-width:100%;" + ("width:100%;table-layout:fixed;" if fit_width else "") + "}",
        "th,td{border:1px solid #e5e7eb;padding:5px 9px;text-align:center" +
        (";height:" + str(row_height) + "px" if row_height else "") + "}",
        "table.wrap td,table.wrap th{white-space:normal;word-break:break-word}",
        "thead th{position:sticky;top:0;z-index:2}",
        "th.grp{color:#fff;font-weight:600}",
        "th.col{background:#eef1f6;font-weight:600;border-bottom:2px solid #94a3b8}",
        "td.l{text-align:left}",
        "td.fail{color:#b91c1c;font-weight:700}",
        "td.pass{color:#047857}",
        "tr:nth-child(even) td{background:#fbfcfe}",
        ".tip{margin-top:12px;font-size:12px;color:#6b7280;line-height:1.8}",
        "@page{size:A4 " + ("landscape" if landscape else "portrait") + ";margin:" + margin + "}",
        "@media print{body{background:#fff;padding:0}.card{border:0;box-shadow:none;max-width:none}thead th{position:static}"
        "thead{display:" + ("table-header-group" if repeat_header else "table-row-group") + "}"
        "table{font-size:10px}.wrap{overflow:visible}}",
        "</style></head><body><div class='card'>",
        "<h1>" + title + "</h1>",
        "<div class='meta'>平台：" + plat + "　|　创建：" + created + "　|　有效期至：" + expires,
        "<br><span class='chips'><span>共 " + str(summary.get("rows", len(rows))) + " 行</span>"
        "<span>合格 " + str(summary.get("pass", 0)) + "</span>"
        "<span>不合格 " + str(summary.get("fail", 0)) + "</span></span></div>",
        "<div class='wrap'><table><thead><tr>",
    ]
    for g, span in group_cells:
        out.append("<th class='grp' colspan='%d' style='background:%s'>%s</th>" %
                   (span, group_colors.get(g, "#6B7280"), _esc(g)))
    out.append("</tr><tr>")
    for c in cols:
        mark = "（整场）" if c.get("whole_only") else ""
        out.append("<th class='col'>" + _esc(c.get("label")) + mark + "</th>")
    out.append("</tr></thead><tbody>")
    if not rows:
        out.append("<tr><td colspan='%d'>没有数据</td></tr>" % max(len(cols), 1))
    for row in rows:
        out.append("<tr>")
        for ci, c in enumerate(cols):
            cell = (row.get("cells") or [{}] * len(cols))[ci] if ci < len(row.get("cells") or []) else {}
            cls = "l" if c.get("kind") == "info" or c.get("id") == "v:fails" else ""
            if row.get("verdict") == "fail" and c.get("id") == "v:verdict":
                cls += " fail"
            elif row.get("verdict") == "pass" and c.get("id") == "v:verdict":
                cls += " pass"
            txt = _esc(cell.get("t", ""))
            link = _safe_link(cell.get("link"))
            body = "<a href='%s' target='_blank' rel='noopener noreferrer'>%s</a>" % (link, txt) if link else txt
            # 只保留最基础的单元格样式，避免快照里出现任意 CSS 注入；
            # 阈值样式 s 先应用，单元格级 cs 后应用，与网页优先级一致。
            style = ""
            for st in (cell.get("s") or {}, cell.get("cs") or {}):
                color = str(st.get("color") or "")
                if re.match(r"^#[0-9A-Fa-f]{6}$", color):
                    style += "color:" + color + ";"
                if st.get("bold"):
                    style += "font-weight:700;"
                if st.get("italic"):
                    style += "font-style:italic;"
                size = st.get("size")
                if isinstance(size, (int, float)) and 8 <= size <= 32:
                    style += "font-size:%dpx;" % int(size)
                fill = str(st.get("fill") or "")
                if re.match(r"^#[0-9A-Fa-f]{6}$", fill):
                    style += "background:" + fill + ";"
            link_style = "color:inherit;text-decoration:underline" if cell.get("cs") else ""
            body = ("<a href='%s' style='%s' target='_blank' rel='noopener noreferrer'>%s</a>"
                    % (link, link_style, txt)) if link else txt
            out.append("<td class='%s' style='%s'>%s</td>" % (cls.strip(), style, body))
        out.append("</tr>")
    out.append("</tbody></table></div>")
    out.append("<div class='tip'>这是 PerfDog 性能数据的只读快照，访问不需要 token；"
               "限时快照过期后失效；永久快照不自动过期，但仍需服务运行并保留文件。"
               "页面可直接用浏览器「打印 → 另存为 PDF」。</div>")
    out.append("</div></body></html>")
    return "".join(out)


def render_password_page(meta: Dict[str, Any], error: str = "") -> str:
    title = _esc(meta.get("title") or "PerfDog 快照")
    msg = "<p style='color:#b91c1c'>" + _esc(error) + "</p>" if error else ""
    return ("<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<meta name='robots' content='noindex,nofollow'><title>" + title + "</title>"
            "<style>body{font-family:'Microsoft YaHei',sans-serif;background:#f5f7fa;display:flex;"
            "align-items:center;justify-content:center;min-height:100vh;margin:0}"
            ".box{background:#fff;border:1px solid #e5e7eb;border-radius:10px;padding:28px 32px;"
            "box-shadow:0 2px 8px rgba(0,0,0,.06);width:340px}h1{font-size:17px;margin:0 0 14px}"
            "input{width:100%;box-sizing:border-box;padding:9px 11px;border:1px solid #d1d5db;"
            "border-radius:6px;font-size:14px}button{margin-top:12px;width:100%;padding:9px;"
            "border:0;border-radius:6px;background:#0052D9;color:#fff;font-size:14px;cursor:pointer}"
            "p{font-size:12px;color:#6b7280}</style></head><body><form class='box' method='post'>"
            "<h1>该快照需要访问密码</h1>" + msg +
            "<input type='password' name='password' placeholder='请输入访问密码' autofocus required>"
            "<button type='submit'>查看快照</button><p>密码由分享者设置；连续输错请稍后再试。</p>"
            "</form></body></html>")


def create(table: Dict[str, Any], template: Dict[str, Any], platform: str,
           title: str, expire_hours: int = 24, password: str = "") -> Dict[str, Any]:
    """创建快照，返回 {id, path, expires}；调用方负责 token 鉴权。"""
    if os.environ.get("PERFDOG_ALLOW_SNAPSHOT", "1") == "0":
        raise PermissionError("服务器已关闭分享快照功能（PERFDOG_ALLOW_SNAPSHOT=0）")
    try:
        if isinstance(expire_hours, bool):
            raise ValueError("有效期不能是布尔值")
        hours = int(expire_hours)
    except (TypeError, ValueError, OverflowError):
        hours = 24
    # 只有显式 0 请求永久；False、0.5 等不能在 int() 后意外变成永久。
    permanent = hours == 0 and expire_hours in (0, "0")
    hours = 0 if permanent else max(1, min(MAX_AGE_HOURS, hours))
    password = str(password or "")
    if len(password) > 64:
        raise ValueError("快照密码最多 64 个字符")
    sid = secrets.token_urlsafe(18)
    now = int(time.time())
    meta = {
        "id": sid,
        "title": str(title or "PerfDog 性能数据")[:100],
        "platform": str(platform or "")[:40],
        "created": now,
        "expires": 0 if hours == 0 else now + hours * 3600,
        "rows": int((table.get("summary") or {}).get("rows") or 0),
        "columns": len(table.get("columns") or []),
        "password": bool(password),
    }
    if password:
        salt = secrets.token_bytes(16)
        meta["salt"] = salt.hex()
        meta["hash"] = _hash(password, salt)
    html_text = render_html(table, template, meta)
    with _lock:
        data = _read_index()
        _cleanup(data)
        os.makedirs(SNAP_DIR, exist_ok=True)
        path = os.path.join(SNAP_DIR, sid + ".html")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(html_text)
        data[sid] = meta
        _write_index(data)
    return {"id": sid, "path": "/snapshot/" + sid,
            "expires": meta["expires"], "password": bool(password)}


def get(sid: str) -> Optional[Dict[str, Any]]:
    if not ID_RE.fullmatch(str(sid or "")):
        return None
    with _lock:
        data = _read_index()
        if _cleanup(data):
            _write_index(data)
        meta = data.get(sid)
        if not meta:
            _write_index(data)
            return None
        path = os.path.join(SNAP_DIR, sid + ".html")
        if not os.path.exists(path):
            data.pop(sid, None)
            _write_index(data)
            return None
        return dict(meta, file=path)


def verify(meta: Dict[str, Any], password: str) -> bool:
    if not meta.get("password"):
        return True
    try:
        salt = bytes.fromhex(meta.get("salt") or "")
        return secrets.compare_digest(_hash(str(password or ""), salt), str(meta.get("hash") or ""))
    except (ValueError, TypeError):
        return False


def cookie_name(sid: str) -> str:
    return "pd_snap_" + re.sub(r"[^0-9A-Za-z_-]", "", sid)[:40]


def cookie_value(meta: Dict[str, Any]) -> str:
    """验证通过后写入的 cookie：由快照 id + 密码哈希派生，不包含密码本身。"""
    raw = (str(meta.get("id")) + "|" + str(meta.get("hash") or "")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:40]
