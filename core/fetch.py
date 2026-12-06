# -*- coding: utf-8 -*-
"""按用户 token 抓取报告数据，并做「按账号隔离」的内存缓存。

【一个报告要调 3 次 MCP】
    1. perfdog_get_report_data(metrics="fps")
         只为了拿元数据：case_name / device / platform / os_version / app_version …
         传 metrics="fps" 是为了让返回体尽量小（不传会返回全部指标的统计，很大）。
    2. perfdog_list_labels(include_statistics=True)
         每个 Label 的完整统计（这就是表格每一行的数据来源）。
    3. perfdog_list_labels(label="All")
         PerfDog 的「整场」汇总，用于「整场(All)」行。
    三次调用互不依赖，但同一报告内顺序执行即可（耗时主要在网络往返）。

【并发】
    多个报告之间用线程池并发（默认 6 路），每个线程独立创建 McpClient，
    因为 McpClient 内部持有 requests.Session，不是线程安全的。

【缓存】
    缓存键 = (token 的哈希, report_id)。之所以要带 token 哈希：
    不同账号对同一份报告的权限/可见性可能不同，绝不能串用别人的数据。
    缓存有效期 1 小时，每个用户最多留 800 份，超了淘汰最旧的。
"""
from __future__ import annotations

import copy
import datetime as _dt
import hashlib
import json
import re
import threading
import time
import requests
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from .cache import BatchClients, SingleFlight
from typing import Any, Dict, Iterable, List, Optional, Tuple

from perfdog_mcp import McpAuthError, McpClient, McpError, McpToolError

from .parse import (UUID_RE, extract_ref, extract_password, normalize_platform,
                    parse_label_stats, parse_metadata, to_number)

CACHE_TTL = 3600.0
MAX_WORKERS = 6


def user_id(token: str) -> str:
    """token → 匿名用户标识（磁盘目录名、缓存分桶键）。

    只存哈希、不存明文：即使有人拿到 data/ 目录，也反推不出 token。
    """
    return hashlib.sha256(("perfdog:" + token).encode("utf-8")).hexdigest()[:16]


def make_client(token: Optional[str], use_local_config: bool = False,
                timeout: float = 180.0) -> McpClient:
    """创建并完成 MCP 握手（initialize）的客户端。

    Web 模式必须传 use_local_config=False：否则会读到部署机器上 DSH 里配置的 token，
    变成「谁登录都用同一个账号」，属于越权。
    只有命令行模式才允许 True，方便本机直接复用已配好的连接。
    """
    client = McpClient(token=token or None, use_local_config=use_local_config, timeout=timeout)
    try:
        client.initialize()
        return client
    except Exception:
        client.close()
        raise


def check(out: Any, tool: str) -> Dict[str, Any]:
    """统一检查 MCP 返回体，并把「token 失效」单独识别出来。

    PerfDog 的坑：token 失效时 HTTP 仍是 200，只是 body 里 success=false、
    message 为 "mcp token invalid"。这里转成 McpAuthError，上层再变 401，
    前端就会弹「重新填 token」。
    """
    if isinstance(out, dict) and out.get("success") is False:
        # 官方接口有时把原因放在 error 字段（如 need password / mcp token invalid），
        # 三个键都读，避免丢失真实原因，也避免影响 token 失效的分类。
        msg = str(out.get("message") or out.get("msg") or out.get("error")
                  or ("%s 返回失败" % tool))
        low = msg.lower()
        if "token" in low and any(w in low for w in ("invalid", "未配置", "过期", "expire", "无效")):
            raise McpAuthError("PerfDog token 无效或已过期：%s" % msg)
        raise McpToolError(msg)
    return out if isinstance(out, dict) else {"data": out}


def gpu_display_text(gpus: List[str]) -> str:
    """显卡型号去重显示：完全相同的多卡合并成「型号 ×N」，不同卡用 / 连接。"""
    if not gpus:
        return ""
    uniq = list(dict.fromkeys(gpus))
    if len(uniq) == 1:
        return uniq[0] + (" ×%d" % len(gpus) if len(gpus) > 1 else "")
    return " / ".join(uniq)


class ReportData:
    """一份报告在内存里的完整形态。"""

    def __init__(self, report_id: str, source: str = "") -> None:
        self.report_id = report_id
        self.source = source
        # 多账号请求时由 require_many 写入；单账号保持空，不影响旧字段。
        self.account_id = ""
        self.account_alias = ""
        self.meta: Dict[str, Any] = {}
        self.platform = "未知"
        self.labels: List[Dict[str, Any]] = []
        self.all_stats: Dict[str, Any] = {}
        # 报告声明「采集了哪些指标」（不同平台 / USB 或无线采集时这份清单不同）
        self.declared: List[str] = []
        self.password = ""
        # 按需补抓的整场统计（线程 CPU、CPU 核心、iOS 能耗等不在 label 统计里的指标）
        self.extra_stats: Dict[str, Any] = {}
        self.fetched_at = time.time()

    def for_account(self, account_id: str, alias: str) -> ReportData:
        """为本次请求附加账号标签；统计数据只读共享，不复制大对象。"""
        view = copy.copy(self)
        view.account_id = account_id
        view.account_alias = alias
        return view

    # 统计源：整场 + 每个 label（判断「有没有数据」时要把所有层都看一遍）
    def all_stat_dicts(self):
        if self.all_stats:
            yield self.all_stats
        for lab in self.labels:
            if lab["stats"]:
                yield lab["stats"]

    @property
    def device(self) -> str:
        return self.meta.get("device", "") or ""

    @property
    def device_details(self) -> Dict[str, Any]:
        details = self.meta.get("device_details")
        return details if isinstance(details, dict) else {}

    def windows_hardware(self) -> Tuple[List[str], str]:
        """Windows 报告的真实硬件：(显卡型号列表, 机器名)。

        PerfDog MCP 顶层 `device` 对 PC 只返回占位的 "Windows"，真实硬件在
        device_details 里（GPU0 Type / GPU1 Type …、Device Name）。这里按卡序
        收集显卡型号，缺失时退回顶层 `gpu`（逗号分隔）；机器名取 Device Name。
        """
        dd = self.device_details
        gpus: List[str] = []
        i = 0
        while ("GPU%d Type" % i) in dd:
            t = str(dd.get("GPU%d Type" % i) or "").strip()
            if t:
                gpus.append(t)
            i += 1
        if not gpus:
            gpus = [x.strip() for x in str(self.meta.get("gpu") or "").split(",") if x.strip()]
        name = str(dd.get("Device Name") or "").strip()
        return gpus, name

    @property
    def serial(self) -> str:
        """报告记录的设备序列号/设备 ID；不是当前电脑的实时 adb 查询。

        PerfDog 顶层 `device_id` 与 `device_details.SerialNum` 通常一致；
        优先顶层，缺失时用明细里的值。两者都没有就返回空，由表格显示「—」。
        """
        return str(self.meta.get("device_id") or self.device_details.get("SerialNum") or "").strip()

    def detected_connection(self) -> str:
        """按报告声明的 Battery 功耗指标给出「临时推断」；不是原始连接字段。

        PerfDog MCP 的 metadata、device_details、statistic_setting 和 Case 搜索
        都没有 USB/WiFi/有线/无线字段，无法拿到可靠连接类型。临时规则（2026-12-05
        修正）：iOS/Android 有线采集时设备在充电，采不到 Battery 功耗（功率/电流/
        电压），只有无线能采到；所以移动端报告声明了这些功耗指标就推断为无线，
        没有则推断为有线。注意电池温度（BTemp）、电量（BatteryLevel）和 iOS
        Energy 有线也能采，不能当作无线依据。推断仍不是权威值，界面必须标
        「（推断）」，并允许个人设置里的人工标记覆盖；非移动端一律不推断。
        """
        if self.platform not in ("Android", "iOS", "HarmonyOS"):
            return ""
        names = {str(x).strip().lower() for x in (self.declared or []) if str(x).strip()}
        has_power = any(self._is_power_metric(name) for name in names)
        return "wireless" if has_power else "wired"

    @staticmethod
    def _is_power_metric(name: str) -> bool:
        """只认「必须无线才能采」的 Battery 功耗指标。

        命中：power（battery_power_avg/sum、frame_power、power_watt 等）、
        电池电流/电压（battery_current_avg、battery_voltage_avg）。
        排除：电池温度（battery_temp_avg/temp_battery）、电量（battery_level_avg），
        这些有线也能采到；iOS Energy（cpu_energy 等）不含上述关键词，天然不命中。
        """
        if "temp" in name or "level" in name:
            return False
        return "power" in name or ("battery" in name and ("current" in name or "voltage" in name))

    def summary(self) -> Dict[str, Any]:
        m = self.meta
        auto_connection = self.detected_connection()
        # PC 顶层 device 只是 "Windows" 占位：卡片设备名改用真实机器名/显卡
        device_disp = self.device
        if self.platform == "Windows":
            gpus, name = self.windows_hardware()
            device_disp = name or gpu_display_text(gpus) or self.device
        return {
            "report_id": self.report_id,
            "source": self.source,
            "case_name": m.get("case_name", ""),
            "platform": self.platform,
            "device": device_disp,
            "os": m.get("os_version", ""),
            "app": m.get("app_name", ""),
            "app_version": m.get("app_version", ""),
            "version_code": m.get("app_sub_version", ""),
            "duration": to_number(m.get("duration_sec")),
            "test_time": fmt_ts(m.get("test_start_time")),
            "creator": m.get("creator", ""),
            "labels": [{k: lab[k] for k in ("id", "name", "start", "end", "duration")}
                       for lab in self.labels],
            "has_all": bool(self.all_stats),
            "connection": auto_connection,
            "connection_auto": bool(auto_connection),
            "account_id": self.account_id,
            "account_alias": self.account_alias,
        }


def fmt_ts(ts: Any) -> str:
    try:
        return _dt.datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OSError):
        return ""


def resolve_cid(client: McpClient, cid: str, password: str = "") -> str:
    """历史数字 caseId → 对外 report UUID。

    PerfDog 老报告只有数字 id（如 4802227），分享链接里也可能带的是它。
    返回体不一定是标准 JSON 结构，所以直接在最外层文本里正则找 UUID，最稳。
    """
    out = check(client.call("perfdog_resolve_report_id", cid=int(cid), password=password or None),
                "perfdog_resolve_report_id")
    m = UUID_RE.search(json.dumps(out, ensure_ascii=False))
    if not m:
        raise McpToolError("caseId %s 未能换码为 report_id" % cid)
    return m.group(0).lower()


def fetch_metadata(client: McpClient, report_id: str, source: str = "",
                   password: str = "") -> ReportData:
    """只取指标清单与元数据；采集方式识别不需要任何 Label/整场统计。"""
    rep = ReportData(report_id, source)
    rep.password = password or ""
    data = check(client.call("perfdog_get_report_data", report_id=report_id,
                             metrics="fps", password=password or None),
                 "perfdog_get_report_data")
    rep.meta = parse_metadata(str(data.get("data", "")))
    if not rep.meta.get("case_name") and not rep.meta.get("platform"):
        raise McpToolError("读不到报告元数据（无权限或报告不存在）")
    rep.platform = normalize_platform(rep.meta.get("platform", ""))
    rep.declared = [x.strip() for x in str(rep.meta.get("metrics_available") or "").split(",") if x.strip()]
    return rep


def fetch_report(client: McpClient, report_id: str, source: str = "", password: str = "",
                 metadata: Optional[ReportData] = None, on_metadata=None) -> ReportData:
    """抓一份报告：元数据 → 每个 Label 的统计 → 整场汇总。

    任何一步失败都抛异常，由 load_many 捕获后记进 errors，不影响其它报告。
    """
    pw = password or None
    rep = ReportData(report_id, source)
    rep.password = password or ""

    # 识别列表已经读过的元数据直接复用；和并行识别共享 single-flight。
    meta_rep = metadata or (on_metadata() if on_metadata else fetch_metadata(client, report_id, source, password))
    rep.meta = copy.deepcopy(meta_rep.meta)
    rep.platform = meta_rep.platform
    rep.declared = list(meta_rep.declared)

    # 第 2 步：所有 Label 的统计。label_id=0 的是「整场」占位，单独查，这里过滤掉。
    labs = check(client.call("perfdog_list_labels", report_id=report_id,
                             include_statistics=True, password=pw), "perfdog_list_labels")
    rep.labels = [l for l in parse_label_stats(str(labs.get("data", ""))) if l["id"] != 0]

    # 第 3 步：整场(All) 汇总。没有 Label 的老报告可能只有这一份数据。
    whole = check(client.call("perfdog_list_labels", report_id=report_id, include_statistics=True,
                              label="All", password=pw), "perfdog_list_labels")
    alls = parse_label_stats(str(whole.get("data", "")))
    if alls:
        rep.all_stats = alls[0]["stats"]
    if not rep.labels and not rep.all_stats:
        raise McpToolError("报告没有统计数据")
    return rep


def parse_statistics_avg(text: str) -> Dict[str, float]:
    """解析 get_report_data 的 `## statistics` 段，取每行的 avg。

    statistics 的列固定是 name,count,avg,min,max,p50,p95,p99，
    所以直接按逗号切、取第 3 列最稳（指标名里一般不含逗号）。
    """
    out: Dict[str, float] = {}
    in_stats = False
    for line in (text or "").split("\n"):
        if line.startswith("## "):
            in_stats = line[3:].strip() == "statistics"
            continue
        if not in_stats:
            continue
        s = line.strip()
        if not s or "," not in s or s.startswith("statistics["):
            continue
        parts = s.split(",")
        if len(parts) < 3:
            continue
        num = to_number(parts[2])
        if num is not None:
            out[parts[0].strip()] = num
    return out


def fetch_extra_stats(client: McpClient, rep: ReportData, metrics: Iterable[str],
                      password: str = "") -> Dict[str, float]:
    """补抓「不在 label 统计里」的整场指标（线程 CPU / CPU 核心 / iOS 能耗等）。

    PerfDog 的 list_labels(include_statistics=True) 只返回核心指标，
    线程 CPU、CPU 核心、能耗这类要通过 get_report_data(metrics=...) 单独取。
    一次可以传多个指标（这里按 25 个一批），结果按 `<指标>_avg` 合并：
      · 整场(All) 行一定能用；
      · 只有 1 个场景的报告，同时写进该场景，避免出现「只有整场有值」的割裂感。
    """
    todo = [m for m in metrics if (m + "_avg") not in rep.extra_stats and m not in rep.extra_stats]
    got: Dict[str, float] = {}
    for i in range(0, len(todo), 25):
        batch = todo[i:i + 25]
        data = check(client.call("perfdog_get_report_data", report_id=rep.report_id,
                                 metrics=",".join(batch),
                                 password=password or rep.password or None),
                     "perfdog_get_report_data")
        for name, avg in parse_statistics_avg(str(data.get("data", ""))).items():
            key = name if name.endswith("_avg") else name + "_avg"
            got[key] = avg
            rep.extra_stats[key] = avg
            rep.all_stats.setdefault(key, avg)
            if len(rep.labels) == 1:
                rep.labels[0]["stats"].setdefault(key, avg)
    return got


class ReportStore:
    """进程内的报告缓存，按用户分桶。

    为什么不落盘：报告数据体量大（一份几百 KB），且涉及账号权限，
    放内存最简单也最安全；进程重启后重新拉一次即可（一份约 1~2 秒）。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # 结构：{uid: {report_id: ReportData}}
        self._data: Dict[str, Dict[str, ReportData]] = {}
        self._metadata: Dict[tuple, ReportData] = {}
        self._meta_flight = SingleFlight()
        self._report_flight = SingleFlight()
        # 同时翻页或多个客户端也不能无限叠加网络并发；完整报告优先用另一组额度。
        self._meta_slots = threading.BoundedSemaphore(MAX_WORKERS)
        self._report_slots = threading.BoundedSemaphore(MAX_WORKERS)

    @staticmethod
    def _meta_key(uid: str, rid: str, password: str = ""):
        return uid, rid, hashlib.sha256((password or "").encode("utf-8")).hexdigest()

    def get_metadata(self, uid: str, rid: str, password: str = "") -> Optional[ReportData]:
        full = self.get(uid, rid)
        if full:
            return full
        with self._lock:
            rep = self._metadata.get(self._meta_key(uid, rid, password))
            if rep and time.time() - rep.fetched_at < CACHE_TTL:
                return rep
        return None

    def put_metadata(self, uid: str, rep: ReportData) -> None:
        with self._lock:
            self._metadata[self._meta_key(uid, rep.report_id, rep.password)] = rep
            if len(self._metadata) > 2400:
                for key in sorted(self._metadata, key=lambda k: self._metadata[k].fetched_at)[:600]:
                    self._metadata.pop(key, None)

    def metadata(self, token: str, rid: str, clients: BatchClients, password: str = "",
                 force: bool = False) -> ReportData:
        uid = user_id(token or "local")
        cached = None if force else self.get_metadata(uid, rid, password)
        if cached:
            return cached
        def load():
            cached = None if force else self.get_metadata(uid, rid, password)
            if cached:
                return cached
            with self._meta_slots:
                for attempt in range(2):
                    try:
                        rep = fetch_metadata(clients.get(), rid, password=password)
                        self.put_metadata(uid, rep)
                        return rep
                    except (McpAuthError, McpToolError):
                        raise
                    except (McpError, requests.RequestException, ValueError):
                        if attempt:
                            raise
                        time.sleep(.2)
        return self._meta_flight.run(self._meta_key(uid, rid, password), load)

    def cached_connections(self, token: str, rids: Iterable[str]) -> Dict[str, str]:
        """无需网络：将已有识别结果随案例列表一并返回（含空值表示已判未知）。"""
        uid = user_id(token or "local")
        out = {}
        for rid in rids:
            rep = self.get_metadata(uid, rid)
            if rep:
                out[rid] = rep.detected_connection()
        return out

    def iter_connections(self, token: str, rids: Iterable[str]):
        """逐份返回轻量识别；一个失败不阻止其它报告，鉴权失败始终抛出。"""
        ids = list(dict.fromkeys(rids))
        cached = self.cached_connections(token, ids)
        for rid, mode in cached.items():
            yield {"report_id": rid, "mode": mode, "cached": True}
        missing = [rid for rid in ids if rid not in cached]
        if not missing:
            return
        with BatchClients(lambda: make_client(token, timeout=20.0)) as clients:
            with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
                todo = iter(missing)
                futures = {pool.submit(self.metadata, token, rid, clients): rid
                           for rid in list(missing[:MAX_WORKERS])}
                for _ in range(min(MAX_WORKERS, len(missing))):
                    next(todo)
                try:
                    while futures:
                        ready, _ = wait(futures, return_when=FIRST_COMPLETED)
                        for future in ready:
                            rid = futures.pop(future)
                            try:
                                rep = future.result()
                                yield {"report_id": rid, "mode": rep.detected_connection(), "cached": False}
                            except McpAuthError:
                                raise
                            except Exception as exc:
                                yield {"report_id": rid, "error": str(exc).replace(token, "***")[:300]}
                            # 只有消费者继续读才启动下一份，取消最多留下 6 个在途请求。
                            nxt = next(todo, None)
                            if nxt is not None:
                                futures[pool.submit(self.metadata, token, nxt, clients)] = nxt
                finally:
                    for future in futures:
                        future.cancel()

    def get(self, uid: str, rid: str) -> Optional[ReportData]:
        with self._lock:
            rep = self._data.get(uid, {}).get(rid)
        if rep and time.time() - rep.fetched_at < CACHE_TTL:
            return rep
        return None

    def put(self, uid: str, rep: ReportData) -> None:
        with self._lock:
            bucket = self._data.setdefault(uid, {})
            bucket[rep.report_id] = rep
            if len(bucket) > 800:
                for k, _ in sorted(bucket.items(), key=lambda kv: kv[1].fetched_at)[:200]:
                    bucket.pop(k, None)

    def load_many(self, token: str, inputs: Iterable[str], password: str = "",
                  use_local_config: bool = False, force: bool = False, *,
                  safe_errors: bool = False) -> Tuple[List[ReportData], List[Dict[str, str]]]:
        uid = user_id(token or "local")
        refs: List[Tuple[str, str, str, str]] = []  # (kind, value, source, 密码)
        seen_refs = set()
        errors: List[Dict[str, str]] = []

        # 第 1 步：先把用户粘贴的一堆文本解析成 (UUID 或 caseId)。
        # 解析不出来的直接进 errors，不影响后面的报告。
        for raw in inputs:
            raw = (raw or "").strip()
            if not raw:
                continue
            kind, value = extract_ref(raw)
            if kind is None or value is None:
                errors.append({"input": raw, "error": "无法识别 report UUID 或 caseId"})
                continue
            if (kind, value) not in seen_refs:
                seen_refs.add((kind, value))
                # 链接里内嵌的 ?password= 优先；没有才用表单里统一填的分享密码。
                pw = extract_password(raw) or password
                # 来源链接回显时抹掉密码，与「不回显凭据」的约定一致。
                clean = re.sub(r"(password=)[^&#\s]+", r"\1***", raw)
                refs.append((kind, value, clean, pw))

        def work(ref):
            """抓单个报告（在线程池里跑）。

            返回 (报告, None) 或 (None, 错误)。注意 McpAuthError 故意不捕获，
            直接抛出去让整批失败——token 失效时继续跑其余报告没有意义，
            而且要让前端立刻弹 token 输入框。
            """
            kind, value, source, pw = ref
            try:
                # 输入本身就是 UUID 时，先看缓存，避免重复 3 次网络调用
                if kind == "uuid" and not force:
                    cached = self.get(uid, value)
                    if cached:
                        return cached, None

                client = clients.get()
                # 数字 caseId 需要先换码成 UUID
                rid = value if kind == "uuid" else resolve_cid(client, value, pw)
                def load():
                    cached = None if force else self.get(uid, rid)
                    if cached:
                        return cached
                    with self._report_slots:
                        # 完整报告依然保留 3 次重试；已有元数据无需重复抓取。
                        for attempt in range(3):
                            try:
                                meta = None if force else self.get_metadata(uid, rid, pw)
                                rep = fetch_report(client, rid, source, pw, metadata=meta,
                                                   on_metadata=lambda: self.metadata(token, rid, clients, pw, force))
                                self.put(uid, rep)
                                return rep
                            except (McpAuthError, McpToolError):
                                raise
                            except (McpError, ValueError, requests.RequestException):
                                if attempt >= 2:
                                    raise
                                time.sleep(.8 * (attempt + 1))
                rep = self._report_flight.run(self._meta_key(uid, rid, pw), load)
                return rep, None
            except McpAuthError:
                raise
            except Exception as exc:  # 单份报告失败不终止其它报告；身份失效仍由上层统一处理。
                if safe_errors:
                    # 任务导出的缺失清单可能随 Excel 转发，不写入上游原始错误或带凭据的链接。
                    if isinstance(exc, McpToolError):
                        detail = "报告不可读取，请检查原报告是否存在、访问权限及分享限制。"
                    elif isinstance(exc, (McpError, requests.RequestException)):
                        detail = "读取报告时连接失败，请检查网络或稍后重试。"
                    else:
                        detail = "无法解析报告数据，请检查原报告后重试。"
                elif isinstance(exc, (McpError, McpToolError, ValueError)):
                    if "need password" in str(exc).lower():
                        detail = "该报告需要分享密码：请粘贴带 ?password= 的完整分享链接，或在「填写分享密码」中输入密码。"
                    else:
                        detail = str(exc)
                else:
                    detail = "%s: %s" % (type(exc).__name__, exc)
                return None, {"input": source, "error": detail}

        # 第 2 步：并发抓取。pool.map 保持输入顺序，所以表格行序和用户粘贴顺序一致。
        results: List[ReportData] = []
        seen = set()
        with BatchClients(lambda: make_client(token, use_local_config)) as clients:
            with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
                for rep, err in pool.map(work, refs):
                    if err:
                        errors.append(err)
                    elif rep and rep.report_id not in seen:
                        seen.add(rep.report_id)
                        results.append(rep)
        return results, errors

    def require_many(self, accounts: List[Dict[str, str]],
                     items: Iterable[Tuple[str, str]]) -> List[ReportData]:
        """多账号取报告：items 为 (report_id, account_id)，保持选择顺序。

        只缓存真实报告对象；账号标签是请求级信息，不修改缓存对象。
        """
        by_aid = {a["account_id"]: a for a in accounts}
        pairs: List[Tuple[str, str]] = []
        seen = set()
        for rid, aid in items:
            rid = str(rid or "").strip()
            if not rid:
                continue
            aid = str(aid or "").strip()
            if aid not in by_aid:
                raise ValueError("报告来源账号不在本次请求的账号列表中")
            if (rid, aid) in seen:
                continue
            seen.add((rid, aid))
            pairs.append((rid, aid))
        grouped: Dict[str, List[str]] = {}
        for rid, aid in pairs:
            grouped.setdefault(aid, []).append(rid)
        # 分账号拉取；原 ReportStore.require 自带缓存和并发额度。
        loaded: Dict[Tuple[str, str], ReportData] = {}
        for aid, rids in grouped.items():
            for rep in self.require(by_aid[aid]["token"], rids):
                loaded[(aid, rep.report_id)] = rep
        out: List[ReportData] = []
        for rid, aid in pairs:
            rep = loaded.get((aid, rid))
            if rep:
                out.append(rep.for_account(aid, by_aid[aid]["alias"]))
        return out

    def require(self, token: str, rids: Iterable[str], use_local_config: bool = False, *,
                failure_reasons: Optional[Dict[str, str]] = None) -> List[ReportData]:
        """按 id 取报告对象；缓存里没有（或已过期）的自动补抓。

        用于「点导出时进程重启过」这类场景：前端只持有 report_id，
        后端凭 id 自动恢复数据，用户不需要重新解析一遍。
        """
        uid = user_id(token or "local")
        rids = list(dict.fromkeys(rids))
        # 本次操作保留已命中对象，不依赖补抓期间可能被逐出的缓存条目。
        available = {rid: rep for rid in rids if (rep := self.get(uid, rid)) is not None}
        missing = [rid for rid in rids if rid not in available]
        if missing:
            if failure_reasons is None:
                fetched, _ = self.load_many(token, missing, use_local_config=use_local_config)
            else:
                fetched, errors = self.load_many(token, missing, use_local_config=use_local_config, safe_errors=True)
                failure_reasons.update({item["input"]: item["error"] for item in errors})
            available.update((rep.report_id, rep) for rep in fetched)
        return [available[rid] for rid in rids if rid in available]
