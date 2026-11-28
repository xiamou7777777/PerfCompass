#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""PerfDog 报告 → Excel（命令行版，与 Web 版共用 core/，适合批处理/定时任务）。

    python perfdog_export.py LINK1 LINK2 -o 结果.xlsx
    python perfdog_export.py --from-file 列表.txt --template-file 周报.perfdog-template.json
    python perfdog_export.py LINK --whole            # 额外输出整场(All)行
    python perfdog_export.py --list-metrics          # 指标 id 目录

    # 任务级批量导出：一次拉取任务下全部（或筛选后的）报告，多工作表
    python perfdog_export.py --task 123 --platform Android --all-pages -o 任务.xlsx
    python perfdog_export.py --task 123 --filter "devices=2509FPN0BC" --filter "case_name=骑马"
    python perfdog_export.py --task 123 --no-split   # 只要「汇总 + 性能数据」，不按报告拆表

模板文件就是 Web 页面「导出模板」得到的 JSON（勾选的指标 + 阈值 + 档位 + 样式）。
token 顺序：--token > 环境变量 PERFDOG_MCP_TOKEN > 本机 DSH 已配置的 PerfDog 连接。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sys
import tempfile

from requests.exceptions import RequestException

from core import catalog as C
from core.excel import export_xlsx
from core.fetch import ReportStore
from core.parse import PLATFORM_CODES
from core.storage import sanitize_template
from core.table import build_table
from core import taskbatch
from perfdog_mcp import McpAuthError, McpError, McpToolError


def _write_workbook(path: str, data: bytes) -> bool:
    """Write beside the destination, then replace it only after closing the complete file."""
    target = os.path.abspath(path)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=os.path.dirname(target), prefix=".perfdog-",
                                         suffix=".tmp", delete=False) as fh:
            pending = fh.name
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(pending, target)
        pending = None
        return True
    except OSError as exc:
        print("无法写入 Excel：%s。请关闭正在打开的同名文件，确认输出目录存在且可写：%s"
              % (target, exc), file=sys.stderr)
        return False
    finally:
        if pending is not None:
            try:
                os.unlink(pending)
            except FileNotFoundError:
                pass
            except OSError as exc:
                print("无法清理临时文件 %s：%s" % (pending, exc), file=sys.stderr)


def _print_load_errors(errors, reports) -> None:
    for error in errors:
        print("  ✗ %s：%s" % (error["input"], error["error"]), file=sys.stderr)
    if errors and reports:
        print("提示：%d 项未能载入，仅导出成功获取且符合平台条件的报告。" % len(errors), file=sys.stderr)


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="PerfDog 报告 → Excel（命令行）",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("links", nargs="*", help="报告链接 / report UUID / 数字 caseId")
    ap.add_argument("--from-file", default="", help="从文本文件读取链接（一行一个）")
    ap.add_argument("--template-file", default="", help="Web 页面导出的模板 JSON")
    ap.add_argument("-m", "--metrics", default="", help="逗号分隔的列 id，覆盖模板的列")
    ap.add_argument("--whole", action="store_true", help="每个报告额外输出整场(All)一行")
    ap.add_argument("--whole-only", action="store_true", help="只输出整场(All)，不按 label 拆")
    ap.add_argument("-o", "--output", default="", help="输出 xlsx 路径")
    ap.add_argument("--password", default="", help="报告分享密码")
    ap.add_argument("--token", default="", help="PerfDog MCP token")
    ap.add_argument("--list-metrics", action="store_true", help="列出列 id")
    ap.add_argument("--platform", choices=["Android", "iOS", "Windows", "HarmonyOS", "Switch", "PlayStation", "Xbox"], default="",
                    help="指定单个平台；混合链接必须指定，模板平台不能与之不同")
    ap.add_argument("--task", type=int, default=0, help="任务 ID：导出该任务下的报告（任务级批量）")
    ap.add_argument("--filter", action="append", default=[], metavar="KEY=VALUE",
                    help="任务筛选，可重复：case_name=/devices=/app_versions=/version_codes=/"
                         "cpu_types=/gpu_types=/os_versions=/package_name=/case_type=")
    ap.add_argument("--all-pages", action="store_true", default=True,
                    help="任务导出时翻页取全（默认开启，最多 --max-cases 份）")
    ap.add_argument("--no-all-pages", dest="all_pages", action="store_false", help="只取第一页")
    ap.add_argument("--max-cases", type=int, default=300, help="任务导出最多报告数（1-300，默认 300）")
    ap.add_argument("--no-split", dest="split", action="store_false", default=True,
                    help="任务导出不按报告拆工作表，只保留汇总+性能数据")
    args = ap.parse_args()

    if args.list_metrics:
        print("[基础信息]")
        for it in C.INFO_ITEMS:
            print("  %-20s %s" % (it["id"], it["label"]))
        for g, items in C.GROUPS:
            print("\n[%s]" % g)
            for it in items:
                if args.platform and not C.supports_platform(it["id"], args.platform):
                    continue
                print("  %-20s %s" % (it["id"], it["label"]))
        print("\n[判定]")
        for it in C.VERDICT_ITEMS:
            print("  %-20s %s" % (it["id"], it["label"]))
        print("\nGPU Counter 列 id 形如 gc:<原始字段名>，可在 Web 页面勾选后导出模板获得")
        return 0

    links = list(args.links)
    if args.from_file:
        try:
            with open(args.from_file, "r", encoding="utf-8-sig") as fh:
                links += [ln.strip() for ln in fh if ln.strip()]
        except (OSError, UnicodeError) as exc:
            print("无法读取 --from-file %s，请检查文件路径和 UTF-8 编码：%s"
                  % (args.from_file, exc), file=sys.stderr)
            return 2
    if not links and args.task <= 0:
        ap.print_help()
        return 2

    # 模板就是网页上「导出模板」得到的 JSON；-m 可以临时覆盖列，方便快速试列
    tpl = {}
    try:
        if args.template_file:
            with open(args.template_file, "r", encoding="utf-8-sig") as fh:
                tpl = json.load(fh)
            if not isinstance(tpl, dict):
                raise ValueError("文件顶层必须是 JSON 对象")
        if args.metrics:
            tpl["columns"] = [x.strip() for x in args.metrics.split(",") if x.strip()]
        tpl = sanitize_template(tpl)
    except (OSError, ValueError, TypeError, AttributeError, OverflowError) as exc:
        print("无法使用 --template-file %s，请检查路径或从网页重新导出模板：%s"
              % (args.template_file, exc), file=sys.stderr)
        return 2

    token = args.token or os.environ.get("PERFDOG_MCP_TOKEN", "")
    store = ReportStore()

    if args.task > 0:
        # ---- 任务级批量：先按任务 + 筛选条件拉案例，再批量抓报告 ----
        filters = {}
        for raw in args.filter:
            for part in str(raw).split(";"):
                if "=" not in part:
                    print("--filter 需要 KEY=VALUE 形式：%s" % part, file=sys.stderr)
                    return 2
                k, v = part.split("=", 1)
                k = k.strip()
                if k not in taskbatch.CASE_FILTER_KEYS:
                    print("不支持的筛选字段：%s（可用：%s）" % (k, ", ".join(taskbatch.CASE_FILTER_KEYS)),
                          file=sys.stderr)
                    return 2
                filters[k] = v.strip()
        code = 0
        for num, name in PLATFORM_CODES.items():
            if name == args.platform:
                code = num
        try:
            cases = taskbatch.list_cases(token, task_id=args.task, platform=code,
                                         filters=filters, all_pages=args.all_pages,
                                         max_cases=max(1, min(300, args.max_cases)),
                                         use_local_config=not token)
        except McpAuthError as exc:
            print("token 无效：%s" % exc, file=sys.stderr)
            return 1
        except (McpError, McpToolError, RequestException) as exc:
            print("无法查询任务 %d，请检查网络及任务访问权限后重试：%s" % (args.task, exc), file=sys.stderr)
            return 1
        print("任务 %d：匹配 %d 份报告" % (args.task, len(cases)))
        if not cases:
            print("没有匹配的报告", file=sys.stderr)
            return 1
        try:
            reps, errors = store.load_many(token, [c["report_id"] for c in cases],
                                           password=args.password, use_local_config=not token)
        except McpAuthError as exc:
            print("token 无效：%s" % exc, file=sys.stderr)
            return 1
        _print_load_errors(errors, reps)
        for r in reps:
            print("  ✓ %s | %s %s | %d 个 label" % (r.meta.get("case_name"), r.platform, r.device, len(r.labels)))
        if not reps:
            return 1
        platforms = {r.platform for r in reps}
        platform = args.platform or (next(iter(platforms)) if len(platforms) == 1 else "")
        if not platform:
            print("这批报告包含多个平台（%s），请用 --platform 指定单个平台" % "、".join(sorted(platforms)),
                  file=sys.stderr)
            return 2
        reps = [r for r in reps if r.platform == platform]
        if not reps:
            print("没有指定平台的报告", file=sys.stderr)
            return 2
        if tpl.get("platform") and tpl["platform"] != platform:
            print("模板平台与报告平台不一致", file=sys.stderr)
            return 2
        tpl = sanitize_template(tpl, platform)
        out = args.output or "PerfDog_任务%d_%s.xlsx" % (args.task, _dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
        try:
            selections = taskbatch.selections_for(reps, whole=args.whole, whole_only=args.whole_only)
            data = taskbatch.export_task_xlsx(reps, selections, tpl, title="PerfDog 任务 %d 批量导出" % args.task,
                                              split=args.split)
        except Exception as exc:
            print("生成工作簿失败，请检查报告和模板，或改用较小的报告批次：%s" % exc, file=sys.stderr)
            return 1
        if not _write_workbook(out, data):
            return 1
        total = sum(len(r.labels) for r in reps)
        print("\n完成：%s（%d 份报告 / 约 %d 行）" % (os.path.abspath(out), len(reps), total))
        return 0

    print("解析 %d 个报告…" % len(links))
    try:
        reps, errors = store.load_many(token, links, password=args.password,
                                       use_local_config=not token)
    except McpAuthError as exc:
        print("token 无效：%s" % exc, file=sys.stderr)
        return 1
    _print_load_errors(errors, reps)
    for r in reps:
        print("  ✓ %s | %s %s | %d 个 label" % (r.meta.get("case_name"), r.platform, r.device, len(r.labels)))
    if not reps:
        return 1

    platforms = {r.platform for r in reps}
    platform = args.platform or (next(iter(platforms)) if len(platforms) == 1 else "")
    if not platform:
        print("报告包含多个平台，请用 --platform 指定单个平台，分别导出", file=sys.stderr)
        return 2
    if tpl.get("platform") and tpl["platform"] != platform:
        print("模板平台与报告平台不一致", file=sys.stderr)
        return 2
    reps = [r for r in reps if r.platform == platform]
    if not reps:
        print("没有指定平台的报告", file=sys.stderr)
        return 2
    tpl = sanitize_template(tpl, platform)

    # 组装「要导哪些行」：默认每个 Label 一行；--whole 额外加整场(All)；
    # --whole-only 只要整场；没有 Label 的老报告自动退化成整场一行。
    selection = []
    for r in reps:
        labels = [] if args.whole_only else [l["id"] for l in r.labels]
        selection.append({"report_id": r.report_id, "labels": labels,
                          "all": args.whole or args.whole_only or not r.labels})
    out = args.output or "PerfDog_%s.xlsx" % _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    name = os.path.splitext(os.path.basename(args.template_file))[0] if args.template_file else ""
    try:
        table = build_table(reps, selection, tpl)
        data = export_xlsx(table, tpl, title="PerfDog 性能数据" + (" - " + name if name else ""))
    except Exception as exc:
        print("生成工作簿失败，请检查报告和模板，或改用较小的报告批次：%s" % exc, file=sys.stderr)
        return 1
    if not _write_workbook(out, data):
        return 1
    s = table["summary"]
    print("\n完成：%s（%d 行，合格 %d，不合格 %d）" % (os.path.abspath(out), s["rows"], s["pass"], s["fail"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
