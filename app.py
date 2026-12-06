#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""PerfDog 报告导出 —— Web 服务入口。

【运行方式】
    源码运行：  python app.py                 # 只允许本机访问
                python app.py --host 0.0.0.0  # 允许局域网同事访问
    打包后的 exe：直接双击（默认监听 0.0.0.0，方便同事访问），
                控制台会打印本机地址和局域网地址。

【整体结构】
    浏览器页面（static/）
        │  每个请求都带 X-PerfDog-Token 请求头（各人填各自的 token）
        ▼
    FastAPI（本文件）
        ├── core/fetch.py    去 PerfDog MCP 拉报告（元数据 + 每个 Label 的统计）
        ├── core/catalog.py  指标目录：名称、单位、对应哪个统计字段、属于哪个平台
        ├── core/rules.py    阈值规则：平台/档位范围、超阈值与达标的样式
        ├── core/table.py    组装表格（网页预览和 Excel 导出共用，保证两边完全一致）
        ├── core/excel.py    导出 xlsx
        └── core/storage.py  模板与个人设置落盘到 data/ 目录

【安全边界（重要）】
    · 服务器不使用、也不读取部署机器上 DSH 配置里的 PerfDog token，
      只认请求头里各人自己的 token（McpClient 用 use_local_config=False 创建）。
    · token 只存在于浏览器 localStorage；服务器不写盘、不打印。
    · 报告缓存按「token 哈希」分桶，A 账号看不到 B 账号的报告。
    · 局域网是 HTTP 明文，仅建议在可信内网使用。
"""
from __future__ import annotations

import argparse
import copy
import datetime as _dt
import json
import os
import socket
import sys
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote

# ---------------------------------------------------------------------------
# 路径处理：区分「源码运行」和「PyInstaller 打包后运行」
# ---------------------------------------------------------------------------
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def resource_dir() -> str:
    """只读资源目录（static/ 等）。

    PyInstaller 单文件模式启动时，会把打包进去的资源解压到临时目录，
    路径放在 sys._MEIPASS 里；此时代码文件所在目录（sys.executable 所在目录）
    里并没有 static/。所以这里要分支处理。
    """
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return HERE


from fastapi import Body, FastAPI, Header, HTTPException, Request  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from requests.exceptions import RequestException  # noqa: E402

from core import accounts as ACC  # noqa: E402
from core import catalog as C  # noqa: E402
from core import mcp_actions as MA  # noqa: E402
from core import mcp_capabilities as MC  # noqa: E402
from core import snapshot as SNAP  # noqa: E402
from core import storage  # noqa: E402
from core import taskbatch  # noqa: E402
from core.cache import RequestCache  # noqa: E402
from core.compare import annotate_cells_by_baseline, baselines_for, compare_rows_by_baseline, row_label  # noqa: E402
from core.excel import export_xlsx  # noqa: E402
from core.univer_excel import export_univer_xlsx  # noqa: E402
from core.fetch import ReportStore, check, make_client, user_id  # noqa: E402
from core.guide import published_pdf  # noqa: E402
from core.parse import PLATFORM_CODES, parse_metadata  # noqa: E402
from core.table import build_table, output_view  # noqa: E402
from perfdog_mcp import McpAuthError, McpError, McpToolError  # noqa: E402

app = FastAPI(title="PerfDog 报告导出", docs_url=None, redoc_url=None)

# 进程级单例：报告缓存（内含按账号分桶 + 1 小时过期）
STORE = ReportStore()
_REQUEST_CACHE = RequestCache()

def cached_call(token: str, tool: str, args=None, ttl: float = 20, force: bool = False):
    args = args or {}
    key = (user_id(token), tool, json.dumps(args, sort_keys=True))
    def load():
        client = make_client(token)
        try:
            return check(client.call(tool, **args), tool)
        finally:
            client.close()
    return _REQUEST_CACHE.get_or_load(key, ttl, load, force=force)


def list_tasks(token: str, ttl: float = 30, force: bool = False):
    """任务列表探针：区分「账号没有任务」和「token 失效」。

    账号在 PerfDog 任务系统没有用户记录时，官方接口返回 success:false、
    message 为「taskUser is empty」，但同一 token 的报告接口完全可用。
    这不是验证失败，视为空任务列表；其余错误（含 token 失效）照常抛出。
    """
    try:
        return cached_call(token, "perfdog_list_tasks", ttl=ttl, force=force)
    except McpToolError as exc:
        if str(exc).strip().lower() == "taskuser is empty":
            return {"tasks": []}
        raise


STATIC = os.path.join(resource_dir(), "static")

# 表格结果缓存：同一账号 + 同一选择 + 同一模板，60 秒内直接复用。
# 只缓存纯计算结果，不缓存 token；键里包含 uid，避免跨账号命中。
_TABLE_CACHE: Dict[str, tuple] = {}
_TABLE_CACHE_LOCK = threading.Lock()
_TABLE_TTL = 60


def _cache_key(uid: str, platform: str, selection: List[Dict[str, Any]],
               template: Dict[str, Any], baseline: Dict[str, Any],
               aliases: Dict[str, Any], connections: Dict[str, Any],
               revisions: List[Any]) -> str:
    raw = json.dumps([platform, selection, template, baseline, aliases, connections, revisions],
                     ensure_ascii=False, sort_keys=True)
    import hashlib
    return uid + "|" + hashlib.sha256(raw.encode("utf-8")).hexdigest()
app.mount("/static", StaticFiles(directory=STATIC), name="static")


# ---------------------------------------------------------------------------
# 统一异常 → HTTP 状态码
#   前端拿到 401 会弹「填写 token」窗口，拿到 400 会直接 toast 出中文原因。
# ---------------------------------------------------------------------------
@app.exception_handler(McpAuthError)
def _auth_err(_req: Request, exc: McpAuthError):
    return JSONResponse(status_code=401, content={"detail": str(exc)})


@app.exception_handler(McpToolError)
def _tool_err(_req: Request, exc: McpToolError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(McpError)
def _mcp_err(_req: Request, exc: McpError):
    return JSONResponse(status_code=502, content={"detail": "PerfDog MCP 调用失败：%s" % exc})


@app.exception_handler(PermissionError)
def _perm_err(_req: Request, exc: PermissionError):
    return JSONResponse(status_code=403, content={"detail": str(exc)})


@app.exception_handler(ValueError)
def _val_err(_req: Request, exc: ValueError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(storage.StorageError)
def _storage_err(_req: Request, exc: storage.StorageError):
    return JSONResponse(status_code=500, content={"detail": str(exc)})


def need_token(token: Optional[str]) -> str:
    """从请求头取 token 并做最基本校验；没有 token 一律 401。"""
    token = (token or "").strip()
    if not token:
        raise HTTPException(status_code=401, detail="请先填写自己的 PerfDog MCP token")
    if len(token) > 200:
        raise HTTPException(status_code=400, detail="token 格式不正确")
    return token


def _multi_accounts(header_value: Optional[str]) -> List[Dict[str, str]]:
    """解析多账号请求头；空表示单账号模式。"""
    if not header_value or not header_value.strip():
        return []
    return ACC.parse_header(header_value)


def _workspace_uid(header_value: Optional[str]) -> str:
    return ACC.workspace_uid(header_value or "")


def _settings_uid(token: str, workspace: Optional[str] = None) -> str:
    """设置/模板/连接标记的归属：有合法工作区就用工作区，否则用个人账号。"""
    ws = _workspace_uid(workspace)
    return ws or user_id(token)


def _ctx(token: Optional[str], accounts_header: Optional[str] = None,
         workspace: Optional[str] = None) -> Dict[str, Any]:
    accounts = _multi_accounts(accounts_header)
    primary = need_token(token)
    if accounts:
        if not any(a["account_id"] == user_id(primary) for a in accounts):
            raise ValueError("主 token 不在账号列表中")
        return {
            "accounts": accounts,
            "multi": True,
            "primary": primary,
            "settings_uid": _settings_uid(primary, workspace),
        }
    return {
        "accounts": [{"account_id": user_id(primary), "alias": "", "token": primary}],
        "multi": False,
        "primary": primary,
        "settings_uid": _settings_uid(primary, workspace),
    }


def _require_selected(ctx: Dict[str, Any], selection: List[Dict[str, Any]]):
    if ctx["multi"]:
        items = [(s["report_id"], s.get("account_id") or ctx["accounts"][0]["account_id"])
                 for s in selection]
        return STORE.require_many(ctx["accounts"], items)
    return STORE.require(ctx["primary"], [s["report_id"] for s in selection])


@app.get("/api/mcp/capabilities")
def mcp_manifest():
    """仅发布内置表单契约，不调用上游，也不暴露运行机上的 MCP 配置。"""
    return JSONResponse({"capabilities": MC.manifest() + list(MA.ACTION_TOOLS.values())})


def _mcp_error_message(error: Exception, token: str, args: Dict[str, Any]) -> str:
    """上游报错可能复述实参；显示可操作的原因，但不回显 Token 或分享密码。"""
    secrets = {token}

    def collect(value, secret=False):
        if isinstance(value, dict):
            for key, item in value.items():
                collect(item, key.lower() in ("password", "pwd", "token"))
        elif isinstance(value, list):
            for item in value:
                collect(item, secret)
        elif secret and isinstance(value, str) and value:
            secrets.add(value)

    for key, value in args.items():
        # 分享报告密码列表可以由表单作为 JSON 文本提交。
        if key == "password_reports" and isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                continue
        collect(value, key in ("password", "pwd"))
    message = str(error)
    for secret in sorted(secrets, key=len, reverse=True):
        message = message.replace(secret, "[已隐藏]")
    return message[:800]


@app.post("/api/mcp/run")
def mcp_run(body: Dict[str, Any] = Body(...), x_perfdog_token: Optional[str] = Header(None),
            x_perfdog_accounts: Optional[str] = Header(None)):
    ctx = _ctx(x_perfdog_token, x_perfdog_accounts)
    operation = body.get("operation")
    args = body.get("arguments", {})
    account_id = body.get("account_id")
    if not isinstance(operation, str) or not isinstance(args, dict):
        raise ValueError("请选择登记的 MCP 操作，参数必须为对象")
    if account_id is not None and not isinstance(account_id, str):
        raise ValueError("无效的账号标识")
    token = ctx["primary"]
    if account_id:
        account = next((a for a in ctx["accounts"] if a["account_id"] == account_id), None)
        if not account:
            raise PermissionError("所选账号不在本次请求的已连接账号列表里")
        token = account["token"]

    def invoke(tool: str, **kwargs):
        # 校验和确认均由操作契约在连接前完成。单次请求独立连接，不缓存密码、统计或链接。
        client = make_client(token, timeout=40)
        try:
            return client.call(tool, **kwargs)
        finally:
            client.close()

    def invoke_with_images(tool: str, arguments: Dict[str, Any], *, include_image_content=False):
        client = make_client(token, timeout=40)
        try:
            return client.call_tool(tool, arguments, include_image_content=include_image_content)
        finally:
            client.close()

    proxy = SimpleNamespace(call=invoke, call_tool=invoke_with_images)
    try:
        if operation in MA.ACTION_TOOLS:
            result = MA.run_action(proxy, operation, args, confirmed=body.get("confirmed") is True)
        else:
            result = MC.run(proxy, operation, args)
    except (McpError, McpToolError) as exc:
        if isinstance(exc, McpAuthError) and token != ctx["primary"]:
            raise PermissionError("所选账号的 Token 不可用，请在「账号」中重新验证") from None
        raise type(exc)(_mcp_error_message(exc, token, args)) from None
    except RequestException:
        raise McpError("连接 PerfDog 超时或网络不可用；创建分享等写操作请先在 PerfDog 核对结果，不要直接重试。") from None
    return JSONResponse({"operation": operation, "result": result}, headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------------------
# 页面
# ---------------------------------------------------------------------------
@app.get("/")
def index():
    """返回单页应用；禁止缓存，避免同事升级后仍用旧的 HTML。"""
    return FileResponse(os.path.join(STATIC, "index.html"), headers={"Cache-Control": "no-cache"})


@app.get("/guide")
def guide():
    """优先打开当前发布的图文 PDF；旧 PDF 或不完整的分发退回文字版 README。"""
    root = Path(resource_dir())
    pdf = published_pdf(root)
    path = pdf or (root / 'README.md')
    if not path.is_file():
        raise HTTPException(status_code=404, detail="分发包缺少使用说明")
    return FileResponse(path, media_type="application/pdf" if pdf else "text/plain",
                        headers={"Content-Disposition": "inline", "Cache-Control": "no-cache",
                                 "X-Content-Type-Options": "nosniff"})


# ---------------------------------------------------------------------------
# 登录：验证 token 是否可用，同时返回个人设置（别名、上次使用的模板）
# ---------------------------------------------------------------------------
def resolve_account_name(token: str, uid: str) -> str:
    """账号显示名：手动设置优先；否则用「本人报告(mine=1)的 creator」作为真实身份。

    不能用任务列表的 creators[0]：团队共享任务的创建者可能是别人，会张冠李戴
    （本人 token 却显示成共享任务作者 zhangyichi）。PerfDog MCP 不直接返回当前
    账号名，但本人上传报告的 creator 就是账号身份。解析一次后缓存；旧版按任务
    创建者写入的名字（无来源标记）会在下次登录时自动纠正。
    """
    settings = storage.get_settings(uid)
    src = settings.get("display_name_src")
    if settings.get("display_name") and src in ("manual", "own_report"):
        return settings["display_name"]
    name = ""
    try:
        proj = cached_call(token, "perfdog_list_projects", ttl=30)
        rid = ""
        for dev in proj.get("devices") or []:
            for case in dev.get("cases") or []:
                if case.get("mine") == 1 and case.get("report_id"):
                    rid = case["report_id"]
                    break
            if rid:
                break
        if rid:
            rd = cached_call(token, "perfdog_get_report_data", {"report_id": rid}, ttl=30)
            name = str(parse_metadata(str(rd.get("data", ""))).get("creator") or "").strip()
    except Exception:
        name = ""
    if not name:
        name = "账号 " + uid[:8]
    storage.save_settings(uid, {"display_name": name, "display_name_src": "own_report"})
    return name


@app.post("/api/login")
def login(x_perfdog_token: Optional[str] = Header(None)):
    token = need_token(x_perfdog_token)
    # 用 perfdog_list_tasks 作为「探针」：token 无效时 MCP 会返回 success:false，
    # 被 core/fetch.check() 转成 McpAuthError → 401 → 前端弹 token 框。
    # 账号没有任务（taskUser is empty）不算失败，见 list_tasks()。
    list_tasks(token, force=True)
    uid = user_id(token)                 # token 的哈希，作为个人数据的目录名
    name = resolve_account_name(token, uid)
    return {"uid": uid, "name": name, "settings": storage.get_settings(uid)}


# ---------------------------------------------------------------------------
# 任务 / 报告搜索（对应前端「按任务选择」标签页）
# ---------------------------------------------------------------------------
@app.get("/api/tasks")
def tasks(x_perfdog_token: Optional[str] = Header(None)):
    token = need_token(x_perfdog_token)
    out = list_tasks(token)
    return {"tasks": [{"task_id": t.get("task_id"), "task_name": t.get("task_name"),
                       "creator": t.get("creator"), "last_update_time": t.get("last_update_time")}
                      for t in out.get("tasks") or []]}


@app.get("/api/cases")
def cases(task_id: int = 0, platform: int = 0, case_name: str = "", devices: str = "",
          project_name: str = "", app_versions: str = "", version_codes: str = "",
          cpu_types: str = "", gpu_types: str = "", os_versions: str = "",
          package_name: str = "", case_type: int = 0,
          page_no: int = 1, page_size: int = 50,
          x_perfdog_token: Optional[str] = Header(None)):
    """按 PerfDog 案例搜索支持的字段过滤；只把非空条件传给 MCP，避免误过滤。"""
    token = need_token(x_perfdog_token)
    args: Dict[str, Any] = {"page_no": max(page_no, 1), "page_size": min(max(page_size, 1), 100)}
    if task_id > 0:
        args["task_id"] = task_id
    if platform > 0:
        args["platform"] = platform
    if case_name.strip():
        args["case_name"] = case_name.strip()
    if devices.strip():
        args["devices"] = devices.strip()
    if project_name.strip():
        args["project_name"] = project_name.strip()
    # 下列字段都是 perfdog_search_cases 真正支持的参数（UI 里的“来源/进程类型”接口没有）
    for key, val in (("app_versions", app_versions), ("version_codes", version_codes),
                     ("cpu_types", cpu_types), ("gpu_types", gpu_types),
                     ("os_versions", os_versions), ("package_name", package_name)):
        if str(val).strip():
            args[key] = str(val).strip()
    if case_type > 0:
        args["case_type"] = case_type

    try:
        out = cached_call(token, "perfdog_search_cases", args, ttl=15)
    except McpToolError as exc:
        if "no case" in str(exc).lower():
            out = {"cases": [], "count": 0}
        else:
            raise

    items = []
    for c in out.get("cases") or []:
        items.append({
            "report_id": c.get("report_id"), "case_name": c.get("case_name"),
            "device": c.get("device_model"),
            # MCP 返回的是数字平台码（1=Android 2=iOS …），这里统一成可读名字
            "platform": PLATFORM_CODES.get(c.get("platform"), str(c.get("platform"))),
            "project": c.get("project_name"), "app_version": c.get("app_version"),
            "report_time": _dt.datetime.fromtimestamp(c["report_time"]).strftime("%Y-%m-%d %H:%M")
            if c.get("report_time") else "",
        })
    return {"cases": items, "count": out.get("count", len(items)),
            "connections": STORE.cached_connections(token, [c["report_id"] for c in items])}


@app.post("/api/cases/connections")
def case_connections(body: Dict[str, Any] = Body(...),
                     x_perfdog_token: Optional[str] = Header(None)):
    """轻量指标清单识别。stream=true 时 NDJSON 逐份返回，不再等整页。"""
    token = need_token(x_perfdog_token)
    raw_ids = body.get("report_ids") or []
    if not isinstance(raw_ids, list):
        raise ValueError("report_ids 必须是数组")
    ids = list(dict.fromkeys(str(r or "").strip() for r in raw_ids
                             if isinstance(r, str) and 0 < len(r.strip()) <= 80))[:100]
    events = STORE.iter_connections(token, ids)
    if body.get("stream") is True:
        # 首条在响应头前读取，失效 token 仍然得到真正的 HTTP 401。
        first = next(events, None)
        def stream():
            try:
                if first:
                    yield json.dumps(first, ensure_ascii=False) + "\n"
                for event in events:
                    yield json.dumps(event, ensure_ascii=False) + "\n"
                yield '{"done":true}\n'
            except McpAuthError:
                yield '{"fatal":401,"error":"PerfDog token 已失效，请重新填写"}\n'
            finally:
                events.close()
        return StreamingResponse(stream(), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
    conns, completed, errors = {}, [], {}
    for event in events:
        rid = event["report_id"]
        if event.get("error"):
            errors[rid] = event["error"]
        else:
            completed.append(rid)
            if event.get("mode"):
                conns[rid] = event["mode"]
    return {"connections": conns, "completed": completed, "errors": errors}


@app.get("/api/case-options")
def case_options(platform: int = 1, task_id: int = 0, project_name: str = "",
                 package_name: str = "", case_type: int = 0,
                 x_perfdog_token: Optional[str] = Header(None)):
    """PerfDog「筛选选项」：应用版本、版本号、CPU、GPU、OS 等下拉，和案例搜索栏对应。"""
    token = need_token(x_perfdog_token)
    args: Dict[str, Any] = {"platform": platform}
    if task_id > 0:
        args["task_id"] = task_id
    if project_name.strip():
        args["project_name"] = project_name.strip()
    if package_name.strip():
        args["package_name"] = package_name.strip()
    if case_type > 0:
        args["case_type"] = case_type
    empty = {"version_names": [], "version_codes": [], "models": [],
             "cpu_types": [], "gpu_types": [], "os_versions": []}
    try:
        out = cached_call(token, "perfdog_get_filter_options", args, ttl=300)
        # PerfDog 在带 task_id 时经常不返回 models（其他字段正常），
        # 但同项目/同平台的全量筛选能返回设备型号；用它补全设备下拉。
        # 只补缺失项，不覆盖任务级结果；两次结果都按 token 缓存。
        if task_id > 0 and not (out.get("models") or []):
            fallback = {k: v for k, v in args.items() if k != "task_id"}
            if fallback:
                try:
                    extra = cached_call(token, "perfdog_get_filter_options", fallback, ttl=300)
                    out = dict(out)
                    for key in empty:
                        if not out.get(key):
                            out[key] = extra.get(key) or []
                except (McpToolError, McpError):
                    pass
    except McpAuthError:
        raise
    except (McpToolError, McpError):
        return empty
    return {k: out.get(k) or [] for k in empty}


# ---------------------------------------------------------------------------
# 解析报告：链接/UUID/caseId → 元数据 + 平台 + 每个 Label 的统计
# ---------------------------------------------------------------------------
@app.post("/api/reports")
def reports(body: Dict[str, Any] = Body(...), x_perfdog_token: Optional[str] = Header(None)):
    token = need_token(x_perfdog_token)
    # 一次最多 300 个，防止误贴几百行把 PerfDog 打爆
    inputs = [str(x) for x in (body.get("inputs") or []) if str(x).strip()][:300]
    if not inputs:
        raise HTTPException(status_code=400, detail="没有可解析的报告链接")
    reps, errors = STORE.load_many(token, inputs, password=str(body.get("password") or ""),
                                   force=bool(body.get("force")))
    # 记录「这台设备属哪个平台」，用于下次在没有报告时也能在档位里看到它
    uid = user_id(token)
    seen = {r.device: r.platform for r in reps if r.device}
    if seen:
        storage.save_settings(uid, {"devices_seen": seen})
    # 单个报告失败不影响其它报告：成功的进 reports，失败的进 errors 由前端标红提示
    return {"reports": [r.summary() for r in reps], "errors": errors}


# ---------------------------------------------------------------------------
# 指标目录：带「所选报告里哪些平台有数据」的可用性标记
# ---------------------------------------------------------------------------
@app.post("/api/catalog")
def catalog(body: Dict[str, Any] = Body(...), x_perfdog_token: Optional[str] = Header(None)):
    token = need_token(x_perfdog_token)
    reps = STORE.require(token, [str(x) for x in body.get("report_ids") or []])
    platform = storage.platform_name(body.get("platform") or (reps[0].platform if reps else "Android"))
    if any(r.platform != platform for r in reps):
        raise ValueError("参数显示设置只能使用同一平台的报告，请切换对应的平台工作区")
    return C.build_catalog(reps, platform)


def _table_ctx(ctx: Dict[str, Any], body: Dict[str, Any]):
    """公共逻辑：按选择的行 + 模板，生成表格数据（网页预览和 Excel 共用）。"""
    selection = []
    for s in (body.get("selection") or []):
        if not isinstance(s, dict) or not s.get("report_id"):
            continue
        labels = s.get("labels")
        if isinstance(labels, str):
            labels = [] if labels == "all" else [labels]
        elif not isinstance(labels, list):
            labels = []
        item = {
            "report_id": str(s["report_id"])[:80],
            "labels": [str(x)[:80] for x in labels][:80],
            "all": bool(s.get("all")),
        }
        if ctx["multi"]:
            item["account_id"] = str(s.get("account_id") or ctx["accounts"][0]["account_id"])[:80]
        selection.append(item)
    # sanitize_template 会过滤掉非法指标/规则，防止前端传脏数据导致导出报错
    reps = _require_selected(ctx, selection)
    platform = storage.platform_name(body.get("platform") or (reps[0].platform if reps else "Android"))
    if any(r.platform != platform for r in reps):
        raise ValueError("不能将 Android、iOS、PC 报告混在一张表中，请切换对应工作区")
    raw_template = body.get("template") or {}
    if raw_template.get("platform") and raw_template["platform"] != platform:
        raise ValueError("模板平台与报告平台不一致")
    template = storage.sanitize_template(raw_template, platform)
    uid = ctx["settings_uid"]
    settings = storage.get_settings(uid)
    aliases = settings.get("aliases") or {}
    all_connections = settings.get("connections") or {}
    # 只把本次选择涉及的报告放进缓存键：给别的报告改标记不应让当前表格缓存失效
    connections = {r.report_id: all_connections[r.report_id]
                   for r in reps if r.report_id in all_connections}
    # 设备基线的先后顺序有含义：同型号选了两条时取第一条，不能当作无序集合缓存。
    primary = body.get("baseline") or None
    devices = body.get("device_baselines")
    key = _cache_key(uid, platform, selection, template, {"primary": primary, "devices": devices}, aliases, connections,
                     [(r.report_id, r.account_id, r.account_alias, r.fetched_at) for r in reps])
    now = time.time()
    with _TABLE_CACHE_LOCK:
        hit = _TABLE_CACHE.get(key)
        cached = hit[1] if hit and now - hit[0] < _TABLE_TTL else None
    # 大表深拷贝放锁外；命中不重新写缓存，不让 TTL 永久续期。
    tbl = copy.deepcopy(cached) if cached is not None else build_table(reps, selection, template, aliases, connections)
    baselines = baselines_for(tbl, primary, devices)
    if cached is None:
        if baselines:
            annotate_cells_by_baseline(tbl, baselines)
        stored = copy.deepcopy(tbl)
        with _TABLE_CACHE_LOCK:
            if len(_TABLE_CACHE) > 120:
                for k, _ in sorted(_TABLE_CACHE.items(), key=lambda kv: kv[1][0])[:40]:
                    _TABLE_CACHE.pop(k, None)
            _TABLE_CACHE[key] = (now, stored)
    return tbl, template, aliases, baselines


def _table(token: str, body: Dict[str, Any]):
    return _table_ctx(_ctx(token), body)


@app.post("/api/table")
def table(body: Dict[str, Any] = Body(...), x_perfdog_token: Optional[str] = Header(None)):
    token = need_token(x_perfdog_token)
    tbl, _tpl, _aliases, _base = _table(token, body)
    return tbl


# ---------------------------------------------------------------------------
# 导出 Excel
# ---------------------------------------------------------------------------
@app.post("/api/multi/table")
def multi_table(body: Dict[str, Any] = Body(...),
                x_perfdog_token: Optional[str] = Header(None),
                x_perfdog_accounts: Optional[str] = Header(None),
                x_perfdog_workspace: Optional[str] = Header(None)):
    ctx = _ctx(x_perfdog_token, x_perfdog_accounts, x_perfdog_workspace)
    tbl, _tpl, _aliases, _base = _table_ctx(ctx, body)
    return tbl


@app.post("/api/multi/export")
def multi_export(body: Dict[str, Any] = Body(...),
                 x_perfdog_token: Optional[str] = Header(None),
                 x_perfdog_accounts: Optional[str] = Header(None),
                 x_perfdog_workspace: Optional[str] = Header(None)):
    ctx = _ctx(x_perfdog_token, x_perfdog_accounts, x_perfdog_workspace)
    return _export_result(ctx, body)


@app.post("/api/multi/catalog")
def multi_catalog(body: Dict[str, Any] = Body(...),
                  x_perfdog_token: Optional[str] = Header(None),
                  x_perfdog_accounts: Optional[str] = Header(None),
                  x_perfdog_workspace: Optional[str] = Header(None)):
    ctx = _ctx(x_perfdog_token, x_perfdog_accounts, x_perfdog_workspace)
    mapping = body.get("report_accounts")
    if not isinstance(mapping, dict):
        mapping = {}
    items = []
    for rid in body.get("report_ids") or []:
        aid = str(mapping.get(str(rid)) or body.get("account_id") or "").strip()
        items.append((str(rid), aid or ctx["accounts"][0]["account_id"]))
    reps = STORE.require_many(ctx["accounts"], items)
    platform = storage.platform_name(body.get("platform") or (reps[0].platform if reps else "Android"))
    if any(r.platform != platform for r in reps):
        raise ValueError("参数显示设置只能使用同一平台的报告，请切换对应的平台工作区")
    return C.build_catalog(reps, platform)


@app.post("/api/multi/reports")
def multi_reports(body: Dict[str, Any] = Body(...),
                  x_perfdog_token: Optional[str] = Header(None),
                  x_perfdog_accounts: Optional[str] = Header(None),
                  x_perfdog_workspace: Optional[str] = Header(None)):
    ctx = _ctx(x_perfdog_token, x_perfdog_accounts, x_perfdog_workspace)
    inputs = [str(x) for x in (body.get("inputs") or []) if str(x).strip()][:300]
    if not inputs:
        raise HTTPException(status_code=400, detail="没有可解析的报告链接")
    wanted = str(body.get("account_id") or "").strip()
    account = next((a for a in ctx["accounts"] if a["account_id"] == wanted), None)
    if wanted and account is None:
        raise ValueError("解析账号不在多账号列表中")
    account = account or ctx["accounts"][0]
    reps, errors = STORE.load_many(account["token"], inputs, password=str(body.get("password") or ""),
                                   force=bool(body.get("force")))
    seen = {r.device: r.platform for r in reps if r.device}
    if seen:
        storage.save_settings(ctx["settings_uid"], {"devices_seen": seen})
    return {"reports": [r.for_account(account["account_id"], account["alias"]).summary() for r in reps],
            "errors": errors,
            "account_id": account["account_id"], "account_alias": account["alias"]}


@app.get("/api/multi/tasks")
def multi_tasks(x_perfdog_token: Optional[str] = Header(None),
                x_perfdog_accounts: Optional[str] = Header(None),
                x_perfdog_workspace: Optional[str] = Header(None)):
    ctx = _ctx(x_perfdog_token, x_perfdog_accounts, x_perfdog_workspace)
    out: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    for account in ctx["accounts"]:
        try:
            data = list_tasks(account["token"])
            for task in data.get("tasks") or []:
                tid = task.get("task_id")
                out.append({
                    "task_id": tid,
                    "task_key": "%s:%s" % (account["account_id"], tid),
                    "task_name": task.get("task_name"),
                    "creator": task.get("creator"),
                    "last_update_time": task.get("last_update_time"),
                    "account_id": account["account_id"],
                    "account_alias": account["alias"],
                })
        except Exception as exc:
            errors.append({"account_id": account["account_id"], "alias": account["alias"],
                           "error": str(exc).replace(account["token"], "***")[:300]})
    return {"tasks": out, "errors": errors, "accounts": ACC.public(ctx["accounts"])}


@app.get("/api/multi/cases")
def multi_cases(task_id: int = 0, task_key: str = "", platform: int = 0, case_name: str = "",
                devices: str = "", project_name: str = "", app_versions: str = "",
                version_codes: str = "", cpu_types: str = "", gpu_types: str = "",
                os_versions: str = "", package_name: str = "", case_type: int = 0,
                page_no: int = 1, page_size: int = 50,
                x_perfdog_token: Optional[str] = Header(None),
                x_perfdog_accounts: Optional[str] = Header(None),
                x_perfdog_workspace: Optional[str] = Header(None)):
    ctx = _ctx(x_perfdog_token, x_perfdog_accounts, x_perfdog_workspace)
    only_account = None
    if task_key.strip():
        parts = task_key.strip().split(":", 1)
        if len(parts) != 2 or not parts[1].isdigit():
            raise ValueError("任务标识不正确")
        only_account = parts[0]
        task_id = int(parts[1])
    args: Dict[str, Any] = {"page_no": max(page_no, 1), "page_size": min(max(page_size, 1), 100)}
    if task_id > 0:
        args["task_id"] = task_id
    if platform > 0:
        args["platform"] = platform
    for key, val in (("case_name", case_name), ("devices", devices), ("project_name", project_name),
                     ("app_versions", app_versions), ("version_codes", version_codes),
                     ("cpu_types", cpu_types), ("gpu_types", gpu_types),
                     ("os_versions", os_versions), ("package_name", package_name)):
        if str(val).strip():
            args[key] = str(val).strip()
    if case_type > 0:
        args["case_type"] = case_type
    merged: List[Dict[str, Any]] = []
    by_rid: Dict[str, Dict[str, Any]] = {}
    counts: Dict[str, int] = {}
    errors: List[Dict[str, str]] = []
    targets = [a for a in ctx["accounts"] if not only_account or a["account_id"] == only_account]
    for account in targets:
        try:
            out = cached_call(account["token"], "perfdog_search_cases", args, ttl=15)
        except McpToolError as exc:
            if "no case" in str(exc).lower():
                out = {"cases": [], "count": 0}
            else:
                errors.append({"account_id": account["account_id"], "alias": account["alias"],
                               "error": str(exc)[:300]})
                continue
        except Exception as exc:
            errors.append({"account_id": account["account_id"], "alias": account["alias"],
                           "error": str(exc).replace(account["token"], "***")[:300]})
            continue
        counts[account["account_id"]] = int(out.get("count") or 0)
        for c in out.get("cases") or []:
            rid = c.get("report_id")
            if not rid:
                continue
            item = {
                "report_id": rid, "case_name": c.get("case_name"),
                "device": c.get("device_model"),
                "platform": PLATFORM_CODES.get(c.get("platform"), str(c.get("platform"))),
                "project": c.get("project_name"), "app_version": c.get("app_version"),
                "report_time": _dt.datetime.fromtimestamp(c["report_time"]).strftime("%Y-%m-%d %H:%M")
                if c.get("report_time") else "",
                "account_id": account["account_id"],
                "account_alias": account["alias"],
                "sources": [{"account_id": account["account_id"], "alias": account["alias"]}],
            }
            if rid in by_rid:
                if account["account_id"] not in [s["account_id"] for s in by_rid[rid]["sources"]]:
                    by_rid[rid]["sources"].append(item["sources"][0])
                continue
            by_rid[rid] = item
            merged.append(item)
    connections: Dict[str, str] = {}
    for account in targets:
        connections.update(STORE.cached_connections(account["token"], [c["report_id"] for c in merged]))
    return {"cases": merged, "count": sum(counts.values()), "counts": counts,
            "connections": connections, "page_no": max(page_no, 1),
            "page_size": min(max(page_size, 1), 100), "errors": errors,
            "accounts": ACC.public(ctx["accounts"])}


@app.post("/api/multi/cases/connections")
def multi_case_connections(body: Dict[str, Any] = Body(...),
                           x_perfdog_token: Optional[str] = Header(None),
                           x_perfdog_accounts: Optional[str] = Header(None),
                           x_perfdog_workspace: Optional[str] = Header(None)):
    """按 (report_id, account_id) 逐条补全列表推断值；列表本身不等待。"""
    ctx = _ctx(x_perfdog_token, x_perfdog_accounts, x_perfdog_workspace)
    raw = body.get("items") or body.get("report_ids") or []
    if not isinstance(raw, list):
        raise ValueError("items 必须是数组")
    by_aid = {a["account_id"]: a for a in ctx["accounts"]}
    groups: Dict[str, List[str]] = {}
    for item in raw[:300]:
        if isinstance(item, dict):
            rid = str(item.get("report_id") or "").strip()
            aid = str(item.get("account_id") or ctx["accounts"][0]["account_id"]).strip()
        else:
            rid, aid = str(item or "").strip(), ctx["accounts"][0]["account_id"]
        if not rid or aid not in by_aid:
            continue
        groups.setdefault(aid, []).append(rid)

    def stream():
        for aid, rids in groups.items():
            try:
                for event in STORE.iter_connections(by_aid[aid]["token"], rids):
                    event["account_id"] = aid
                    yield json.dumps(event, ensure_ascii=False) + "\n"
            except McpAuthError:
                yield '{"fatal":401,"error":"%s 的 token 已失效，请重新填写"}\n' % aid
            except Exception as exc:
                msg = str(exc).replace(by_aid[aid]["token"], "***")[:300]
                yield json.dumps({"account_id": aid, "error": msg}, ensure_ascii=False) + "\n"
        yield '{"done":true}\n'

    if body.get("stream") is True:
        return StreamingResponse(stream(), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
    conns: Dict[str, str] = {}
    errors: Dict[str, str] = {}
    for line in stream():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("report_id") and not ev.get("error"):
            conns[ev["report_id"]] = ev.get("mode") or ""
        elif ev.get("error"):
            errors[ev.get("account_id") or "account"] = ev["error"]
    return {"connections": conns, "errors": errors}


@app.post("/api/multi/stats")
def multi_stats(body: Dict[str, Any] = Body(...),
                x_perfdog_token: Optional[str] = Header(None),
                x_perfdog_accounts: Optional[str] = Header(None),
                x_perfdog_workspace: Optional[str] = Header(None)):
    ctx = _ctx(x_perfdog_token, x_perfdog_accounts, x_perfdog_workspace)
    platform = int(body.get("platform") or 0)
    rows: List[Dict[str, Any]] = []

    def one(account: Dict[str, str]) -> Dict[str, Any]:
        result = {"account_id": account["account_id"], "alias": account["alias"],
                  "tasks": 0, "reports": 0, "error": ""}
        try:
            tasks = list_tasks(account["token"], ttl=60)
            result["tasks"] = len(tasks.get("tasks") or [])
            args: Dict[str, Any] = {"page_no": 1, "page_size": 1}
            if platform > 0:
                args["platform"] = platform
            try:
                cases = cached_call(account["token"], "perfdog_search_cases", args, ttl=60)
                result["reports"] = int(cases.get("count") or 0)
            except McpToolError as exc:
                if "no case" not in str(exc).lower():
                    raise
        except Exception as exc:
            result["error"] = str(exc).replace(account["token"], "***")[:300]
        return result

    with ThreadPoolExecutor(max_workers=min(4, max(1, len(ctx["accounts"])))) as pool:
        rows = list(pool.map(one, ctx["accounts"]))
    return {"accounts": rows, "total_tasks": sum(r["tasks"] for r in rows),
            "total_reports": sum(r["reports"] for r in rows)}


@app.post("/api/multi/workspace")
def multi_workspace(body: Dict[str, Any] = Body(...),
                    x_perfdog_token: Optional[str] = Header(None),
                    x_perfdog_accounts: Optional[str] = Header(None)):
    primary = need_token(x_perfdog_token)
    raw = str(body.get("workspace_id") or "").strip()
    ws = ACC.workspace_uid(raw)
    if not ws:
        raise ValueError("工作区标识不能为空")
    source = user_id(primary)
    if not storage.user_exists(ws):
        storage.copy_user(source, ws)
    return {"workspace_id": raw, "uid": ws, "settings": storage.get_settings(ws)}


@app.post("/api/export")
def export(body: Dict[str, Any] = Body(...), x_perfdog_token: Optional[str] = Header(None)):
    return _export_result(_ctx(x_perfdog_token), body)


def _export_result(ctx: Dict[str, Any], body: Dict[str, Any]) -> StreamingResponse:
    """单账号与多账号都用同一投影规则，让用户确认的行、列、说明页与下载完全一致。"""
    include_auxiliary = body.get("include_auxiliary", True)
    if not isinstance(include_auxiliary, bool):
        raise ValueError("include_auxiliary 必须是布尔值")
    for key in ("row_keys", "column_ids"):
        if key in body and not isinstance(body[key], list):
            raise ValueError("%s 必须是列表，不可为空值" % key)
    if "row_keys" in body and "only_rows" in body:
        raise ValueError("导出不能同时指定 row_keys 和 only_rows")
    full, tpl, aliases, baselines = _table_ctx(ctx, body)
    baseline_name = ("按设备匹配，详见每行基线" if body.get("device_baselines") else
                     row_label(full, next(iter(baselines.values()))) if baselines else "")
    # 先在完整数据中定基线，再裁剪需要交付的行列；翻页、隐藏或换列序都不能改变差值。
    tbl = output_view(full, tpl, body.get("only_rows"), row_keys=body.get("row_keys"), column_ids=body.get("column_ids"))
    if not tbl["rows"]:
        raise HTTPException(status_code=400, detail="没有可导出的数据行")
    title = str(body.get("title") or "PerfDog 性能数据")[:80]
    # include_auxiliary 只控制阈值/档位说明。是否对比由基线决定，框选请求不附基线。
    compare = compare_rows_by_baseline(tbl, baselines, source=full) if baselines else None
    data = export_xlsx(tbl, tpl, aliases, title, compare=compare, baseline_name=baseline_name,
                       include_auxiliary=include_auxiliary)
    # 与前端预览一致：过滤 Windows 非法字符，为扩展名留 5 个字符；中文由 RFC 5987 保留。
    filename = str(body.get("filename") or "")
    stem = "".join(ch for ch in filename if ch not in '\\/:*?"<>|' and ord(ch) >= 32).strip()
    if stem.lower().endswith(".xlsx"):
        stem = stem[:-5]
    stem = stem[:75].rstrip(" .") or "PerfDog_%s" % _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    fname = stem + ".xlsx"
    # 流式返回：先完整生成 bytes（openpyxl 必须一次性写），再分块推给浏览器，
    # 避免大文件在 ASGI 层被整体再拷贝一份。
    return StreamingResponse(
        (data[i:i + 65536] for i in range(0, len(data), 65536)),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename*=UTF-8''%s" % quote(fname),
                 "X-Export-Rows": str(len(tbl["rows"])), "X-Export-Columns": str(len(tbl["columns"]))},
    )


def _univer_export(ctx: Dict[str, Any], body: Dict[str, Any]):
    snapshot = body.get("snapshot")
    if not isinstance(snapshot, dict):
        raise ValueError("请提供有效的 Univer 工作簿")
    for key in ("row_keys", "column_ids"):
        if key not in body or not isinstance(body[key], list):
            raise ValueError("工作簿导出必须携带本次加载的行列标识")
    tbl, tpl, _, _ = _table_ctx(ctx, body)
    tbl = output_view(tbl, tpl, row_keys=body["row_keys"], column_ids=body["column_ids"])
    if not tbl["rows"]:
        raise ValueError("没有原始报告数据可供验证")
    data = export_univer_xlsx(snapshot, tbl)
    fname = "PerfDog_Univer_%s.xlsx" % _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    return StreamingResponse(
        (data[i:i + 65536] for i in range(0, len(data), 65536)),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename*=UTF-8''%s" % quote(fname),
                 "X-Workbook-Sheets": str(len(snapshot["sheetOrder"]))},
    )


@app.post("/api/univer/export")
def univer_export(body: Dict[str, Any] = Body(...), x_perfdog_token: Optional[str] = Header(None),
                  x_perfdog_workspace: Optional[str] = Header(None)):
    return _univer_export(_ctx(x_perfdog_token, workspace=x_perfdog_workspace), body)


@app.post("/api/multi/univer/export")
def multi_univer_export(body: Dict[str, Any] = Body(...), x_perfdog_token: Optional[str] = Header(None),
                        x_perfdog_accounts: Optional[str] = Header(None), x_perfdog_workspace: Optional[str] = Header(None)):
    return _univer_export(_ctx(x_perfdog_token, x_perfdog_accounts, x_perfdog_workspace), body)


# ---------------------------------------------------------------------------
# 任务级批量导出：按任务/筛选条件拉取全部报告 → 一个多工作表 Excel
# ---------------------------------------------------------------------------
_PLATFORM_CODE = {v: k for k, v in PLATFORM_CODES.items()}


@app.post("/api/task-export")
def task_export(body: Dict[str, Any] = Body(...), x_perfdog_token: Optional[str] = Header(None)):
    return _task_export_result(_ctx(x_perfdog_token), body)


def _task_export_confirmation(accounts, owners, succeeded_ids) -> str:
    """确认的是本次范围和缺失项，不是身份凭证。所有报告仍需在请求账号下重新核对。"""
    import hashlib
    scope = [sorted(a["account_id"] for a in accounts),
             sorted((aid, rid, rid in succeeded_ids) for rid, aid in owners.items())]
    raw = json.dumps(scope, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _task_export_result(ctx: Dict[str, Any], body: Dict[str, Any], *, multi_route: bool = False):
    """只在选中的账号下核对每份报告；部分结果要经过显式确认才能生成工作簿。"""
    platform = storage.platform_name(body.get("platform") or "Android")
    code = _PLATFORM_CODE.get(platform, 0)
    filters = body.get("filters")
    if not isinstance(filters, dict):
        filters = {}
    allowed = {k: filters.get(k) for k in taskbatch.CASE_FILTER_KEYS if filters.get(k) not in (None, "", 0)}
    try:
        max_cases = max(1, min(300, int(body.get("max_cases") or 300)))
    except (TypeError, ValueError):
        max_cases = 300
    task_id = int(body.get("task_id") or 0)
    targets = ctx["accounts"]
    task_key = str(body.get("task_key") or "").strip() if multi_route else ""
    if task_key:
        parts = task_key.split(":", 1)
        if len(parts) != 2 or not parts[1].isdigit():
            raise ValueError("任务标识不正确")
        targets = [a for a in targets if a["account_id"] == parts[0]]
        task_id = int(parts[1])

    owners: Dict[str, str] = {}
    reps = []
    failures = []
    try:
        for account in targets:
            cases = taskbatch.list_cases(account["token"], task_id=task_id, platform=code, filters=allowed,
                                         all_pages=body.get("all_pages", True) is not False, max_cases=max_cases)
            # 保留原有跨账号去重和顺序：同一 ID 只尝试首个列出它的账号，不借其它账号的缓存。
            rids = []
            for case in cases:
                rid = str(case.get("report_id") or "").strip()
                if rid and rid not in owners:
                    owners[rid] = account["account_id"]
                    rids.append(rid)
            reasons: Dict[str, str] = {}
            loaded = {r.report_id: r for r in STORE.require(account["token"], rids, failure_reasons=reasons)}
            for rid in rids:
                rep = loaded.get(rid)
                if rep is not None and rep.platform == platform:
                    reps.append(rep.for_account(account["account_id"], account["alias"]) if multi_route else rep)
                    continue
                reason = ("报告实际平台与当前导出平台不符。" if rep is not None else
                          reasons.get(rid, "未取得报告数据，请检查原报告后重试。"))
                # 列表来自上游；异常的 URL、查询串等不能跟着缺失清单进入日志或共享文件。
                display_id = (rid if len(rid) <= 80 and all(c.isascii() and (c.isalnum() or c in "-_") for c in rid)
                              else "无效报告 ID")
                failures.append({"report_id": display_id, "account_id": account["account_id"] if multi_route else "",
                                 "account_alias": account["alias"] if multi_route else "", "reason": reason})
    except McpAuthError:
        raise HTTPException(status_code=401, detail="账号验证失败，请重新验证所选账号后再导出。") from None
    except McpToolError:
        raise HTTPException(status_code=400, detail="无法读取任务报告列表，请检查任务及账号权限。") from None
    except (McpError, RequestException):
        raise HTTPException(status_code=502, detail="无法读取任务报告列表，请检查网络后重试。") from None
    except (TypeError, ValueError):
        raise HTTPException(status_code=502, detail="任务报告列表或报告数据格式异常，无法核对完整性，请稍后重试。") from None

    if not owners:
        raise HTTPException(status_code=400, detail="当前任务/筛选条件下没有报告")
    if failures:
        confirmation = _task_export_confirmation(targets, owners, {r.report_id for r in reps})
        if not reps or body.get("allow_partial") is not True or body.get("confirmation") != confirmation:
            detail = "有报告未能导出，尚未生成文件。"
            if not reps:
                detail = "未成功读取任何报告，尚未生成文件。"
            elif body.get("allow_partial") is True:
                detail = ("报告范围或失败项已变化，请核对最新清单后再确认。" if body.get("confirmation")
                          else "请先核对当前缺失清单，再确认部分导出。")
            return JSONResponse(status_code=409, content={
                "code": "task_export_incomplete", "detail": detail, "confirmation": confirmation,
                "requested": len(owners), "succeeded": len(reps), "failed": len(failures), "failures": failures,
            })
    template = storage.sanitize_template(body.get("template") or {}, platform)
    selections = taskbatch.selections_for(reps, whole=bool(body.get("whole")),
                                          whole_only=bool(body.get("whole_only")))
    settings = storage.get_settings(ctx["settings_uid"])
    title = str(body.get("title") or ("PerfDog %s 任务批量导出" % platform))[:80]
    data = taskbatch.export_task_xlsx(
        reps, selections, template,
        aliases=settings.get("aliases") or {},
        connections=settings.get("connections") or {},
        title=title + ("（部分导出）" if failures else ""),
        split=body.get("split", True) is not False, failures=failures)
    default_name = "%s_%s任务批量导出%s_%s" % (platform, "多账号" if multi_route else "",
                                             "_部分" if failures else "", _dt.datetime.now().strftime("%Y%m%d_%H%M"))
    fname = "".join(ch for ch in (str(body.get("filename") or "").strip()
                                  or default_name)
                    if ch not in '\\/:*?"<>|')[:80]
    if not fname.lower().endswith(".xlsx"):
        fname += ".xlsx"
    return StreamingResponse(
        (data[i:i + 65536] for i in range(0, len(data), 65536)),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename*=UTF-8''%s" % quote(fname),
                 "X-Report-Count": str(len(reps)), "X-Report-Requested": str(len(owners)),
                 "X-Report-Failed": str(len(failures))})


# ---------------------------------------------------------------------------
# 报告集：报告 + Label 选择 + 模板 + 基线 + 表格筛选
# ---------------------------------------------------------------------------
@app.get("/api/report-sets")
def get_report_sets(platform: str = "", x_perfdog_token: Optional[str] = Header(None),
                    x_perfdog_workspace: Optional[str] = Header(None)):
    token = need_token(x_perfdog_token)
    if platform:
        platform = storage.platform_name(platform)
    return {"sets": storage.list_report_sets(_settings_uid(token, x_perfdog_workspace), platform)}


@app.put("/api/report-sets")
def put_report_set(body: Dict[str, Any] = Body(...), x_perfdog_token: Optional[str] = Header(None),
                   x_perfdog_workspace: Optional[str] = Header(None)):
    token = need_token(x_perfdog_token)
    uid = _settings_uid(token, x_perfdog_workspace)
    item = storage.save_report_set(uid, body or {})
    return {"set": item, "sets": storage.list_report_sets(uid, item["platform"])}


@app.delete("/api/report-sets/{sid}")
def del_report_set(sid: str, x_perfdog_token: Optional[str] = Header(None),
                   x_perfdog_workspace: Optional[str] = Header(None)):
    token = need_token(x_perfdog_token)
    uid = _settings_uid(token, x_perfdog_workspace)
    storage.delete_report_set(uid, sid)
    return {"sets": storage.list_report_sets(uid)}


# ---------------------------------------------------------------------------
# 只读分享快照：创建需要 token；查看不需要 token
# ---------------------------------------------------------------------------
_SNAP_ATTEMPTS: Dict[str, List[float]] = {}
_SNAP_ATTEMPT_LOCK = threading.Lock()


def _snapshot_body_ctx(ctx: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    """按当前选择生成表格（与网页预览同一套逻辑），再保存为静态 HTML。"""
    platform = storage.platform_name(body.get("platform") or "Android")
    if not body.get("selection"):
        raise HTTPException(status_code=400, detail="快照没有可用的报告")
    tbl, template, _aliases, _base = _table_ctx(ctx, dict(body, platform=platform))
    tbl = output_view(tbl, template, body.get("only_rows"))
    if not tbl["rows"]:
        raise HTTPException(status_code=400, detail="没有可分享的数据行")
    title = str(body.get("title") or ("PerfDog %s 性能数据" % platform))[:100]
    try:
        return SNAP.create(tbl, template, platform, title,
                           expire_hours=body.get("expire_hours", 24),
                           password=str(body.get("password") or ""))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))


def _snapshot_body(body: Dict[str, Any], token: str) -> Dict[str, Any]:
    return _snapshot_body_ctx(_ctx(token), body)


@app.post("/api/snapshots")
def create_snapshot(body: Dict[str, Any] = Body(...), x_perfdog_token: Optional[str] = Header(None)):
    token = need_token(x_perfdog_token)
    info = _snapshot_body(body, token)
    return {"snapshot": {"id": info["id"], "path": info["path"],
                         "expires": info["expires"], "password": info["password"]}}


@app.post("/api/multi/snapshots")
def multi_snapshot(body: Dict[str, Any] = Body(...),
                   x_perfdog_token: Optional[str] = Header(None),
                   x_perfdog_accounts: Optional[str] = Header(None),
                   x_perfdog_workspace: Optional[str] = Header(None)):
    ctx = _ctx(x_perfdog_token, x_perfdog_accounts, x_perfdog_workspace)
    info = _snapshot_body_ctx(ctx, body)
    return {"snapshot": {"id": info["id"], "path": info["path"],
                         "expires": info["expires"], "password": info["password"]}}


@app.post("/api/multi/task-export")
def multi_task_export(body: Dict[str, Any] = Body(...),
                      x_perfdog_token: Optional[str] = Header(None),
                      x_perfdog_accounts: Optional[str] = Header(None),
                      x_perfdog_workspace: Optional[str] = Header(None)):
    return _task_export_result(_ctx(x_perfdog_token, x_perfdog_accounts, x_perfdog_workspace), body, multi_route=True)


def _snap_headers() -> Dict[str, str]:
    return {
        "Cache-Control": "no-store",
        "X-Robots-Tag": "noindex, nofollow",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                                   "img-src data:; form-action 'self'; base-uri 'none'",
    }


@app.get("/snapshot/{sid}")
def view_snapshot(sid: str, request: Request):
    meta = SNAP.get(sid)
    if not meta:
        return Response("快照不存在或已过期", status_code=404, media_type="text/plain")
    if meta.get("password"):
        cookie = request.cookies.get(SNAP.cookie_name(sid), "")
        if cookie != SNAP.cookie_value(meta):
            return Response(SNAP.render_password_page(meta), media_type="text/html",
                            headers=_snap_headers())
    try:
        with open(meta["file"], "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return Response("快照文件已失效", status_code=410, media_type="text/plain")
    return Response(text, media_type="text/html", headers=_snap_headers())


@app.post("/snapshot/{sid}")
async def unlock_snapshot(sid: str, request: Request):
    meta = SNAP.get(sid)
    if not meta:
        return Response("快照不存在或已过期", status_code=404, media_type="text/plain")
    raw = (await request.body()).decode("utf-8", "ignore")[:2000]
    password = (parse_qs(raw).get("password") or [""])[0]
    ip = (request.client.host if request.client else "") + "|" + sid
    now = time.time()
    with _SNAP_ATTEMPT_LOCK:
        hist = [t for t in _SNAP_ATTEMPTS.get(ip, []) if now - t < 600]
        if len(hist) >= 8:
            return Response(SNAP.render_password_page(meta, "尝试次数过多，请 10 分钟后再试"),
                            status_code=429, media_type="text/html", headers=_snap_headers())
    if not SNAP.verify(meta, password):
        with _SNAP_ATTEMPT_LOCK:
            _SNAP_ATTEMPTS[ip] = hist + [now]
        return Response(SNAP.render_password_page(meta, "密码不正确"),
                        status_code=401, media_type="text/html", headers=_snap_headers())
    with _SNAP_ATTEMPT_LOCK:
        _SNAP_ATTEMPTS.pop(ip, None)
    try:
        with open(meta["file"], "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return Response("快照文件已失效", status_code=410, media_type="text/plain")
    resp = Response(text, media_type="text/html", headers=_snap_headers())
    # 永久链接不等于永久登录；解锁凭据最多保留 24h，且只作用于此快照。
    max_age = (86400 if SNAP.is_permanent(meta) else
               max(1, min(86400, int(meta["expires"] - now))))
    resp.set_cookie(SNAP.cookie_name(sid), SNAP.cookie_value(meta), max_age=max_age,
                    httponly=True, samesite="lax", path="/snapshot/" + sid,
                    secure=request.url.scheme == "https")
    return resp


# ---------------------------------------------------------------------------
# 模板：个人模板 + 团队共享模板
# ---------------------------------------------------------------------------
@app.get("/api/templates")
def get_templates(platform: str = "Android", x_perfdog_token: Optional[str] = Header(None),
                  x_perfdog_workspace: Optional[str] = Header(None)):
    token = need_token(x_perfdog_token)
    return storage.list_templates(_settings_uid(token, x_perfdog_workspace), platform)


@app.put("/api/templates")
def put_template(body: Dict[str, Any] = Body(...), x_perfdog_token: Optional[str] = Header(None),
                 x_perfdog_workspace: Optional[str] = Header(None)):
    token = need_token(x_perfdog_token)
    uid = _settings_uid(token, x_perfdog_workspace)
    owner = storage.get_settings(uid).get("display_name", "")
    platform = storage.platform_name(body.get("platform") or "Android")
    storage.save_template(uid, str(body.get("name") or ""), body.get("template") or {},
                          bool(body.get("shared")), owner, platform)
    return storage.list_templates(uid, platform)


@app.delete("/api/templates")
def del_template(name: str, shared: bool = False, platform: str = "Android",
                 x_perfdog_token: Optional[str] = Header(None),
                 x_perfdog_workspace: Optional[str] = Header(None)):
    token = need_token(x_perfdog_token)
    uid = _settings_uid(token, x_perfdog_workspace)
    storage.delete_template(uid, name, shared, platform)
    return storage.list_templates(uid, platform)


@app.post("/api/template/normalize")
def normalize_template(body: Dict[str, Any] = Body(...), x_perfdog_token: Optional[str] = Header(None)):
    need_token(x_perfdog_token)
    platform = storage.platform_name(body.get("platform") or "Android")
    tpl = body.get("template") or {}
    if tpl.get("platform") and tpl["platform"] != platform:
        raise ValueError("模板平台不一致，请在相应工作区导入")
    return storage.sanitize_template(tpl, platform)


# ---------------------------------------------------------------------------
# 个人设置：机型别名、显示名、上次使用的模板
# ---------------------------------------------------------------------------
@app.get("/api/settings")
def get_settings(x_perfdog_token: Optional[str] = Header(None),
                 x_perfdog_workspace: Optional[str] = Header(None)):
    token = need_token(x_perfdog_token)
    return storage.get_settings(_settings_uid(token, x_perfdog_workspace))


@app.put("/api/settings")
def put_settings(body: Dict[str, Any] = Body(...), x_perfdog_token: Optional[str] = Header(None),
                 x_perfdog_workspace: Optional[str] = Header(None)):
    token = need_token(x_perfdog_token)
    body = dict(body or {})
    # 手动改显示名时标记来源，避免被登录时的自动解析覆盖
    if "display_name" in body:
        body["display_name_src"] = "manual"
    return storage.save_settings(_settings_uid(token, x_perfdog_workspace), body)


@app.put("/api/connections")
def put_connection(body: Dict[str, Any] = Body(...),
                   x_perfdog_token: Optional[str] = Header(None),
                   x_perfdog_workspace: Optional[str] = Header(None)):
    """按报告手动标记有线/无线；人工标记优先于自动推断。"""
    token = need_token(x_perfdog_token)
    conns = storage.set_connection(_settings_uid(token, x_perfdog_workspace),
                                   str(body.get("report_id") or ""),
                                   str(body.get("mode") or ""))
    return {"connections": conns}


# ---------------------------------------------------------------------------
# 启动辅助
# ---------------------------------------------------------------------------
def lan_ip() -> str:
    """取本机在局域网里的 IP（不需要真的发包，connect 一个外网地址即可拿到出口网卡）。"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def pick_port(host: str, port: int) -> int:
    """端口被占用时自动向后找（最多试 20 个），避免同事那边打不开。"""
    for candidate in range(port, port + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((host, candidate))
                return candidate
            except OSError:
                continue
    raise SystemExit("端口 %d-%d 都被占用，请用 --port 指定其它端口" % (port, port + 19))


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:
        pass

    # exe 双击启动时没有命令行参数：默认对局域网开放，方便给同事用；
    # 源码运行默认只监听本机，避免开发时误暴露。
    frozen = getattr(sys, "frozen", False)
    ap = argparse.ArgumentParser(description="PerfDog 报告导出 Web 服务")
    ap.add_argument("--host", default="0.0.0.0" if frozen else "127.0.0.1",
                    help="监听地址；0.0.0.0 表示允许局域网访问")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    args = ap.parse_args()

    import uvicorn

    port = pick_port(args.host, args.port)
    local_url = "http://127.0.0.1:%d" % port
    print("=" * 62)
    print(" PerfDog 报告导出服务已启动")
    print("   本机访问：  %s" % local_url)
    if args.host in ("0.0.0.0", "::"):
        print("   同事访问：  http://%s:%d" % (lan_ip(), port))
        print("   提示：HTTP 明文传输，token 仅限可信内网；首次启动防火墙请允许「专用网络」")
    print("   数据目录：  %s" % storage.data_root())
    print("   关闭窗口即停止服务")
    print("=" * 62)
    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(local_url)).start()
    uvicorn.run(app, host=args.host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
