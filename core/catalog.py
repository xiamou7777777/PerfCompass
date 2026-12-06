# -*- coding: utf-8 -*-
"""指标目录：PerfDog「参数显示设置」里所有可勾选项的唯一定义处。

【新版：严格单平台】
    一份模板 / 一次导出只服务一个平台（Android / iOS / HarmonyOS / Windows …）。
    目录只由这里登记的标准指标组成，顺序和名称沿用 PerfDog Web 端；
    不会再因为报告里出现一个没登记的字段（线程 CPU、CPU 核心、iOS 能耗、
    memory_xxx 等）就自动造一条新指标。

    build_catalog(reports, platform="")
        · 不传 platform 且报告跨平台 -> ValueError
        · 传 platform -> 只输出该平台，只统计该平台报告的数据
        · 没有报告也可以传 platform，得到该平台的标准目录（available 为空）

【列 id 的三类】
    info:xxx    基础信息列（报告名、设备、平台、档位、时长……）
    普通 id     标准统计指标（fps_avg、jank、cpu_app……）
    v:xxx       判定列（判定、超标项）
    另有动态列 gc:<原始字段名>：只保留真正的 GPU Counter 原始统计字段。
    另有动态列 wd:<原始字段名>：Windows 每卡 GPU / 每磁盘指标（数量随机器而变）。

【取值来源 src 的四种写法】
    "fps_avg"                        所有平台都读同一个统计字段
    {"Android": "gpu_use_avg",       按平台读不同字段（"*" 表示其它平台兜底）
     "iOS": "gpu_device_avg"}
    ("sum", ["fps_avg", "inter_frame_avg"])   多字段相加，任一缺失整体视为缺失
    （无 src）                        基础信息列，不走统计字段

【可用性 available】
    只看 Label / 整场(All) 统计里的「真实有限数字」：
    0 算有数据；True/False、NaN、Inf、字符串、缺失都不算。
"""
from __future__ import annotations

import copy
import math
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

# _m 是「写目录条目」的简写工厂，避免每条都写一长串 dict(...)
_M = dict


def _m(id, label, src, unit="", fmt=2, good="", desc="", platforms=None, scale=1):
    """构造一个指标定义。

    id        列的唯一标识（模板里存的就是它，改 id 会让老模板失效，尽量别改）
    label     显示名，照 PerfDog Web 端写，含单位
    src       取值来源，见模块说明
    unit      单位（仅用于说明页/提示，显示名里通常已经带了）
    fmt       小数位：0=整数 1=一位 2=两位
    good      high/low，决定新增规则时的默认比较方向
    desc      悬浮提示 / 说明页里的补充解释
    platforms 限定平台（None=所有平台）
    scale     取值换算系数（原始字段单位 -> 显示单位），1 表示不换算
    """
    d = {"id": id, "label": label, "src": src, "unit": unit, "fmt": fmt,
         "good": good, "desc": desc, "platforms": platforms}
    if scale != 1:
        d["scale"] = scale
    return d


# 字节 -> MB（PerfDog Web 对 GPU 显存 / IO 字节字段的换算口径：/1024/1024）
_BYTES_TO_MB = 1.0 / (1024 * 1024)
# 除 Windows 外的平台：移动端/主机沿用原有字段，Windows 用专属字段
_NO_WIN = ["Android", "iOS", "HarmonyOS", "Switch", "PlayStation", "Xbox"]
_WIN = ["Windows"]


# ---------------------------------------------------------------------------
# 基础信息列：不涉及统计指标，直接从报告元数据/选择结果里取
# ---------------------------------------------------------------------------
INFO_ITEMS: List[Dict[str, Any]] = [
    {"id": "info:case_name",   "label": "报告名称"},
    {"id": "info:label",       "label": "场景(Label)"},
    {"id": "info:label_range", "label": "场景时段(s)"},
    {"id": "info:device_model","label": "设备型号"},
    {"id": "info:device",      "label": "设备"},
    {"id": "info:serial",      "label": "设备序列号"},
    {"id": "info:platform",    "label": "平台"},
    # PerfDog 接口没有连接方式字段：人工标记优先，未标记时才用 Battery 功耗指标临时推断
    {"id": "info:connection",  "label": "连接方式"},
    {"id": "info:tier",        "label": "档位"},
    {"id": "info:os",          "label": "系统版本"},
    {"id": "info:soc",         "label": "CPU/SoC"},
    {"id": "info:gpu_type",    "label": "GPU型号"},
    {"id": "info:app",         "label": "应用"},
    {"id": "info:app_version", "label": "应用版本"},
    {"id": "info:version_code","label": "版本号"},
    {"id": "info:duration",    "label": "时长(s)", "fmt": 0},
    {"id": "info:test_time",   "label": "测试时间"},
    {"id": "info:creator",     "label": "测试人"},
    {"id": "info:report_id",   "label": "report_id"},
    {"id": "info:account",     "label": "账号"},
]

VERDICT_ITEMS: List[Dict[str, Any]] = [
    {"id": "v:verdict", "label": "判定"},
    {"id": "v:fails",   "label": "超标项"},
]

# ---------------------------------------------------------------------------
# 统计指标：按 PerfDog「参数显示设置」的分组组织，顺序即网页弹窗里的顺序
# ---------------------------------------------------------------------------
GROUPS: List[Tuple[str, List[Dict[str, Any]]]] = [
    ("FPS", [
        _m("fps_avg",      "Avg(FPS)",            "fps_avg",            good="high", desc="平均帧率"),
        _m("smooth",       "Smooth(稳帧指数)",     "ftime_stability_avg", good="low",
           desc="稳帧指数，越小越平稳；游戏/视频建议<8，应用滑动建议<20"),
        _m("fps_1low",     "1%Low(FPS)",          "fps_1_percent_low",  good="high"),
        _m("fps_std",      "Std(FPS)",            "fps_std",            good="low"),
        _m("fps_var",      "Var(FPS)",            "fps_var",            good="low"),
        _m("fps_ge18",     "FPS>=18 [%]",         "fps_ge_18",          good="high"),
        _m("fps_ge25",     "FPS>=25 [%]",         "fps_ge_25",          good="high"),
        _m("fps_drop",     "Drop(FPS) [/h]",      "fps_drop",           good="low",
           desc="平均每小时相邻两个 FPS 点下降大于 8 帧的次数"),
        _m("fps_min",      "Min(FPS)",            "fps_min",            good="high"),
        _m("fps_median",   "Median(FPS)",         "fps_median",         good="high"),
        # 注意：Smooth 与 MedRange 的字段是按数值反推的（PerfDog 未公开字段名）：
        # fps_stability 实测 ≈99（帧率稳定占比），ftime_stability_avg 实测 ≈7~15（越小越好），
        # 与官方对 Smooth 的描述（游戏建议 < 8）吻合，故按此映射。
        _m("fps_medrange", "MedRange(FPS)[%]",    "fps_stability",      good="high",
           desc="帧率落在中位数附近区间的占比"),
        _m("tiny_jank",    "TinyJank(极微小卡顿)(/10min)", "tiny_jank_per_hour", fmt=1, good="low"),
        _m("small_jank",   "SmallJank(微小卡顿)(/10min)",  "small_jank_per_hour", fmt=1, good="low"),
        _m("jank",         "Jank(卡顿) (/10min)",          "jank_per_hour",      fmt=1, good="low"),
        _m("big_jank",     "BigJank(严重卡顿)(/10min)",    "big_jank_per_hour",  fmt=1, good="low"),
        _m("stutter",      "Stutter(卡顿率) [%]",  "stutter",            good="low"),
        _m("inter_frame",  "Avg(InterFrame)",     "inter_frame_avg"),
        _m("fps_interframe", "Avg(FPS+InterFrame)", ("sum", ["fps_avg", "inter_frame_avg"]), good="high"),
        _m("ftime_avg",    "Avg(FTime) [ms]",     "ftime_avg",          good="low"),
        _m("ftime_std",    "Std(FTime)",          "ftime_std",          good="low"),
        _m("ftime_var",    "Var(FTime)",          "ftime_var",          good="low"),
        _m("ftime_ge100",  "FTime>=100ms [%]",    "ftime_ge_100",       good="low"),
        _m("ftime_delta",  "Delta(FTime)>100ms [/h]", "ftime_delta",    good="low",
           desc="平均每小时两帧之间时间差>100ms 的次数"),
    ]),
    ("CPU", [
        _m("cpu_app",        "Avg(AppCPU) [%]",     "cpu_app_avg",        good="low"),
        _m("cpu_app_le60",   "AppCPU<=60% [%]",     "cpu_app_le_60_avg",  good="high"),
        _m("cpu_app_le80",   "AppCPU<=80% [%]",     "cpu_app_le_80_avg",  good="high"),
        # Windows 专属：进程 User/Kernal 拆分、CPU 频率、进程树 CPU（名称照 Web Windows 端）
        _m("cpu_app_user",      "Avg(AppUserCPU) [%]",   "cpu_app_user_avg",      good="low", platforms=_WIN),
        _m("cpu_app_user_le60", "AppUserCPU<=60% [%]",   "cpu_app_user_le_60_avg", good="high", platforms=_WIN),
        _m("cpu_app_user_le80", "AppUserCPU<=80% [%]",   "cpu_app_user_le_80_avg", good="high", platforms=_WIN),
        _m("cpu_app_kernel",      "Avg(AppKernelCPU) [%]",   "cpu_app_kernel_avg",      good="low", platforms=_WIN),
        _m("cpu_app_kernel_le60", "AppKernelCPU<=60% [%]",   "cpu_app_kernel_le_60_avg", good="high", platforms=_WIN),
        _m("cpu_app_kernel_le80", "AppKernelCPU<=80% [%]",   "cpu_app_kernel_le_80_avg", good="high", platforms=_WIN),
        _m("cpu_clock", "Avg(CpuClock) [GHz]", "cpu_clock_avg", good="", platforms=_WIN,
           scale=1e-9, desc="CPU 频率，原始字段为 Hz，换算为 GHz"),
        _m("tree_cpu",          "Avg(AppTreeCPU) [%]",       "tree_cpu_app_avg",       good="low", platforms=_WIN),
        _m("tree_cpu_le60",     "AppTreeCPU<=60% [%]",       "tree_cpu_app_le_60_avg", good="high", platforms=_WIN),
        _m("tree_cpu_le80",     "AppTreeCPU<=80% [%]",       "tree_cpu_app_le_80_avg", good="high", platforms=_WIN),
        _m("tree_cpu_user",      "Avg(AppTreeUserCPU) [%]",   "tree_cpu_app_user_avg",      good="low", platforms=_WIN),
        _m("tree_cpu_user_le60", "AppTreeUserCPU<=60% [%]",   "tree_cpu_app_user_le_60_avg", good="high", platforms=_WIN),
        _m("tree_cpu_user_le80", "AppTreeUserCPU<=80% [%]",   "tree_cpu_app_user_le_80_avg", good="high", platforms=_WIN),
        _m("tree_cpu_kernel",      "Avg(AppTreeKernelCPU) [%]",   "tree_cpu_app_kernel_avg",      good="low", platforms=_WIN),
        _m("tree_cpu_kernel_le60", "AppTreeKernelCPU<=60% [%]",   "tree_cpu_app_kernel_le_60_avg", good="high", platforms=_WIN),
        _m("tree_cpu_kernel_le80", "AppTreeKernelCPU<=80% [%]",   "tree_cpu_app_kernel_le_80_avg", good="high", platforms=_WIN),
        # TotalCPU：Windows 报告的系统 CPU 字段是 cpu_sys_*，移动端是 cpu_*
        _m("cpu_total",      "Avg(TotalCPU) [%]",
           {"Windows": "cpu_sys_avg", "*": "cpu_avg"}, good="low"),
        _m("cpu_total_le60", "TotalCPU<=60% [%]",
           {"Windows": "cpu_sys_le_60_avg", "*": "cpu_le_60_avg"}, good="high"),
        _m("cpu_total_le80", "TotalCPU<=80% [%]",
           {"Windows": "cpu_sys_le_80_avg", "*": "cpu_le_80_avg"}, good="high"),
        _m("cpu_utility",      "Avg(TotalCPU_utility) [%]",   "cpu_sys_utility_avg",      good="low", platforms=_WIN),
        _m("cpu_utility_le60", "TotalCPU_utility<=60% [%]",   "cpu_sys_utility_le_60_avg", good="high", platforms=_WIN),
        _m("cpu_utility_le80", "TotalCPU_utility<=80% [%]",   "cpu_sys_utility_le_80_avg", good="high", platforms=_WIN),
        _m("ncpu_app",       "Avg(AppCPU Normalized) [%]",   "nmd_cpu_app_avg", good="low"),
        _m("ncpu_app_le60",  "AppCPU Normalized<=60% [%]",   "nmd_cpu_app_le_60_avg", good="high"),
        _m("ncpu_app_le80",  "AppCPU Normalized<=80% [%]",   "nmd_cpu_app_le_80_avg", good="high"),
        _m("ncpu_total",     "Avg(TotalCPU Normalized) [%]", "nmd_cpu_avg",     good="low"),
        _m("ncpu_total_le60","TotalCPU Normalized<=60% [%]", "nmd_cpu_le_60_avg", good="high"),
        _m("ncpu_total_le80","TotalCPU Normalized<=80% [%]", "nmd_cpu_le_80_avg", good="high"),
    ]),
    ("Memory", [
        _m("mem_avg",        "Avg(Memory) [MB]",        "mem_use_avg",        fmt=1, good="low", platforms=_NO_WIN),
        _m("mem_peak",       "Peak(Memory) [MB]",       "mem_use_max",        fmt=1, good="low", platforms=_NO_WIN),
        _m("swap_avg",       "Avg(SwapMemory) [MB]",    "mem_swap_avg",       fmt=1, good="low", platforms=["Android"]),
        _m("swap_peak",      "Peak(SwapMemory) [MB]",   "mem_swap_max",       fmt=1, good="low", platforms=["Android"]),
        _m("memswap_avg",    "Avg(Memory+Swap) [MB]",   "mem_swap_and_use_avg", fmt=1, good="low", platforms=["Android"]),
        _m("memswap_peak",   "Peak(Memory+Swap) [MB]",  "mem_swap_and_use_max", fmt=1, good="low", platforms=["Android"]),
        _m("real_avg",       "Avg(RealMemory) [MB]",    "mem_real_avg",       fmt=1, good="low", platforms=["iOS"]),
        _m("real_peak",      "Peak(RealMemory) [MB]",   "mem_real_max",       fmt=1, good="low", platforms=["iOS"]),
        _m("xcode_avg",      "Avg(XcodeMemory) [MB]",   "mem_xcode_avg",      fmt=1, good="low", platforms=["iOS"]),
        _m("xcode_peak",     "Peak(XcodeMemory) [MB]",  "mem_xcode_max",      fmt=1, good="low", platforms=["iOS"]),
        _m("virt_avg",       "Avg(VirtualMemory) [MB]", "mem_virtual_avg",    fmt=1, good="low", platforms=_NO_WIN),
        _m("virt_peak",      "Peak(VirtualMemory) [MB]","mem_virtual_max",    fmt=1, good="low", platforms=_NO_WIN),
        _m("avail_avg",      "Avg(AvailableMemory) [MB]","mem_avai_avg",      fmt=1, good="high", platforms=_NO_WIN),
        _m("avail_max",      "Max(AvailableMemory) [MB]","mem_avai_max",      fmt=1, good="high", platforms=_NO_WIN),
        _m("pdirty_avg",     "Avg(PrivateDirty) [MB]",  "mem_private_dirty_avg", fmt=1, good="low", platforms=["Android"]),
        _m("pdirty_peak",    "Peak(PrivateDirty) [MB]", "mem_private_dirty_max", fmt=1, good="low", platforms=["Android"]),
        _m("pclean_avg",     "Avg(PrivateClean) [MB]",  "mem_private_clean_avg", fmt=1, good="low", platforms=["Android"]),
        _m("pclean_peak",    "Peak(PrivateClean) [MB]", "mem_private_clean_max", fmt=1, good="low", platforms=["Android"]),
        # Windows 专属内存指标：PerfDog Web Windows 端用 WorkingSet/PrivateBytes/
        # VirtualBytes/AvailableMemory/PageFaults/Heap 这套字段（原始值即 MB）
        _m("win_ws_avg",       "Avg(WorkingSet) [MB]",        "working_set_avg",       fmt=1, good="low", platforms=_WIN),
        _m("win_ws_peak",      "Peak(WorkingSet) [MB]",       "working_set_max",       fmt=1, good="low", platforms=_WIN),
        _m("win_ws_private",   "Avg(WorkingSetPrivate) [MB]", "private_working_set_avg", fmt=1, good="low", platforms=_WIN),
        _m("win_ws_shareable", "Avg(WorkingSetShareable) [MB]", "shareable_working_set_avg", fmt=1, good="low", platforms=_WIN),
        _m("win_pb_avg",       "Avg(PrivateBytes) [MB]",      "private_bytes_avg",     fmt=1, good="low", platforms=_WIN),
        _m("win_pb_peak",      "Peak(PrivateBytes) [MB]",     "private_bytes_max",     fmt=1, good="low", platforms=_WIN),
        _m("win_vb_avg",       "Avg(VirtualBytes) [MB]",      "virtual_bytes_avg",     fmt=1, good="low", platforms=_WIN),
        _m("win_vb_peak",      "Peak(VirtualBytes) [MB]",     "virtual_bytes_max",     fmt=1, good="low", platforms=_WIN),
        _m("win_avail_avg",    "Avg(AvailableMemory) [MB]",   "sys_avai_mem_avg",      fmt=1, good="high", platforms=_WIN),
        _m("win_avail_peak",   "Peak(AvailableMemory) [MB]",  "sys_avai_mem_max",      fmt=1, good="high", platforms=_WIN),
        _m("win_pf_avg",       "Avg(PageFaults)",             "page_faults_avg",       fmt=0, good="low", platforms=_WIN),
        _m("win_pf_peak",      "Peak(PageFaults)",            "page_faults_max",       fmt=0, good="low", platforms=_WIN),
        _m("win_heap_committed", "Avg(HeapCommitted) [MB]",   "heap_committed_avg",    fmt=1, platforms=_WIN),
        _m("win_heap_allocated", "Avg(HeapAllocated) [MB]",   "heap_allocated_avg",    fmt=1, platforms=_WIN),
        _m("win_heap_reserved",  "Avg(HeapReserved) [MB]",    "heap_reserved_avg",     fmt=1, platforms=_WIN),
        _m("win_heap_count",     "Avg(HeapCount)",            "heap_count_avg",        fmt=0, platforms=_WIN),
        # Switch 专属内存指标（照 PerfDog Web Switch 端命名/单位；MonoHeap 原始即 KB）
        _m("sw_avail",      "Avg(TotalAvailableMemorySize) [MB]", "avl_mem_avg",             fmt=1, good="high", platforms=["Switch"]),
        _m("sw_used",       "Avg(TotalUsedMemorySize) [MB]",      "used_mem_avg",            fmt=1, good="low",  platforms=["Switch"]),
        _m("sw_heap",       "Avg(TotalMemoryHeapSize) [MB]",      "mem_heap_avg",            fmt=1, platforms=["Switch"]),
        _m("sw_heap_alloc", "Avg(AllocatedMemoryHeapSize) [MB]",  "allocated_mem_heap_avg",  fmt=1, platforms=["Switch"]),
        _m("sw_program",    "Avg(ProgramSize) [MB]",              "program_size_avg",        fmt=1, platforms=["Switch"]),
        _m("sw_threadstack","Avg(TotalThreadStackSize) [MB]",     "thread_stack_size_avg",   fmt=1, platforms=["Switch"]),
        _m("sw_threads",    "Avg(ThreadCount)",                   "thread_count_avg",        fmt=0, platforms=["Switch"]),
        _m("sw_mono_reserved", "Avg(MonoHeapReservedSize) [KB]",  "unity_mono_heap_reserved_avg", fmt=1, platforms=["Switch"]),
        _m("sw_mono_used",     "Avg(MonoHeapUsedSize) [KB]",      "unity_mono_heap_used_avg",     fmt=1, platforms=["Switch"]),
    ]),
    ("Memory Detail", [
        _m("md_native",   "Avg(NativePSS) [MB]",   "mem_native_pss_avg",   fmt=1, good="low"),
        _m("md_gfx",      "Avg(Gfx) [MB]",         "mem_gfx_avg",          fmt=1, good="low"),
        _m("md_gl",       "Avg(GL) [MB]",          "mem_gl_avg",           fmt=1, good="low"),
        _m("md_egl",      "Avg(EGL mtrack) [MB]",  "mem_egl_mmap_avg",     fmt=1, good="low"),
        _m("md_othermtrack", "Avg(Other mtrack) [MB]", "mem_other_mtrack_avg", fmt=1, good="low"),
        _m("md_java",     "Avg(JavaHeap) [MB]",    "mem_javaheap_avg",     fmt=1, good="low"),
        _m("md_java_max", "Peak(JavaHeap) [MB]",   "mem_javaheap_max",     fmt=1, good="low"),
        _m("md_dalvik",   "Avg(DalvikHeap) [MB]",  "mem_dalvikheap_avg",   fmt=1, good="low"),
        _m("md_dalvik_o", "Avg(DalvikOther) [MB]", "mem_dalvik_other_avg", fmt=1, good="low"),
        _m("md_so",       "Avg(.so mmap) [MB]",    "mem_so_mmap_avg",      fmt=1, good="low"),
        _m("md_unknown",  "Avg(Unknown) [MB]",     "mem_unknown_avg",      fmt=1, good="low"),
        _m("md_stack",    "Avg(Stack) [MB]",       "mem_stack_avg",        fmt=1, good="low"),
        _m("md_cursor",   "Avg(Cursor) [MB]",      "mem_cursor_avg",       fmt=1, good="low"),
        _m("md_swappss",  "Avg(TotalSwapPss) [MB]","mem_total_swap_pss_avg", fmt=1, good="low"),
        _m("md_art",      "Avg(.art mmap) [MB]",   "mem_art_mmap_avg",     fmt=1),
        _m("md_dex",      "Avg(.dex mmap) [MB]",   "mem_dex_mmap_avg",     fmt=1),
        _m("md_apk",      "Avg(.apk mmap) [MB]",   "mem_apk_mmap_avg",     fmt=1),
        _m("md_jar",      "Avg(.jar mmap) [MB]",   "mem_jar_mmap_avg",     fmt=1),
        _m("md_oat",      "Avg(.oat mmap) [MB]",   "mem_oat_mmap_avg",     fmt=1),
        _m("md_ttf",      "Avg(.ttf mmap) [MB]",   "mem_ttf_mmap_avg",     fmt=1),
        _m("md_ashmem",   "Avg(Ashmem) [MB]",      "mem_ashmem_avg",       fmt=1),
        _m("md_otherdev", "Avg(OtherDev) [MB]",    "mem_other_dev_avg",    fmt=1),
        _m("md_othermm",  "Avg(OtherMmap) [MB]",   "mem_other_mmap_avg",   fmt=1),
    ]),
    ("GPU", [
        _m("gpu_usage",  "Avg(GUsage) [%]",  "gpu_use_avg",    good="low", platforms=["Android", "HarmonyOS"]),
        _m("gpu_device", "Avg(Device) [%]",  "gpu_device_avg", good="low", platforms=["iOS"]),
        _m("gpu_render", "Avg(Render) [%]",  "gpu_render_avg", good="low", platforms=["iOS"]),
        _m("gpu_tiler",  "Avg(Tiler) [%]",   "gpu_tiler_avg",  good="low", platforms=["iOS"]),
        # 注：旧版这里还有一个 gpu_merged（Android GUsage / iOS Device 合并列），
        # 属于自造指标，新版目录不再提供；老模板通过 canonical_column_id 处理。
    ]),
    ("Network", [
        _m("net_recv",      "Avg(Recv) [KB/s]",     "net_recv_avg",         good="low"),
        _m("net_send",      "Avg(Send) [KB/s]",     "net_send_avg",         good="low"),
        _m("net_recv_sum",  "Sum(Recv) [KB]",       "net_recv_sum",         fmt=1, good="low"),
        _m("net_send_sum",  "Sum(Send) [KB]",       "net_send_sum",         fmt=1, good="low"),
        _m("net_recv_10m",  "Recv [KB/10min]",      "net_recv_pre_10m_avg", fmt=1, good="low"),
        _m("net_send_10m",  "Send [KB/10min]",      "net_send_pre_10m_avg", fmt=1, good="low"),
    ]),
    ("Render", [
        _m("draw_call",       "Avg(DrawCall)",  "draw_call_avg",       fmt=1, platforms=_WIN,
           desc="平均每帧 DrawCall 数"),
        _m("primitive_count", "Avg(Primitive)", "primitive_count_avg", fmt=0, platforms=_WIN,
           desc="平均每帧图元（Primitive）数"),
    ]),
    ("IO", [
        _m("io_read_cnt",   "Avg(IOReadCount)",      "io_read_opt_count_avg",  fmt=1, platforms=_WIN,
           desc="进程每秒 IO 读取次数"),
        _m("io_read_bytes", "Avg(IOReadBytes) [MB]", "io_read_bytes_avg",      fmt=2, good="low",
           platforms=_WIN, scale=_BYTES_TO_MB, desc="进程每秒 IO 读取字节数，换算为 MB"),
        _m("io_write_cnt",   "Avg(IOWriteCount)",      "io_write_opt_count_avg", fmt=1, platforms=_WIN,
           desc="进程每秒 IO 写入次数"),
        _m("io_write_bytes", "Avg(IOWriteBytes) [MB]", "io_write_bytes_avg",     fmt=2, good="low",
           platforms=_WIN, scale=_BYTES_TO_MB, desc="进程每秒 IO 写入字节数，换算为 MB"),
    ]),
    ("Process", [
        _m("thread_count", "Avg(ThreadCount)", "thread_count_avg", fmt=1, platforms=_WIN),
        _m("handle_count", "Avg(HandleCount)", "handle_count_avg", fmt=1, platforms=_WIN),
    ]),
    ("Power", [
        # PC（Windows）没有电池/屏幕亮度这些采集项，整组排除 Windows
        _m("pw_current",  "Avg(Current) [mA]",     "battery_current_avg", fmt=1, good="low", platforms=_NO_WIN),
        _m("pw_voltage",  "Avg(Voltage) [mV]",     "battery_voltage_avg", fmt=1, platforms=_NO_WIN),
        _m("pw_power",    "Avg(Power) [mW]",       "battery_power_avg",   fmt=1, good="low", platforms=_NO_WIN),
        _m("pw_sum",      "Sum(Battery) [mWh]",    "battery_power_sum",   fmt=1, good="low", platforms=_NO_WIN),
        _m("pw_fpower",   "FPower [mW/FPS]",       "frame_power",         good="low",
           desc="帧能耗 = 平均功率 / 平均帧率", platforms=_NO_WIN),
        _m("pw_level",    "Avg(BatteryLevel) [%]", "battery_level_avg",   fmt=1, platforms=_NO_WIN),
        _m("pw_bright",   "Avg(Brightness)",       "screen_brightness_avg", fmt=0, platforms=_NO_WIN),
        _m("pw_refresh",  "Avg(RefreshRate) [Hz]", "screen_refresh_rate_avg", fmt=0, platforms=_NO_WIN),
        _m("en_cpu",      "Energy CPU",            "cpu_energy",       good="low", platforms=["iOS"]),
        _m("en_gpu",      "Energy GPU",            "gpu_energy",       good="low", platforms=["iOS"]),
        _m("en_net",      "Energy Network",        "net_energy",       good="low", platforms=["iOS"]),
        _m("en_loc",      "Energy Location",       "location_energy",  good="low", platforms=["iOS"]),
        _m("en_display",  "Energy Display",        "display_energy",   good="low", platforms=["iOS"]),
        _m("en_overhead", "Energy Overhead",       "overhead_energy",  good="low", platforms=["iOS"]),
    ]),
    ("Temperature", [
        # Windows 的 GPU 温度按卡拆分（gpu_temp_avg_0/1…），走 wd: 动态列；
        # CTemp/BTemp/ThermalStatus 是移动端采集项，PC 报告没有
        _m("t_cpu",     "Avg(CTemp) [℃]",       "cpu_temp_avg",       fmt=1, good="low", platforms=_NO_WIN),
        _m("t_gpu",     "Avg(GTemp) [℃]",       "gpu_temp_avg",       fmt=1, good="low", platforms=_NO_WIN),
        _m("t_battery", "Avg(BTemp) [℃]",       "battery_temp_avg",   fmt=1, good="low", platforms=_NO_WIN),
        _m("t_thermal", "Avg(ThermalStatus)",   "thermal_status_avg", good="low", platforms=_NO_WIN),
    ]),
    ("Other", [
        _m("ios_ctx",     "Avg(CtxSwitch)",        "switch_avg",               fmt=0, platforms=["iOS"]),
        _m("ios_wakeup",  "Avg(Wakeups)",          "wakeup_avg",               fmt=0, platforms=["iOS"]),
        _m("ios_dread",   "Avg(DiskRead) [B/s]",   "ios_disk_read_bytes_avg",  fmt=0, platforms=["iOS"]),
        _m("ios_dwrite",  "Avg(DiskWrite) [B/s]",  "ios_disk_write_bytes_avg", fmt=0, platforms=["iOS"]),
    ]),
]

# 拍平成 id -> 定义 / id -> 分组，方便 O(1) 查询
METRICS: Dict[str, Dict[str, Any]] = {}
METRIC_GROUP: Dict[str, str] = {}
for _g, _items in GROUPS:
    for _it in _items:
        METRICS[_it["id"]] = _it
        METRIC_GROUP[_it["id"]] = _g

# ---------------------------------------------------------------------------
# 显式平台限制：哪些平台才有这组指标
#   · Memory Detail：Android（鸿蒙是另一套内存明细字段，走通用自适应 ad:）
#   · Normalized CPU：Android
#   · InterFrame：Android
#   · iOS 专属：Real/Xcode Memory、Device/Render/Tiler、Energy、CtxSwitch 等（定义里已标）
# ---------------------------------------------------------------------------
for _mid in [m for m, g in METRIC_GROUP.items() if g == "Memory Detail"]:
    METRICS[_mid]["platforms"] = ["Android"]
for _mid in [m for m in METRICS if m.startswith("ncpu_")]:
    METRICS[_mid]["platforms"] = ["Android"]
for _mid in ("inter_frame", "fps_interframe"):
    METRICS[_mid]["platforms"] = ["Android"]

# 旧版自造指标：允许 metric_def 识别（避免老模板 KeyError），但不出现在新目录，
# supports_platform 返回 False，template_for_platform 会把它们删掉。
LEGACY_METRICS: Dict[str, Dict[str, Any]] = {
    "gpu_merged": _m(
        "gpu_merged", "GPU利用率(Android GUsage / iOS Device) [%]",
        {"Android": "gpu_use_avg", "HarmonyOS": "gpu_use_avg",
         "iOS": "gpu_device_avg", "*": "gpu_use_avg"},
        good="low", desc="旧版合并列，新版已移除"),
}

INFO: Dict[str, Dict[str, Any]] = {i["id"]: i for i in INFO_ITEMS}
VERDICT: Dict[str, Dict[str, Any]] = {i["id"]: i for i in VERDICT_ITEMS}

# GPU Counter 的数量随设备/驱动而变，固定写在目录里不现实：
# 目录里只保留真实的统计原字段（gc:<原始字段名>）。
GPU_COUNTER_TAG = "_GpuCounterData_"
GC_PREFIX = "gc:"
# 旧版动态指标前缀：新版不再生成，只用于识别并迁移老模板
DYNAMIC_PREFIX = "d:"

# 平台无关的兜底默认列（不含 gpu_merged）。真正按平台取默认列请用 default_columns_for()。
DEFAULT_COLUMNS = [
    "info:case_name", "info:label", "info:device_model", "info:device", "info:platform", "info:tier", "info:duration",
    "fps_avg", "smooth", "fps_1low", "fps_min", "jank", "big_jank", "stutter",
    "cpu_app", "cpu_total", "mem_avg", "mem_peak",
    "v:verdict", "v:fails",
]

# ---------------------------------------------------------------------------
# 平台名归一化
# ---------------------------------------------------------------------------
_PLATFORM_ALIASES = {
    "pc": "Windows", "windows": "Windows",
    "android": "Android", "ios": "iOS",
    "harmonyos": "HarmonyOS", "harmony": "HarmonyOS",
    "switch": "Switch", "playstation": "PlayStation", "xbox": "Xbox",
}


def _norm_platform(value: Any) -> str:
    """平台名归一化：PC/Windows 统一成 Windows，大小写不敏感。"""
    s = str(value or "").strip()
    if not s:
        return ""
    return _PLATFORM_ALIASES.get(s.lower(), s)


# ---------------------------------------------------------------------------
# 数值判断
# ---------------------------------------------------------------------------
def _num(v: Any) -> Optional[float]:
    """宽松数值转换（表格取值用）：拒绝 bool，NaN/Inf 视为缺失，数字字符串可转。"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        f = float(v)
    else:
        try:
            f = float(str(v).strip())
        except (TypeError, ValueError):
            return None
    return f if math.isfinite(f) else None


def _strict_number(v: Any) -> Optional[float]:
    """严格数值（判断 available 用）：只认 int/float，拒绝 bool/字符串，必须是有限值。"""
    if v is None or isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def is_gpu_counter_key(key: str) -> bool:
    """判断一个统计字段是不是 GPU Counter（名字里带 _GpuCounterData_）。"""
    return GPU_COUNTER_TAG in key


def gpu_counter_label(key: str) -> str:
    """把原始字段名变成人能读的标题。

    例："GPU General_GpuCounterData_% Busy_avg" -> "[GPU General] % Busy (avg)"
    """
    head, _, rest = key.partition(GPU_COUNTER_TAG)
    name, _, agg = rest.rpartition("_")
    return "[%s] %s (%s)" % (head, name or rest, agg or "")


# ---------------------------------------------------------------------------
# Windows 每卡 GPU / 每磁盘动态列（wd:<原始字段名>）
#   GPU/磁盘数量随机器而变，固定写死在目录里不现实：
#   gpu_temp_avg_0/1、gpu_mem_dedicated_avg_0、disk_read_speed_avg_0、
#   AppGUsage3D(0)_avg_0 等。名称与单位照 PerfDog Web Windows 端：
#   GTemp0 [℃]、AppDedicated0 [MB]（原始字节 /1024/1024）、DiskRead0 [KB/s]。
# ---------------------------------------------------------------------------
WIN_DYN_PREFIX = "wd:"
_AGG_LABEL = {"avg": "Avg", "max": "Peak"}

_RE_WIN_GPU_TEMP = re.compile(r"^gpu_temp_(avg|max)_(\d+)$")
_RE_WIN_GPU_MEM = re.compile(
    r"^gpu_mem_(app_dedicated|app_shared|dedicated|shared)_(avg|max)_(\d+)$")
_RE_WIN_DISK = re.compile(r"^disk_(read_speed|write_speed|queue_length)_(avg|max)_(\d+)$")
_RE_WIN_GUSAGE = re.compile(r"^((?:App|Total)GUsage[^(]*)\((\d+)\)_(avg|max)_(\d+)$")
# 其它 GPU 架构/家族：NVIDIA(nv_)、AMD(amd_)、通用 3D 占用、无后缀通用 GPU。
# 名称与单位照 PerfDog Web Windows 端；这些字段原始值已是目标单位，不另行换算。
_RE_WIN_GPU_3D = re.compile(r"^gpu_(app|total)_usage_3d_(avg|max)_(\d+)$")
_RE_WIN_GPU_GENERIC = re.compile(r"^gpu_(used_mem|usage|temp)_(avg|max)(?:_(\d+))?$")
_RE_WIN_NV = re.compile(r"^nv_(used_memory|usage|temp|freq|used_memory_freq)_(avg|max)_(\d+)$")
_RE_WIN_AMD = re.compile(r"^amd_(used_memory|usage|temp|freq|used_memory_freq)_(avg|max)_(\d+)$")

_WIN_GPU_MEM_NAME = {"app_dedicated": "AppDedicated", "app_shared": "AppShared",
                     "dedicated": "Dedicated", "shared": "Shared"}
_WIN_DISK_NAME = {"read_speed": ("DiskRead", "KB/s"),
                  "write_speed": ("DiskWrite", "KB/s"),
                  "queue_length": ("DiskQueueLength", "")}
_WIN_GPU_3D_NAME = {"app": "AppGUsage3D", "total": "TotalGUsage3D"}
_WIN_GPU_GENERIC_NAME = {"used_mem": ("GMemory", "MB"), "usage": ("GUsage", "%"),
                         "temp": ("GTemp", "℃")}
# nv_/amd_ 各指标 -> (显示名, 单位)；NVIDIA 频率 GHz、AMD 频率 MHz（照 Web 端）
_WIN_NV_NAME = {"used_memory": ("NvUsedMemory", "MB"), "usage": ("NvUsage", "%"),
                "temp": ("NvTemp", "℃"), "freq": ("NvGpuClock", "GHz"),
                "used_memory_freq": ("NvUsedMemoryClock", "MHz")}
_WIN_AMD_NAME = {"used_memory": ("AMDUsedMemory", "MB"), "usage": ("AMDUsage", "%"),
                 "temp": ("AMDTemp", "℃"), "freq": ("AMDGpuClock", "MHz"),
                 "used_memory_freq": ("AMDUsedMemoryClock", "MHz")}


def windows_device_def(key: str) -> Optional[Dict[str, Any]]:
    """Windows 每卡/每磁盘原始统计字段 -> 列定义；不是这类字段返回 None。"""
    def _wd(label, unit, group, fmt=2, good="", scale=1):
        d = {"id": WIN_DYN_PREFIX + key, "label": label, "src": key, "unit": unit,
             "fmt": fmt, "good": good, "desc": key, "platforms": _WIN, "group": group}
        if scale != 1:
            d["scale"] = scale
        return d

    m = _RE_WIN_GPU_TEMP.match(key)
    if m:
        agg, n = m.groups()
        return _wd("%s(GTemp%s) [℃]" % (_AGG_LABEL[agg], n), "℃", "GPU",
                   fmt=1, good="low")
    m = _RE_WIN_GPU_MEM.match(key)
    if m:
        name, agg, n = m.groups()
        return _wd("%s(%s%s) [MB]" % (_AGG_LABEL[agg], _WIN_GPU_MEM_NAME[name], n),
                   "MB", "GPU", fmt=1, good="low", scale=_BYTES_TO_MB)
    m = _RE_WIN_DISK.match(key)
    if m:
        name, agg, n = m.groups()
        pretty, unit = _WIN_DISK_NAME[name]
        label = "%s(%s%s)" % (_AGG_LABEL[agg], pretty, n)
        if unit:
            label += " [%s]" % unit
        return _wd(label, unit, "Disk")
    m = _RE_WIN_GUSAGE.match(key)
    if m:
        engine, node, agg, gpu = m.groups()
        name = "%s(%s)" % (engine, node)
        if gpu != "0":
            name += " [GPU%s]" % gpu
        return _wd("%s(%s) [%%]" % (_AGG_LABEL[agg], name), "%", "GPU", good="low")
    m = _RE_WIN_GPU_3D.match(key)
    if m:
        kind, agg, n = m.groups()
        return _wd("%s(%s%s) [%%]" % (_AGG_LABEL[agg], _WIN_GPU_3D_NAME[kind], n),
                   "%", "GPU", good="low")
    m = _RE_WIN_NV.match(key)
    if m:
        metric, agg, n = m.groups()
        pretty, unit = _WIN_NV_NAME[metric]
        return _wd("%s(%s%s) [%s]" % (_AGG_LABEL[agg], pretty, n, unit),
                   unit, "GPU", fmt=1, good="low")
    m = _RE_WIN_AMD.match(key)
    if m:
        metric, agg, n = m.groups()
        pretty, unit = _WIN_AMD_NAME[metric]
        return _wd("%s(%s%s) [%s]" % (_AGG_LABEL[agg], pretty, n, unit),
                   unit, "GPU", fmt=1, good="low")
    m = _RE_WIN_GPU_GENERIC.match(key)
    if m:
        metric, agg, n = m.groups()
        pretty, unit = _WIN_GPU_GENERIC_NAME[metric]
        return _wd("%s(%s%s) [%s]" % (_AGG_LABEL[agg], pretty, n or "", unit),
                   unit, "GPU", fmt=1, good="low")
    return None


def is_windows_device_key(key: str) -> bool:
    """判断一个统计字段是不是 Windows 每卡 GPU / 每磁盘指标。"""
    return windows_device_def(key) is not None


# ---------------------------------------------------------------------------
# 通用「标签数据」动态列（td:<原始字段名>）
#   PerfDog 把主机(PS/Xbox)、自定义、流量、GPU 分组等数据用「头_标签_名_聚合」
#   的字段名承载（如 Foo_PlayStationData_Bar_avg）。标签种类会随平台/版本增加，
#   这里不写死清单：凡 _XxxData_ / _GpuGroup_ 这类标签都自动识别成 [头] 名 (聚合)，
#   以后出现新标签也能直接出列。GPU Counter 仍走 gc:（历史兼容）；线程 CPU 数量
#   会随进程洪水般增长、TableName 是字符串，二者不出列。
# ---------------------------------------------------------------------------
TD_PREFIX = "td:"
_TAG_RE = re.compile(r"^(.+?)_([A-Za-z][A-Za-z0-9]*Data|ThreadCpuUsage|GpuGroup|TableName)_(.+)$")
_TAG_GROUP = {"PlayStationData": "PlayStation", "XboxData": "Xbox",
              "CustomData": "Custom Data", "trafficData": "Traffic",
              "GpuGroup": "GPU Group"}
# GPU Counter 由 gc: 处理；线程 CPU/表名不出自适应列
_TAG_SKIP = {"GpuCounterData", "ThreadCpuUsage", "TableName"}


def tagged_def(key: str) -> Optional[Dict[str, Any]]:
    """「头_标签_名_聚合」字段 -> 标签动态列定义；非标签字段/跳过标签返回 None。"""
    m = _TAG_RE.match(key)
    if not m:
        return None
    head, tag, rest = m.groups()
    if tag in _TAG_SKIP:
        return None
    name, _, agg = rest.rpartition("_")
    if not name:
        name, agg = rest, ""
    label = "[%s] %s (%s)" % (head, name, agg) if agg else "[%s] %s" % (head, name)
    if tag in _TAG_GROUP:
        group = _TAG_GROUP[tag]
    else:
        group = _ad_pretty(tag[:-4] if tag.endswith("Data") else tag)
    return {"id": TD_PREFIX + key, "label": label, "src": key, "unit": "",
            "fmt": 2, "good": "", "desc": key, "platforms": None, "group": group}


def is_tagged_key(key: str) -> bool:
    """判断一个统计字段是不是通用标签数据（不含 gc: 的 GPU Counter）。"""
    return tagged_def(key) is not None


# ---------------------------------------------------------------------------
# 通用自适应动态列（ad:<原始字段名>）
#   设备/GPU 架构千差万别，不可能把每个字段都预先登记。凡是统计里出现的、
#   未被标准目录/wd:/gc: 认领的「真实有限数字」字段，只要不是内部噪声，
#   就自动按字段名生成可读列（聚合前缀 + 驼峰名 + 设备编号），并保守推断单位。
#   这样以后遇到没见过的 GPU 架构或新指标也能直接出列，不必再拿样本来手工适配。
# ---------------------------------------------------------------------------
AD_PREFIX = "ad:"
_AD_AGG = {"avg": "Avg", "max": "Peak", "min": "Min", "sum": "Sum",
           "median": "Median", "std": "Std", "var": "Var"}
_AD_AGG_RE = re.compile(r"^(.*?)_(avg|max|min|sum|median|std|var)(?:_(\d+))?$")
# 内部/字符串/逐线程逐核洪水/极差（max-min，非独立指标）：不出自适应列
_AD_NOISE_EXACT = {"id", "processstats", "ps_statistic", "xbox_statistic",
                   "playstation_statistic", "switch_statistic"}
_AD_NOISE_PREFIX = ("thread_cpu_", "string_")
# 逐核字段（cpu_core0_usage / cpu_freq_core0 / cpu_normalized_core0 …）是图表序列，
# 数量随核数洪水般增长，不进自适应列
_AD_NOISE_RE = re.compile(r"core\d+")
_AD_ACRONYM = {"gpu": "GPU", "cpu": "CPU", "io": "IO", "nv": "Nv", "amd": "AMD",
               "fps": "FPS", "mem": "Mem", "3d": "3D", "gl": "GL", "egl": "EGL",
               "os": "OS", "pc": "PC", "api": "API", "sdk": "SDK"}


def _ad_is_noise(key: str) -> bool:
    k = key.lower()
    if k in _AD_NOISE_EXACT or k.endswith("_statistic"):
        return True
    if "_delta_" in k or k.endswith("_delta"):
        return True
    # 标签数据里的线程 CPU（数量洪水）与表名（字符串）不出自适应列
    if "_threadcpuusage_" in k or "_tablename_" in k:
        return True
    if k.startswith(_AD_NOISE_PREFIX) or _AD_NOISE_RE.search(k):
        return True
    return False


def _ad_pretty(base: str) -> str:
    out = []
    for p in base.split("_"):
        if p:
            out.append(_AD_ACRONYM.get(p.lower(), p[:1].upper() + p[1:]))
    return "".join(out) or base


def _ad_unit(base: str) -> Tuple[str, float]:
    """保守推断单位：只对有明确语义的 token 换算，其余保留原值不标单位。"""
    toks = base.lower().split("_")
    if "bytes" in toks:
        return "MB", _BYTES_TO_MB
    if "temp" in toks or "temperature" in toks:
        return "℃", 1
    if "usage" in toks or "util" in toks or "utility" in toks:
        return "%", 1
    return "", 1


def _ad_group(base: str) -> str:
    b = base.lower()
    if b.startswith(("gpu", "nv_", "amd_")) or "_gpu" in b:
        return "GPU"
    if b.startswith("disk"):
        return "Disk"
    if b.startswith("cpu"):
        return "CPU"
    if b.startswith(("mem", "memory", "working", "private", "virtual", "heap",
                     "sys_avai", "avl_mem", "used_mem")):
        return "Memory"
    if b.startswith("io_"):
        return "IO"
    if b.startswith(("net", "network")):
        return "Network"
    if b.startswith(("thread", "handle")):
        return "Process"
    if b.startswith(("draw", "primitive")):
        return "Render"
    return "其他指标"


def adaptive_def(key: str) -> Optional[Dict[str, Any]]:
    """任意未登记数值字段 -> 自适应列定义；噪声字段返回 None。

    只做「字段名形状」判断，是否已被标准目录认领取决于 build_catalog 的上下文。
    """
    # GPU Counter / 通用标签数据各有专属动态族，自适应不重复认领
    if not key or is_gpu_counter_key(key) or is_tagged_key(key) or _ad_is_noise(key):
        return None
    m = _AD_AGG_RE.match(key)
    if m:
        base, agg, idx = m.groups()
        agg_label = _AD_AGG[agg]
    else:
        base, agg_label, idx = key, "", None
    if not base:
        return None
    name = _ad_pretty(base) + (idx or "")
    unit, scale = _ad_unit(base)
    label = ("%s(%s)" % (agg_label, name)) if agg_label else name
    if unit:
        label += " [%s]" % unit
    d = {"id": AD_PREFIX + key, "label": label, "src": key, "unit": unit,
         "fmt": 2, "good": "", "desc": key, "platforms": None,
         "group": _ad_group(base)}
    if scale != 1:
        d["scale"] = scale
    return d


def is_adaptive_key(key: str) -> bool:
    """判断一个统计字段能否生成通用自适应列（仅看形状，不含噪声）。"""
    return adaptive_def(key) is not None


def source_keys(mdef: Dict[str, Any]) -> List[str]:
    """这个指标实际读了哪些 PerfDog 统计字段。"""
    src = mdef.get("src")
    if isinstance(src, str):
        return [src]
    if isinstance(src, dict):
        return sorted(set(src.values()))
    if isinstance(src, tuple):
        return list(src[1])
    return []


def _source_keys_for(mdef: Dict[str, Any], platform: str) -> List[str]:
    """按当前平台选出要读的统计字段（平台字典优先精确匹配，其次 "*"）。"""
    src = mdef.get("src")
    if isinstance(src, str):
        return [src]
    if isinstance(src, dict):
        key = src.get(platform) or src.get("*")
        return [key] if key else []
    if isinstance(src, tuple) and src and src[0] == "sum":
        return list(src[1])
    return []


# 目录里登记的所有统计字段：旧动态列迁移时靠它反查标准指标 id
_SRC_EXACT: Dict[str, str] = {}
for _mid, _mdef in METRICS.items():
    for _k in source_keys(_mdef):
        _SRC_EXACT.setdefault(_k, _mid)

# 旧版 d:<统计字段> 到标准统计字段的精确别名。
# 只放「确实同义」的映射；对不上的旧列一律移除，不猜。
LEGACY_SRC_ALIAS: Dict[str, str] = {
    # iOS 能耗：旧动态字段名和标准字段顺序相反
    "energy_cpu_avg": "cpu_energy",
    "energy_gpu_avg": "gpu_energy",
    "energy_display_avg": "display_energy",
    "energy_location_avg": "location_energy",
    "energy_network_avg": "net_energy",
    "energy_overhead_avg": "overhead_energy",
    # iOS 其他：旧动态名 vs 标准字段
    "ios_ctx_switch_avg": "switch_avg",
    "ios_wakeup_avg": "wakeup_avg",
    "ios_disk_read_bytes_avg": "ios_disk_read_bytes_avg",
    "ios_disk_write_bytes_avg": "ios_disk_write_bytes_avg",
    # CPU 归一化：旧动态名 vs 标准字段
    "cpu_normalized_app_avg": "nmd_cpu_app_avg",
    "cpu_normalized_app_le_60_avg": "nmd_cpu_app_le_60_avg",
    "cpu_normalized_app_le_80_avg": "nmd_cpu_app_le_80_avg",
    "cpu_normalized_total_avg": "nmd_cpu_avg",
    "cpu_normalized_total_le_60_avg": "nmd_cpu_le_60_avg",
    "cpu_normalized_total_le_80_avg": "nmd_cpu_le_80_avg",
    # 其它旧动态字段与标准字段同义
    "frame_time_avg": "ftime_avg",
    "one_percent_low_avg": "fps_1_percent_low",
    # 内存：名字里多/少了音节的几个
    "memory_java_heap_avg": "mem_javaheap_avg",
    "memory_dalvik_heap_avg": "mem_dalvikheap_avg",
    "memory_egl_mtrack_avg": "mem_egl_mmap_avg",
    "memory_available_avg": "mem_avai_avg",
    "memory_real_avg": "mem_real_avg",
    "memory_virtual_avg": "mem_virtual_avg",
    "memory_xcode_avg": "mem_xcode_avg",
}


def _legacy_target(src: str) -> Optional[str]:
    """旧动态字段名 -> 标准统计字段名；只做存在性校验过的精确替换。"""
    if src in LEGACY_SRC_ALIAS:
        return LEGACY_SRC_ALIAS[src]
    if src.startswith("memory_"):
        cand = "mem_" + src[len("memory_"):]
        if cand in _SRC_EXACT:
            return cand
    if src.startswith("cpu_normalized_"):
        cand = "nmd_cpu_" + src[len("cpu_normalized_"):]
        if cand in _SRC_EXACT:
            return cand
    return None


def _canonical_any(mid: str) -> Optional[str]:
    """把列 id 归一成标准 id（不考虑平台限制）。无法归一返回 None。"""
    if not isinstance(mid, str) or not mid:
        return None
    if mid in METRICS or mid in LEGACY_METRICS:
        return mid
    if mid.startswith(GC_PREFIX):
        return mid if mid[len(GC_PREFIX):] else None
    if mid.startswith(WIN_DYN_PREFIX):
        key = mid[len(WIN_DYN_PREFIX):]
        return mid if is_windows_device_key(key) else None
    if mid.startswith(TD_PREFIX):
        key = mid[len(TD_PREFIX):]
        return mid if is_tagged_key(key) else None
    if mid.startswith(AD_PREFIX):
        key = mid[len(AD_PREFIX):]
        return mid if is_adaptive_key(key) else None
    if mid.startswith(DYNAMIC_PREFIX):
        src = mid[len(DYNAMIC_PREFIX):]
        if not src:
            return None
        # 旧 GPU Counter：无论 gc: 还是 d:，统一成 gc:<原始字段>
        if is_gpu_counter_key(src) or src.startswith("dyn_GPU_"):
            return GC_PREFIX + src
        if is_windows_device_key(src):
            return WIN_DYN_PREFIX + src
        if is_tagged_key(src):
            return TD_PREFIX + src
        target = _legacy_target(src)
        if target and target in _SRC_EXACT:
            return _SRC_EXACT[target]
        if src in _SRC_EXACT:
            return _SRC_EXACT[src]
        if is_adaptive_key(src):
            return AD_PREFIX + src
        return None
    return None


def _allowed_platforms(mdef: Dict[str, Any]) -> List[str]:
    return [_norm_platform(p) for p in (mdef.get("platforms") or [])]


# 老 Windows 模板里的移动端内存列 -> Windows 专属内存列（语义对应，避免老模板列被清空）
WINDOWS_LEGACY_ID = {
    "mem_avg": "win_ws_avg", "mem_peak": "win_ws_peak",
    "virt_avg": "win_vb_avg", "virt_peak": "win_vb_peak",
    "avail_avg": "win_avail_avg", "avail_max": "win_avail_peak",
}


def supports_platform(mid: str, platform: str) -> bool:
    """这个列 id 是否属于指定平台的标准目录。"""
    p = _norm_platform(platform)
    if isinstance(mid, str) and (mid in INFO or mid in VERDICT):
        return True
    if isinstance(mid, str) and mid.startswith(GC_PREFIX):
        return bool(mid[len(GC_PREFIX):])
    if isinstance(mid, str) and mid.startswith(WIN_DYN_PREFIX):
        return p == "Windows" and is_windows_device_key(mid[len(WIN_DYN_PREFIX):])
    if isinstance(mid, str) and mid.startswith(TD_PREFIX):
        return is_tagged_key(mid[len(TD_PREFIX):])
    if isinstance(mid, str) and mid.startswith(AD_PREFIX):
        return is_adaptive_key(mid[len(AD_PREFIX):])
    if isinstance(mid, str) and mid.startswith(DYNAMIC_PREFIX):
        c = _canonical_any(mid)
        return bool(c) and c != mid and supports_platform(c, p)
    if not isinstance(mid, str) or mid not in METRICS:
        return False
    allowed = _allowed_platforms(METRICS[mid])
    if not allowed:
        return True
    return bool(p) and p in allowed


def canonical_column_id(mid: str, platform: str) -> Optional[str]:
    """老模板列 id -> 新目录规范 id；不属于该平台/无法归一的返回 None（应删除）。"""
    p = _norm_platform(platform)
    if isinstance(mid, str) and (mid in INFO or mid in VERDICT):
        return mid
    # 老 Windows 模板里的移动端内存列 -> Windows 专属内存列
    if p == "Windows" and isinstance(mid, str) and mid in WINDOWS_LEGACY_ID:
        return WINDOWS_LEGACY_ID[mid]
    # 旧版的合并 GPU 列按平台拆回真实指标（新目录本身不再提供 gpu_merged）
    if mid == "gpu_merged":
        if p in ("Android", "HarmonyOS"):
            return "gpu_usage"
        if p == "iOS":
            return "gpu_device"
        return None
    c = _canonical_any(mid)
    if not c:
        return None
    if c.startswith(GC_PREFIX):
        return c
    if c.startswith(WIN_DYN_PREFIX):
        return c if p == "Windows" else None
    if c.startswith(TD_PREFIX):
        return c
    if c.startswith(AD_PREFIX):
        return c
    if p == "Windows" and c in WINDOWS_LEGACY_ID:
        c = WINDOWS_LEGACY_ID[c]
    if c in LEGACY_METRICS:
        return None                     # 旧自造指标不进入新目录
    if not supports_platform(c, p):
        return None
    return c


def metric_def(mid: str) -> Optional[Dict[str, Any]]:
    """按列 id 取定义。

    标准指标直接返回；旧 d:/gc: 先归一化，归一不到标准指标的返回 None
    （storage.sanitize_template 会据此把旧动态列清掉）。
    """
    if not isinstance(mid, str) or not mid:
        return None
    if mid in METRICS:
        return METRICS[mid]
    if mid in LEGACY_METRICS:
        return LEGACY_METRICS[mid]
    if mid.startswith(GC_PREFIX):
        key = mid[len(GC_PREFIX):]
        if not key:
            return None
        return {"id": mid, "label": gpu_counter_label(key), "src": key, "unit": "",
                "fmt": 2, "good": "", "desc": key, "platforms": None,
                "group": "GPU Counter"}
    if mid.startswith(WIN_DYN_PREFIX):
        return windows_device_def(mid[len(WIN_DYN_PREFIX):])
    if mid.startswith(TD_PREFIX):
        return tagged_def(mid[len(TD_PREFIX):])
    if mid.startswith(AD_PREFIX):
        return adaptive_def(mid[len(AD_PREFIX):])
    if mid.startswith(DYNAMIC_PREFIX):
        c = _canonical_any(mid)
        if not c or c == mid:
            return None
        return metric_def(c)
    return None


def group_of(mid: str) -> str:
    """列 id -> 所属分组（Excel 分组表头配色、网页弹窗分组都用它）。"""
    if mid in INFO:
        return "基础信息"
    if mid in VERDICT:
        return "判定"
    if isinstance(mid, str) and mid.startswith(WIN_DYN_PREFIX):
        wd = windows_device_def(mid[len(WIN_DYN_PREFIX):])
        return wd["group"] if wd else "Other"
    if isinstance(mid, str) and mid.startswith(TD_PREFIX):
        td = tagged_def(mid[len(TD_PREFIX):])
        return td["group"] if td else "Other"
    if isinstance(mid, str) and mid.startswith(AD_PREFIX):
        ad = adaptive_def(mid[len(AD_PREFIX):])
        return ad["group"] if ad else "Other"
    if isinstance(mid, str) and (mid.startswith(DYNAMIC_PREFIX) or mid.startswith(GC_PREFIX)):
        c = _canonical_any(mid)
        if c and c != mid:
            return group_of(c)
        return "GPU Counter" if str(mid).startswith(GC_PREFIX) else "Other"
    return METRIC_GROUP.get(mid, "Other")


def metric_value(mdef: Dict[str, Any], stats: Dict[str, Any], platform: str) -> Optional[float]:
    """从某一份统计里取出这个指标的值；取不到返回 None（而不是 0）。

    None 和 0 是两回事——0 是「测到了 0」，None 是「没这个数据」。
    sum 类型（Avg(FPS+InterFrame)）要求每一项都有值，缺一项就整体缺失，
    绝不拿另一半凑一个假数。
    scale（如 CPU 频率 Hz->GHz、显存/IO 字节->MB）在取到真实值后再换算。
    """
    src = mdef.get("src")
    v = None
    if isinstance(src, str):
        v = _num(stats.get(src))
    elif isinstance(src, dict):
        key = src.get(platform) or src.get("*")
        v = _num(stats.get(key)) if key else None
    elif isinstance(src, tuple) and src and src[0] == "sum":
        vals = [_num(stats.get(k)) for k in src[1]]
        if not any(x is None for x in vals):
            v = sum(vals)
    if v is None:
        return None
    scale = mdef.get("scale", 1)
    return v * scale if scale != 1 else v


def _stat_dicts(rep: Any):
    """遍历一份报告的所有统计数据：整场(All) + 每个 Label。"""
    allstats = getattr(rep, "all_stats", None)
    if allstats:
        yield allstats
    for lab in getattr(rep, "labels", None) or []:
        st = lab.get("stats") if isinstance(lab, dict) else getattr(lab, "stats", None)
        if st:
            yield st


def _has_finite(mdef: Dict[str, Any], stats: Dict[str, Any], platform: str) -> bool:
    """这个统计里该指标是否「真实存在有限数字」（严格：0 有效，bool/NaN/Inf/字符串无效）。"""
    src = mdef.get("src")
    if isinstance(src, tuple) and src and src[0] == "sum":
        # sum 需要所有分量都有值，否则算不出真实结果
        return all(_strict_number(stats.get(k)) is not None for k in src[1])
    return any(_strict_number(stats.get(k)) is not None
               for k in _source_keys_for(mdef, platform))


# ---------------------------------------------------------------------------
# 目录构建：严格单平台
# ---------------------------------------------------------------------------
def build_catalog(reports: Iterable[Any] = (), platform: str = "") -> Dict[str, Any]:
    """生成「参数显示设置」弹窗需要的目录（严格单平台）。

    reports 里的平台必须一致；显式传 platform 时只统计该平台的报告。
    没有报告也可以传 platform，返回该平台的标准目录（available 全为空）。
    """
    reps = [r for r in (reports or []) if r is not None]
    explicit = _norm_platform(platform)

    rep_plats = []
    for r in reps:
        p = _norm_platform(getattr(r, "platform", ""))
        if p:
            rep_plats.append(p)

    if explicit:
        plat = explicit
        reps = [r for r in reps if _norm_platform(getattr(r, "platform", "")) == plat]
    else:
        uniq = sorted(set(rep_plats))
        if len(uniq) > 1:
            raise ValueError("报告包含多个平台（%s），请指定 platform" % "、".join(uniq))
        if not uniq:
            raise ValueError("无法确定平台，请指定 platform")
        plat = uniq[0]

    # 预先把每份报告的统计字典收好，下面 availability 会反复用
    stats_list = [st for r in reps for st in _stat_dicts(r)]

    def avail_for(mdef: Dict[str, Any]) -> List[str]:
        ok = any(_has_finite(mdef, st, plat) for st in stats_list)
        return [plat] if ok else []

    groups: List[Dict[str, Any]] = []
    groups.append({"name": "基础信息", "items": [
        {"id": i["id"], "label": i["label"], "available": [plat], "desc": ""}
        for i in INFO_ITEMS]})

    for gname, items in GROUPS:
        out_items = []
        for it in items:
            if not supports_platform(it["id"], plat):
                continue
            out_items.append({
                "id": it["id"], "label": it["label"], "unit": it["unit"], "good": it["good"],
                "desc": it["desc"], "platforms": it["platforms"],
                "available": avail_for(it),
                "keys": source_keys(it),
            })
        if out_items:
            groups.append({"name": gname, "items": out_items})

    # 动态部分：GPU Counter(gc:) + Windows 每卡 GPU/每磁盘(wd:) + 通用自适应(ad:)。
    # 已被本平台标准目录认领的字段不再重复出动态列。
    claimed = {k for mid, m in METRICS.items() if supports_platform(mid, plat)
               for k in source_keys(m)}
    counter_avail: Dict[str, set] = {}
    win_avail: Dict[str, set] = {}
    tagged_avail: Dict[str, set] = {}
    ad_avail: Dict[str, set] = {}
    for st in stats_list:
        for key, val in st.items():
            if _strict_number(val) is None:
                continue
            if is_gpu_counter_key(key):
                counter_avail.setdefault(key, set()).add(plat)
            elif plat == "Windows" and is_windows_device_key(key):
                win_avail.setdefault(key, set()).add(plat)
            elif is_tagged_key(key):
                tagged_avail.setdefault(key, set()).add(plat)
            elif (key not in claimed and key not in _SRC_EXACT
                  and key not in LEGACY_SRC_ALIAS and _legacy_target(key) is None
                  and not is_windows_device_key(key) and is_adaptive_key(key)):
                ad_avail.setdefault(key, set()).add(plat)

    def _merge_group(name, items, collapsed=False):
        """动态列并入同名已有分组，避免重复组；没有则新建。"""
        for g in groups:
            if g["name"] == name:
                g["items"].extend(items)
                if collapsed:
                    g["collapsed"] = True
                return
        g = {"name": name, "items": items}
        if collapsed:
            g["collapsed"] = True
        groups.append(g)

    def _dyn_item(d, avail):
        return {"id": d["id"], "label": d["label"], "unit": d["unit"],
                "good": d["good"], "desc": d["desc"], "platforms": d["platforms"],
                "available": sorted(avail), "keys": [d["src"]]}

    # Windows 每卡 GPU / 每磁盘（名称/单位见 windows_device_def）
    for gname in ("GPU", "Disk"):
        items = [_dyn_item(windows_device_def(k), win_avail[k])
                 for k in sorted(win_avail) if windows_device_def(k)["group"] == gname]
        if items:
            _merge_group(gname, items, collapsed=True)
    # 通用标签数据（主机/自定义/流量/GPU 分组及未来新标签）：按标签分组并入
    tag_groups: Dict[str, List] = {}
    for k in sorted(tagged_avail):
        td = tagged_def(k)
        tag_groups.setdefault(td["group"], []).append(_dyn_item(td, tagged_avail[k]))
    for gname in sorted(tag_groups):
        _merge_group(gname, tag_groups[gname], collapsed=True)
    # 通用自适应：按推断分组并入（其它指标排最后），未知字段也能直接出列
    ad_groups: Dict[str, List] = {}
    for k in sorted(ad_avail):
        ad = adaptive_def(k)
        ad_groups.setdefault(ad["group"], []).append(_dyn_item(ad, ad_avail[k]))
    for gname in sorted(ad_groups, key=lambda n: (n == "其他指标", n)):
        _merge_group(gname, ad_groups[gname], collapsed=True)
    if counter_avail:
        _merge_group("GPU Counter", [
            {"id": GC_PREFIX + key, "label": gpu_counter_label(key), "unit": "", "good": "",
             "desc": key, "platforms": None, "available": sorted(avail), "keys": [key]}
            for key, avail in sorted(counter_avail.items())], collapsed=True)

    groups.append({"name": "判定", "items": [
        {"id": i["id"], "label": i["label"], "available": [plat], "desc": ""}
        for i in VERDICT_ITEMS]})

    return {"platform": plat, "platforms": [plat], "groups": groups,
            "default_columns": default_columns_for(plat)}


def default_columns_for(platform: str = "") -> List[str]:
    """某平台建议的默认列：GPU / 内存列按平台替换，其余用通用默认。"""
    p = _norm_platform(platform)
    cols: List[str] = [
        "info:case_name", "info:label", "info:device_model", "info:device", "info:platform",
    ]
    # 移动端才默认显示连接方式；PC / 主机没有“有线无线”这个区分需求
    if p in ("Android", "iOS", "HarmonyOS"):
        cols.append("info:connection")
    cols += [
        "info:tier", "info:duration",
        "fps_avg", "smooth", "fps_1low", "fps_min", "jank", "big_jank", "stutter",
        "cpu_app", "cpu_total",
    ]
    if p in ("Android", "HarmonyOS"):
        cols += ["gpu_usage", "mem_avg", "mem_peak"]
    elif p == "iOS":
        # 用户原来的默认就是 Avg(Memory)/Peak(Memory)，不要偷换成 RealMemory
        cols += ["gpu_device", "mem_avg", "mem_peak"]
    elif p == "Windows":
        # PC 内存看 WorkingSet（PerfDog Web Windows 端口径）
        # 设备型号列已显示显卡；默认再带上 CPU/SoC，硬件信息一目了然
        cols += ["info:soc", "win_ws_avg", "win_ws_peak"]
    else:
        cols += ["mem_avg", "mem_peak"]
    cols += ["v:verdict", "v:fails"]

    out: List[str] = []
    for c in cols:
        if c in out:
            continue
        if c in INFO or c in VERDICT or supports_platform(c, p):
            out.append(c)
    return out


def template_for_platform(tpl: Dict[str, Any], platform: str) -> Dict[str, Any]:
    """把模板适配到指定平台（深拷贝，不改原模板）。

    · columns：旧 d:/gc: 归一化；不适用该平台/无法归一的列删除；去重
    · rules  ：指标不适用则删除；scope=platform:其它平台 的规则删除；
               本平台 scope 统一成规范平台名
    · tiers / styles / 其它字段原样保留
    """
    p = _norm_platform(platform)
    out = copy.deepcopy(tpl or {})
    out["platform"] = p

    cols: List[str] = []
    for c in out.get("columns") or []:
        cid = canonical_column_id(c, p)
        if cid and cid not in cols:
            cols.append(cid)
    out["columns"] = cols or default_columns_for(p)

    rules: List[Dict[str, Any]] = []
    for r in out.get("rules") or []:
        if not isinstance(r, dict):
            continue
        r2 = copy.deepcopy(r)
        metric = canonical_column_id(str(r2.get("metric", "")), p)
        if not metric:
            continue
        scope = str(r2.get("scope") or "all")
        if scope.startswith("platform:"):
            sp = _norm_platform(scope.split(":", 1)[1])
            if sp != p:
                continue
            scope = "platform:" + p
        r2["metric"] = metric
        r2["scope"] = scope
        rules.append(r2)
    out["rules"] = rules

    out.setdefault("tiers", [])
    out.setdefault("styles", {})
    return out
