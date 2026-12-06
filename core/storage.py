# -*- coding: utf-8 -*-
"""模板与个人设置的持久化（JSON 文件，无需数据库）。

【为什么按 uid 分目录】
    每个用户用自己的 PerfDog token 登录，uid = sha256(token) 前 16 位。
    这样不同账号的模板、别名互不干扰，且磁盘上永远不出现 token 明文。

【目录结构】
    data/
      users/<uid>.json     个人模板 + 个人设置（别名、显示名、上次模板）
      shared.json          团队共享模板（谁都能用，只有创建者能改/删）

【写盘策略】
    先写 xxx.tmp 再 os.replace()，避免进程被强杀时留下半截 JSON。
"""
from __future__ import annotations

import copy
import json
import os
import re
import sys
import threading
import time
from typing import Any, Dict, List

from . import catalog as C
from .rules import OPS, STYLE_PRESETS

_lock = threading.RLock()          # 同一进程内串行化读写（FastAPI 多线程）
NAME_RE = re.compile(r"^[^\\/:*?\"<>|]{1,40}$")   # 模板名不能含 Windows 文件名非法字符


def data_root() -> str:
    """返回可写的数据目录。

    优先级：环境变量 PERFDOG_DATA_DIR > exe 同目录下的 data/ > 项目根目录下的 data/。
    打包成 exe 后不能写进 PyInstaller 的临时解压目录（每次启动都不一样、退出即删），
    所以放在 exe 旁边；如果 exe 装在 Program Files 这类只读位置，
    可以用 PERFDOG_DATA_DIR 指到用户目录。
    """
    env = os.environ.get("PERFDOG_DATA_DIR")
    if env:
        return os.path.abspath(env)
    if getattr(sys, "frozen", False):
        return os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "data")
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


BASE = data_root()


def _path_user(uid: str) -> str:
    text = str(uid or "")
    # 工作区使用 ws_ 前缀，允许字母数字/下划线/短横线；个人账号仍只允许十六进制，
    # 两者分开存放，避免 ws_xxx 被清洗后撞到真实账号。
    if text.startswith("ws_"):
        safe = re.sub(r"[^0-9A-Za-z_-]", "", text[3:])[:48]
        return os.path.join(BASE, "users", "ws_%s.json" % safe)
    return os.path.join(BASE, "users", "%s.json" % re.sub(r"[^0-9a-f]", "", uid))


def _path_shared() -> str:
    return os.path.join(BASE, "shared.json")


class StorageError(RuntimeError):
    """配置无法可靠读写，不能将其视为空白配置。"""


def _read(path: str) -> Dict[str, Any]:
    """仅不存在时返回空配置；已有异常文件必须保留。"""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}
    except ValueError as exc:
        raise StorageError("配置文件损坏，未覆盖原文件。请联系管理员检查或恢复配置。") from exc
    except OSError as exc:
        raise StorageError("无法读取配置文件，请检查数据目录权限。") from exc
    if not isinstance(data, dict):
        raise StorageError("配置文件格式异常，未覆盖原文件。请联系管理员检查或恢复配置。")
    return data


def _write(path: str, data: Any) -> None:
    """原子写：先写临时文件，再整体替换。"""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except OSError as exc:
        raise StorageError("无法保存配置文件，请检查数据目录权限和可用磁盘空间。") from exc


def _style(v: Any) -> Any:
    """把样式归一化：预设名保留、对象只留粗体/字色/底色、其它一律回退默认。"""
    if v in (None, "", "default"):
        return "default"
    if isinstance(v, str):
        return v if v in STYLE_PRESETS else "default"
    if isinstance(v, dict):
        return {k: v.get(k) for k in ("bold", "color", "fill") if v.get(k) not in (None, "")}
    return "default"


PLATFORMS = ("Android", "iOS", "Windows", "HarmonyOS", "Switch", "PlayStation", "Xbox")


def platform_name(value: str) -> str:
    """统一工作区平台名称；PC 的存储名使用 PerfDog 的 Windows。"""
    value = "Windows" if value == "PC" else str(value or "")
    if value not in PLATFORMS:
        raise ValueError("请选择 Android、iOS 或 PC 等明确的平台，不能混用模板")
    return value


def sanitize_template(tpl: Dict[str, Any], platform: str = "") -> Dict[str, Any]:
    """清洗前端传来的模板。

    这一步是「防脏数据」的关键：指标 id 必须在目录里、比较符必须支持、
    范围写法必须合法、样式必须是预设或合法的颜色值，否则导出时会 KeyError。
    """
    platform = platform_name(platform or tpl["platform"]) if (platform or tpl.get("platform")) else ""
    if platform:
        tpl = C.template_for_platform(tpl, platform)   # 旧版同义项归一化，跨平台指标去掉
    # 列：只保留目录里存在的 id（GPU Counter 的动态列也通过 metric_def 识别）
    cols = [c for c in (tpl.get("columns") or []) if isinstance(c, str)
            and (c in C.INFO or c in C.VERDICT or C.metric_def(c))]

    rules = []
    for r in tpl.get("rules") or []:
        if not isinstance(r, dict) or r.get("op") not in OPS or not C.metric_def(str(r.get("metric", ""))):
            continue
        scope = str(r.get("scope") or "all")
        # 范围只允许 "all" / "platform:xxx" / "tier:xxx"
        if scope != "all" and not re.match(r"^(platform|tier):.{1,40}$", scope):
            scope = "all"
        rules.append({
            "metric": r["metric"], "scope": scope, "op": r["op"],
            "v1": r.get("v1"), "v2": r.get("v2"),
            "fail_style": _style(r.get("fail_style")),
            "pass_style": _style(r.get("pass_style")),
            "enabled": r.get("enabled", True) is not False,
        })

    # 档位：名字 1-20 字，设备列表去空白
    tiers = []
    for t in tpl.get("tiers") or []:
        if isinstance(t, dict) and str(t.get("name", "")).strip():
            tiers.append({
                "name": str(t["name"]).strip()[:20],
                "devices": [str(d).strip() for d in (t.get("devices") or []) if str(d).strip()],
            })

    styles = tpl.get("styles") or {}

    # 表格体验相关的纯展示字段：列宽、隐藏列、列顺序、行号。
    # 这些字段不影响判定与导出结构，但必须跟着模板一起保存，换台电脑打开还是同一套布局。
    valid_ids = set(cols) | set(C.INFO) | set(C.VERDICT)
    valid_ids.update(c for c in (tpl.get("column_order") or []) if isinstance(c, str))
    widths = {}
    for k, v in (tpl.get("col_widths") or {}).items():
        if not isinstance(k, str) or k not in valid_ids:
            continue
        try:
            px = int(v)
        except (TypeError, ValueError):
            continue
        widths[k] = max(56, min(640, px))
    order = [c for c in (tpl.get("column_order") or [])
             if isinstance(c, str) and (c in C.INFO or c in C.VERDICT or C.metric_def(c))]
    hidden = [c for c in (tpl.get("hidden_columns") or [])
              if isinstance(c, str) and (c in C.INFO or c in C.VERDICT or C.metric_def(c))]
    # P0 数字格式：只允许真实数字指标，小数位 0-4；百分号仅限 % 单位，
    # 避免把 FPS/帧耗时错标成百分比。
    formats = {}
    raw_formats = tpl.get("formats")
    for cid, fm in (raw_formats.items() if isinstance(raw_formats, dict) else ()):
        if not isinstance(cid, str) or not isinstance(fm, dict):
            continue
        m = C.metric_def(cid)
        if not m:
            continue
        dec = fm.get("decimals")
        if dec is not None:
            try:
                dec = int(dec)
            except (TypeError, ValueError):
                continue
            if dec < 0 or dec > 4:
                continue
        thousands = fm.get("thousands") is True
        unit = str(m.get("unit") or "")
        percent_ok = "%" in unit or "[%]" in str(m.get("label") or "")
        percent = fm.get("percent") is True and percent_ok
        if dec is not None or thousands or percent:
            formats[cid] = {"decimals": dec, "thousands": thousands, "percent": percent}
    wrap_text = tpl.get("wrap_text") is True
    row_height = tpl.get("row_height", "auto")
    if row_height != "auto":
        try:
            row_height = int(row_height)
        except (TypeError, ValueError):
            row_height = "auto"
        if row_height != "auto":
            row_height = max(20, min(120, row_height))
    raw_print = tpl.get("print")
    if not isinstance(raw_print, dict):
        raw_print = {}
    print_cfg = {
        "orientation": "portrait" if raw_print.get("orientation") == "portrait" else "landscape",
        "fit_width": raw_print.get("fit_width") is not False,
        "repeat_header": raw_print.get("repeat_header") is not False,
        "margin": "narrow" if raw_print.get("margin") == "narrow" else "normal",
        "footer": raw_print.get("footer") is not False,
    }
    # 单元格级样式：key = 行标识|列 id。行标识含账号/报告/Label，不能使用行下标。
    # 只保留白名单样式和合法颜色，避免模板里塞任意 CSS。
    cell_styles = {}
    raw_cell_styles = tpl.get("cell_styles")
    for key, st in (raw_cell_styles.items() if isinstance(raw_cell_styles, dict) else ()):
        if not isinstance(key, str) or len(key) > 300 or not isinstance(st, dict):
            continue
        if "|" not in key:
            continue
        _, col_id = key.rsplit("|", 1)
        if col_id not in valid_ids:
            continue
        clean = {}
        if st.get("bold") is True:
            clean["bold"] = True
        if st.get("italic") is True:
            clean["italic"] = True
        raw_size = st.get("size")
        if raw_size is not None and raw_size != "":
            try:
                size = int(raw_size)
            except (TypeError, ValueError):
                size = 0
            if 8 <= size <= 32:
                clean["size"] = size
        for field in ("color", "fill"):
            val = str(st.get(field) or "")
            if re.match(r"^#[0-9A-Fa-f]{6}$", val):
                clean[field] = val.upper()
        if clean:
            cell_styles[key] = clean
        if len(cell_styles) >= 2000:
            break
    return {
        # 一列都没有时回退到默认列，避免导出空表
        "platform": platform,
        "columns": list(dict.fromkeys(cols)) or (C.default_columns_for(platform) if platform else list(C.DEFAULT_COLUMNS)),
        "rules": rules,
        "tiers": tiers,
        "styles": {"fail": _style(styles.get("fail", "red_bold")),
                   "pass": _style(styles.get("pass", "none"))},
        "col_widths": widths,
        "column_order": list(dict.fromkeys(order))[:400],
        "hidden_columns": list(dict.fromkeys(hidden))[:200],
        "show_row_no": tpl.get("show_row_no", True) is not False,
        "formats": formats,
        "wrap_text": wrap_text,
        "row_height": row_height,
        "print": print_cfg,
        "cell_styles": cell_styles,
    }


def load_user(uid: str) -> Dict[str, Any]:
    """读个人数据文件，并补齐缺省字段。"""
    with _lock:
        data = _read(_path_user(uid))
    for key in ("templates", "settings", "templates_by_platform"):
        if key in data and not isinstance(data[key], dict):
            raise StorageError("个人配置格式异常，未覆盖原文件。请联系管理员检查或恢复配置。")
    data.setdefault("templates", {})
    data.setdefault("settings", {})
    data["settings"].setdefault("aliases", {})
    if not isinstance(data["settings"].get("connections"), dict):
        data["settings"]["connections"] = {}
    return data


def save_user(uid: str, data: Dict[str, Any]) -> None:
    with _lock:
        _write(_path_user(uid), data)


def user_exists(uid: str) -> bool:
    return os.path.isfile(_path_user(uid))


def copy_user(source_uid: str, target_uid: str) -> Dict[str, Any]:
    """把主账号的个人配置复制成工作区配置；不复制任何 token（文件里本来就没有）。"""
    data = copy.deepcopy(load_user(source_uid))
    with _lock:
        if not os.path.isfile(_path_user(target_uid)):
            _write(_path_user(target_uid), data)
    return load_user(target_uid)


def _platform_bucket(data: Dict[str, Any], platform: str, shared: bool = False) -> Dict[str, Any]:
    """每个平台独立命名空间；旧模板第一次使用时生成该平台的兼容副本。

    旧 templates / shared 顶层记录不删除、不覆盖。Android 与 iOS 可以有同名模板，
    修改或删除其中一份不会影响另一平台；旧团队模板副本仍保留创建者权限。
    """
    spaces = data.setdefault("templates_by_platform", {})
    if not isinstance(spaces, dict) or (platform in spaces and not isinstance(spaces[platform], dict)):
        raise StorageError("模板配置格式异常，未覆盖原文件。请联系管理员检查或恢复配置。")
    if platform not in spaces:
        legacy = data if shared else data.get("templates", {})
        bucket = {}
        for name, tpl in list(legacy.items()):
            if name == "templates_by_platform" or not isinstance(tpl, dict) or "columns" not in tpl:
                continue
            if tpl.get("platform") and tpl["platform"] != platform:
                continue
            clean = sanitize_template(tpl, platform)
            for key in ("owner", "owner_name", "updated_at"):
                if key in tpl:
                    clean[key] = tpl[key]
            clean["migrated"] = True
            bucket[name] = clean
        spaces[platform] = bucket
    return spaces[platform]


def list_templates(uid: str, platform: str = "Android") -> Dict[str, Any]:
    """只返回当前工作区的个人/团队模板，旧模板以平台兼容副本显示。"""
    platform = platform_name(platform)
    with _lock:
        user = load_user(uid)
        shared = _read(_path_shared())
        personal_bucket = _platform_bucket(user, platform)
        team_bucket = _platform_bucket(shared, platform, True)
        # 兼容副本只在保存或删除时持久化；读取不写盘。
        personal = [dict(t, name=n, shared=False, mine=True) for n, t in sorted(personal_bucket.items())]
        team = [dict(t, name=n, shared=True, mine=(t.get("owner") == uid)) for n, t in sorted(team_bucket.items())]
    for t in team:
        t.pop("owner", None)
    return {"platform": platform, "personal": personal, "shared": team}


def save_template(uid: str, name: str, tpl: Dict[str, Any], shared: bool,
                  owner_name: str = "", platform: str = "Android") -> None:
    """同名只覆盖当前平台；禁止将已标为另一个平台的模板直接保存过来。"""
    platform = platform_name(platform)
    if tpl.get("platform") and tpl["platform"] != platform:
        raise ValueError("模板属于 %s，不能保存到 %s 工作区" % (tpl["platform"], platform))
    name = (name or "").strip()
    if not NAME_RE.match(name):
        raise ValueError("模板名不合法（1-40 字，不能包含文件名非法字符）")
    clean = sanitize_template(tpl, platform)
    clean["updated_at"] = int(time.time())
    with _lock:
        data = _read(_path_shared()) if shared else load_user(uid)
        bucket = _platform_bucket(data, platform, shared)
        old = bucket.get(name)
        if shared and old and old.get("owner") != uid:
            raise PermissionError("只能修改自己创建的团队模板，请另存为新名字")
        if shared:
            clean["owner"] = uid
            clean["owner_name"] = owner_name
        bucket[name] = clean
        if shared:
            _write(_path_shared(), data)
        else:
            save_user(uid, data)


def delete_template(uid: str, name: str, shared: bool, platform: str = "Android") -> None:
    platform = platform_name(platform)
    with _lock:
        data = _read(_path_shared()) if shared else load_user(uid)
        bucket = _platform_bucket(data, platform, shared)
        old = bucket.get(name)
        if shared and old and old.get("owner") != uid:
            raise PermissionError("只能删除自己创建的团队模板")
        bucket.pop(name, None)
        if shared:
            _write(_path_shared(), data)
        else:
            save_user(uid, data)


CONNECTION_MODES = ("wired", "wireless")
CONNECTIONS_MAX = 1000


def set_connection(uid: str, report_id: str, mode: str) -> Dict[str, str]:
    """手动标记一份报告的连接方式；mode 为空表示清除标记。

    PerfDog MCP 没有返回有线/无线字段；人工标记优先，
    未标记才用 fetch.ReportData.detected_connection() 临时推断；推断不写回。
    """
    rid = str(report_id or "").strip()
    if not rid or len(rid) > 80:
        raise ValueError("report_id 不合法")
    mode = str(mode or "").strip().lower()
    if mode in ("", "none", "unset"):
        mode = ""
    if mode and mode not in CONNECTION_MODES:
        raise ValueError("连接方式只能是 wired、wireless 或空")
    with _lock:
        user = load_user(uid)
        cur = user["settings"]
        raw = cur.get("connections")
        conns = raw if isinstance(raw, dict) else {}
        # 顺手清掉旧版/脏数据，避免导出时出现未知值
        clean = {str(k)[:80]: v for k, v in conns.items() if v in CONNECTION_MODES}
        if mode:
            clean[rid] = mode
        else:
            clean.pop(rid, None)
        while len(clean) > CONNECTIONS_MAX:
            clean.pop(next(iter(clean)))
        cur["connections"] = clean
        save_user(uid, user)
        return dict(clean)


def get_settings(uid: str) -> Dict[str, Any]:
    return load_user(uid)["settings"]


def save_settings(uid: str, settings: Dict[str, Any]) -> Dict[str, Any]:
    """局部更新整体持锁；并发保存两个平台的上次模板不会相互覆盖。"""
    with _lock:
        return _save_settings_locked(uid, settings)


def _save_settings_locked(uid: str, settings: Dict[str, Any]) -> Dict[str, Any]:
    user = load_user(uid)
    cur = user["settings"]

    # 机型别名：{"2509FPN0BC": "小米17ProMax"}
    if isinstance(settings.get("aliases"), dict):
        cur["aliases"] = {str(k)[:60]: str(v)[:60] for k, v in settings["aliases"].items()
                          if str(v).strip()}

    for key in ("display_name", "display_name_src", "last_template"):
        if key in settings:
            cur[key] = str(settings[key] or "")[:60]
    if isinstance(settings.get("last_template_shared"), bool):
        cur["last_template_shared"] = settings["last_template_shared"]

    # 见过的设备：用于「档位与设备」里展示历史机型（最多存 500 个）
    if isinstance(settings.get("devices_seen"), dict):
        seen = cur.setdefault("devices_seen", {})
        for k, v in list(settings["devices_seen"].items())[:500]:
            seen[str(k)[:60]] = str(v)[:20]

    # 上次的任务 / 平台筛选：下次打开自动恢复
    if isinstance(settings.get("case_filters"), dict):
        cf = settings["case_filters"]
        try:
            cur["case_filters"] = {
                "task_id": int(cf.get("task_id") or 0),
                "platform": int(cf.get("platform") or 0),
            }
        except (TypeError, ValueError):
            pass

    # 收藏的任务 / 项目（最多各 30 个）
    if isinstance(settings.get("favorites"), dict):
        fav = settings["favorites"]
        tasks = []
        for t in (fav.get("tasks") or [])[:30]:
            if isinstance(t, dict) and t.get("task_id"):
                try:
                    tasks.append({"task_id": int(t["task_id"]),
                                  "task_name": str(t.get("task_name") or "")[:60]})
                except (TypeError, ValueError):
                    continue
        projects = [str(p)[:60] for p in (fav.get("projects") or [])[:30] if str(p).strip()]
        cur["favorites"] = {"tasks": tasks, "projects": projects}

    # 平台独立的「上次模板」。局部合并，Android 更新不会清空 iOS 的选择。
    if settings.get("active_platform") in PLATFORMS:
        cur["active_platform"] = settings["active_platform"]
    if isinstance(settings.get("last_templates"), dict):
        saved = cur.setdefault("last_templates", {})
        for platform, key in settings["last_templates"].items():
            if platform in PLATFORMS:
                saved[platform] = str(key or "")[:90]
    save_user(uid, user)
    return cur


# ---------------------------------------------------------------------------
# 报告集：把「报告 + Label 选择 + 模板 + 基线 + 表格筛选」存成一个可一键恢复的快照
# ---------------------------------------------------------------------------
REPORT_SET_MAX = 50


def _report_ids(ids: Any) -> List[str]:
    out = []
    for x in ids or []:
        s = str(x or "").strip()
        if s and s not in out:
            out.append(s[:80])
        if len(out) >= 300:
            break
    return out


def list_report_sets(uid: str, platform: str = "") -> List[Dict[str, Any]]:
    with _lock:
        data = load_user(uid)
    sets = data.get("report_sets") or []
    if platform:
        sets = [s for s in sets if s.get("platform") == platform]
    return sorted(sets, key=lambda s: s.get("updated_at", 0), reverse=True)


def _account_id(value: Any) -> str:
    """仅允许保存 user_id() 生成的公开账号标识，不保存账号原始数据。"""
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{16}", value) else ""


def save_report_set(uid: str, item: Dict[str, Any]) -> Dict[str, Any]:
    """新增/更新一个报告集；id 由前端生成，服务端只做清洗与上限保护。"""
    name = str(item.get("name") or "").strip()
    if not name or len(name) > 40:
        raise ValueError("报告集名称需要 1-40 个字符")
    platform = platform_name(item.get("platform") or "Android")
    sid = re.sub(r"[^0-9A-Za-z_-]", "", str(item.get("id") or ""))[:40] or ("rs_" + str(int(time.time() * 1000)))
    report_ids = _report_ids(item.get("report_ids"))
    raw_accounts = item.get("report_accounts")
    report_accounts = {}
    if isinstance(raw_accounts, dict):
        for rid in report_ids:
            aid = _account_id(raw_accounts.get(rid))
            if aid:
                report_accounts[rid] = aid
    clean = {
        "id": sid,
        "name": name,
        "platform": platform,
        "report_ids": report_ids,
        "report_accounts": report_accounts,
        "selection": [],
        "template": sanitize_template(item.get("template") or {}, platform),
        # 新格式是「账号|报告|场景」；保留旧主基线的「报告|场景」以便恢复时迁移。
        "baseline": (str(item.get("baseline") or "")[:180]),
        "device_baseline_keys": [],
        "filters": {},
        "updated_at": int(time.time()),
    }
    for s in item.get("selection") or []:
        if not isinstance(s, dict) or not s.get("report_id"):
            continue
        labels = s.get("labels")
        if isinstance(labels, str):
            labels = [] if labels == "all" else [labels]
        elif not isinstance(labels, list):
            labels = []
        selection_item = {
            "report_id": str(s["report_id"])[:80],
            "labels": [str(x)[:80] for x in labels][:80],
            "all": bool(s.get("all")),
        }
        aid = _account_id(s.get("account_id"))
        if aid:
            selection_item["account_id"] = aid
        clean["selection"].append(selection_item)
        if len(clean["selection"]) >= 300:
            break
    device_keys = item.get("device_baseline_keys", [])
    if not isinstance(device_keys, list) or len(device_keys) > 300:
        raise ValueError("报告集最多支持 300 个设备基线")
    valid_reports = set(report_ids)
    seen = set()
    for key in device_keys:
        parts = key.split("|", 2) if isinstance(key, str) else []
        if (len(parts) != 3 or len(key) > 180 or parts[1] not in valid_reports
                or not parts[2] or (parts[0] and not _account_id(parts[0]))):
            raise ValueError("报告集中的设备基线行标识无效")
        if key not in seen:
            clean["device_baseline_keys"].append(key)
            seen.add(key)
    f = item.get("filters")
    if not isinstance(f, dict):
        f = {}
    # 只保存表格视图状态，避免把任意用户 JSON 原样落盘
    clean["filters"] = {
        "tableSearch": str(f.get("tableSearch") or "")[:120],
        "onlyFail": bool(f.get("onlyFail")),
        "colFilters": f.get("colFilters") if isinstance(f.get("colFilters"), dict) else {},
        "sorts": [x for x in (f.get("sorts") or []) if isinstance(x, dict)][:5],
        "hidden_columns": [str(x)[:80] for x in (f.get("hidden_columns") or [])][:200],
        "col_widths": f.get("col_widths") if isinstance(f.get("col_widths"), dict) else {},
        "show_row_no": f.get("show_row_no", True) is not False,
        "freezeCol": f.get("freezeCol", -1),
    }
    with _lock:
        data = load_user(uid)
        sets = data.setdefault("report_sets", [])
        old = next((s for s in sets if s.get("id") == sid), None)
        if old:
            clean["created_at"] = old.get("created_at", clean["updated_at"])
            sets[sets.index(old)] = clean
        else:
            if len(sets) >= REPORT_SET_MAX:
                raise ValueError("报告集最多保存 %d 个，请先删除不用的" % REPORT_SET_MAX)
            clean["created_at"] = clean["updated_at"]
            sets.append(clean)
        data["report_sets"] = sets
        save_user(uid, data)
    return clean


def delete_report_set(uid: str, sid: str) -> None:
    with _lock:
        data = load_user(uid)
        sets = data.get("report_sets") or []
        data["report_sets"] = [s for s in sets if s.get("id") != sid]
        save_user(uid, data)
