"""高级工作台的 PerfDog MCP 只读契约。

页面取同一份字段清单，但真正的权限边界仍为服务端白名单。这里不缓存结果，
分享密码只进入这一次调用，既不参与公用缓存也不影响已有导出链路。
"""

import json
import math
import re
from collections.abc import Mapping
from copy import deepcopy

from perfdog_mcp import McpError, McpToolError

from .fetch import check
from .parse import UUID_RE

MAX_ID = 2147483647
MAX_CIDS = 50
MAX_COMPARE = 20  # 本地响应体上限保护，不代表上游限制。
DETAIL_WINDOW = 120


def _field(name, label, kind='text', required=False, **limits):
    return dict(name=name, label=label, type=kind, required=required, **limits)


def _choice(number, label):
    return {'value': number, 'label': label}


_PLATFORMS = [_choice(i, label) for i, label in enumerate(
    ['Android', 'iOS', 'Switch', 'Windows', 'PlayStation', 'Xbox', 'Harmony'], 1)]
_CASE_TYPES = [_choice(1, '普通'), _choice(2, 'Pro'), _choice(3, '网络')]
_PLATFORM = _field('platform', '平台', 'select', choices=_PLATFORMS)
_CASE_TYPE = _field('case_type', '用例类型', 'select', choices=_CASE_TYPES)
_TASK = _field('task_id', '任务 ID', 'integer', min=1, max=MAX_ID)
_REPORT = _field('report_id', '报告 UUID', 'uuid', True, maxLength=36)
_PASSWORD = _field('password', '报告分享密码', 'password', maxLength=256,
                   help='仅密码分享的报告需要；不保存。')
_METRICS = _field('metrics', '指标名', maxLength=2000, help='逗号分隔；留空取默认范围。')
_THRESHOLDS = _field('thresholds', '统计阈值覆盖', 'json', maxLength=8192,
                     help='按照 PerfDog 支持的指标和阈值字段输入 JSON 对象，不确定时留空。')
_START = _field('start_sec', '起始秒', 'number', min=0, max=MAX_ID)
_END = _field('end_sec', '结束秒', 'number', min=0, max=MAX_ID)
_SHOTS = _field('include_screenshots', '包含截图', 'boolean',
                help='请求同时附带最多 5 张截图，报告没有截图时仍会返回数据。')
_DROP = (
    _field('target_metric', '目标指标', maxLength=120, help='默认 fps。'),
    _field('drop_threshold_percent', '下降阈值（%）', 'number', min=0, max=100, help='默认 15。'),
    _field('min_drop_duration_ms', '最短持续时间（毫秒）', 'integer', min=1, max=MAX_ID, help='默认 1000。'),
)
_SEARCH = (
    _PLATFORM, _TASK, _CASE_TYPE,
    _field('project_name', '项目名', maxLength=300),
    _field('case_name', '报告名（模糊搜索）', maxLength=300),
    _field('package_name', '应用包名', maxLength=300),
    _field('devices', '设备', maxLength=1000, help='多个值用逗号分隔。'),
    _field('app_versions', '应用版本', maxLength=1000, help='多个值用逗号分隔。'),
    _field('version_codes', '版本号', maxLength=1000, help='多个值用逗号分隔。'),
    _field('cpu_types', 'CPU 型号', maxLength=1000, help='多个值用逗号分隔。'),
    _field('gpu_types', 'GPU 型号', maxLength=1000, help='多个值用逗号分隔。'),
    _field('os_versions', '操作系统版本', maxLength=1000, help='多个值用逗号分隔。'),
)

CAPABILITIES = {}


def _register(id_, category, title, description, *fields):
    CAPABILITIES[id_] = dict(id=id_, category=category, title=title, description=description,
                            fields=list(fields))


_register('list_tasks', '报告检索', '任务列表', '查看当前连接账号的任务与关联报告。')
_register('search_cases', '报告检索', '搜索报告 Case', '按平台、任务和设备等条件检索报告，返回报告 UUID。',
          *_SEARCH, _field('page_no', '页码', 'integer', min=1, max=MAX_ID),
          _field('page_size', '每页条数', 'integer', min=1, max=100),
          _field('sort_type', '排序方式（PerfDog 编号）', 'integer', min=0, max=MAX_ID))
_register('get_filter_options', '报告检索', '查询可用筛选值', '查看指定平台可用于报告检索的版本、设备、CPU、GPU 和系统版本。',
          dict(_PLATFORM, required=True), _TASK, _CASE_TYPE,
          *[field for field in _SEARCH if field['name'] in {'project_name', 'package_name', 'devices', 'app_versions'}])
_register('list_projects', '报告检索', '按设备聚合报告', '按指定条件查询项目，将报告按设备型号分组。', *_SEARCH)
_register('resolve_report_id', '报告检索', '旧 Case ID 换码', '把历史数字 Case ID 转成报告 UUID；填写单个或批量之一。',
          _field('cid', '单个数字 Case ID', 'integer', min=1, max=MAX_ID),
          _field('cids', '批量数字 Case ID', 'json', maxLength=4096,
                 help='例如 [123, 456]，最多 50 项；重复项按首次出现去重。'), _PASSWORD)
_register('get_metrics', '统计与场景', '可用指标', '查看报告实际有数据的指标名，用于配置时序或诊断。', _REPORT, _PASSWORD)
_register('get_report_data', '统计与场景', '报告统计与异常', '查看报告元数据、统计、趋势、相关性与异常点。',
          _REPORT, _METRICS, _THRESHOLDS, _PASSWORD)
_register('list_labels', '统计与场景', '场景及统计', '查询 Label 时间范围，可按名称筛选并附带统计；All 表示整场。',
          _REPORT, _field('label', '场景名称', maxLength=256), _field('include_statistics', '包含场景统计', 'boolean'),
          _THRESHOLDS, _PASSWORD)
_register('compare_reports', '统计与场景', '多报告指标对比', '比较 2–20 份报告的指标数据，不生成分享链接，也不自动给出结论。',
          _field('report_configs', '要比较的报告', 'json', True, maxLength=12000,
                 help='每项包含 report_id 和显示 name；共用密码不同时请拆开查询。'), _METRICS, _PASSWORD)
_register('get_time_series', '时序与诊断', '指标时序', '查询降采样的指标走势；可按间隔或最大点数控制返回数据量。',
          _REPORT, _METRICS,
          _field('sample_interval_ms', '采样间隔（毫秒）', 'integer', min=1, max=MAX_ID),
          _field('max_points', '最大点数', 'integer', min=1, max=10000, help='PerfDog 默认 500，本地上限 10,000。'),
          _SHOTS, _PASSWORD)
_register('get_time_range_detail', '时序与诊断', '指定时间段明细', '最多查询 120 秒的点级明细与统计。',
          _REPORT, _START, dict(_END, help='留空时查询起始秒之后最多 120 秒。'), _METRICS, _SHOTS, _PASSWORD)
_register('get_drop_context', '时序与诊断', '下降区间', '查找目标指标下降的时间段，并汇总关联指标统计和相关性。',
          _REPORT, *_DROP, _PASSWORD)
_register('analyze_root_cause', '时序与诊断', '根因候选', '按相关性与负载变化给出候选评分，不等于确定因果。',
          _REPORT, *_DROP, _START, _END, _PASSWORD)


def manifest():
    """构建可公开展示的字段清单；不含用户状态或秘密。"""
    return deepcopy(list(CAPABILITIES.values()))


def _integer(value, label):
    # 排除 bool、浮点数和科学计数法，防止把小数或真假值默认为 ID。
    if type(value) is int:
        return value
    if isinstance(value, str) and re.fullmatch(r'[+-]?[0-9]{1,12}', value.strip()):
        return int(value)
    raise ValueError(f'{label}必须是整数')


def _uuid(value, label):
    if not isinstance(value, str) or not UUID_RE.fullmatch(value.strip()):
        raise ValueError(f'{label}必须是完整的报告 UUID')
    return value.strip().lower()


def _bounded_json(value, label, limit):
    try:
        if isinstance(value, str):
            if len(value) > limit:
                raise ValueError()
            value = json.loads(value)
        packed = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        if len(packed) > limit:
            raise ValueError()
    except (ValueError, TypeError, RecursionError) as exc:
        raise ValueError(f'{label}不是有效的 JSON，或超出 {limit} 字符') from exc
    return value


def _validate(field, value):
    kind, label = field['type'], field['label']
    if kind == 'uuid':
        return _uuid(value, label)
    if kind in {'integer', 'select'}:
        value = _integer(value, label)
        if kind == 'select' and value not in {item['value'] for item in field['choices']}:
            raise ValueError(f'{label}不在可用范围内')
    elif kind == 'number':
        try:
            if isinstance(value, bool):
                raise ValueError()
            value = float(value)
            if not math.isfinite(value):
                raise ValueError()
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f'{label}必须是有限数值') from exc
    elif kind == 'boolean':
        if not isinstance(value, bool):
            raise ValueError(f'{label}必须是布尔值')
        return value
    elif kind == 'json':
        return _bounded_json(value, label, field['maxLength'])
    else:
        if not isinstance(value, str) or len(value) > field['maxLength'] or '\0' in value:
            raise ValueError(f'{label}必须是最多 {field["maxLength"]} 字符的文本')
        return value if kind == 'password' else value.strip()
    if ('min' in field and value < field['min']) or ('max' in field and value > field['max']):
        raise ValueError(f'{label}超出允许范围')
    return value


def _extra_constraints(operation, args):
    if operation == 'resolve_report_id':
        if ('cid' in args) == ('cids' in args):
            raise ValueError('请填写单个或批量数字 Case ID 之一')
        if 'cids' in args:
            original = args['cids']
            if not isinstance(original, list) or not 1 <= len(original) <= MAX_CIDS:
                raise ValueError('批量换码需要 1–50 个 Case ID')
            numbers = [_integer(value, 'Case ID') for value in original]
            if any(not 1 <= value <= MAX_ID for value in numbers):
                raise ValueError('Case ID 超出允许范围')
            # PerfDog 批量接收字符串数组；单个参数沿用项目已有 int 契约。
            args['cids'] = list(dict.fromkeys(str(value) for value in numbers))
    if operation == 'compare_reports':
        records = args['report_configs']
        if not isinstance(records, list) or not 2 <= len(records) <= MAX_COMPARE:
            raise ValueError('需要 2–20 份报告进行比较')
        configs = []
        seen = set()
        for record in records:
            if not isinstance(record, dict) or set(record) != {'report_id', 'name'}:
                raise ValueError('每份报告必须且只能填写 report_id 和 name')
            identifier = _uuid(record['report_id'], '报告 UUID')
            name = record['name']
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120 or '\0' in name:
                raise ValueError('报告显示名称必须为 1–120 字符')
            if identifier in seen:
                raise ValueError('不能重复选择同一份报告')
            seen.add(identifier)
            configs.append({'report_id': identifier, 'name': name.strip()})
        # Tool schema 此字段是字符串，不是顶层 JSON 数组。
        args['report_configs'] = json.dumps(configs, ensure_ascii=False)
    if 'thresholds' in args:
        if not isinstance(args['thresholds'], dict):
            raise ValueError('统计阈值覆盖必须是 JSON 对象')
        args['thresholds'] = json.dumps(args['thresholds'], ensure_ascii=False, separators=(',', ':'))
    if operation == 'get_time_range_detail':
        start = args.get('start_sec', 0)
        args.setdefault('end_sec', min(start + DETAIL_WINDOW, MAX_ID))
        if args['end_sec'] > start + DETAIL_WINDOW:
            raise ValueError('指定时间段不能超过 120 秒')
    if 'end_sec' in args and args['end_sec'] <= args.get('start_sec', 0):
        raise ValueError('结束秒必须大于起始秒')


def validate_args(operation, argument_mapping):
    """校验并生成线上参数；HTTP 入口可在初始化网络连接之前调用。"""
    operation_data = CAPABILITIES.get(operation) if isinstance(operation, str) else None
    if not operation_data:
        raise ValueError('不支持此 PerfDog 只读操作')
    if not isinstance(argument_mapping, Mapping):
        raise ValueError('PerfDog 工具参数必须是对象')
    fields = {f['name']: f for f in operation_data['fields']}
    if set(argument_mapping) - set(fields):
        raise ValueError('包含当前 PerfDog 工具不支持的参数')
    args = {}
    for name, field in fields.items():
        value = argument_mapping.get(name)
        if value is None or value == '' or (field['type'] != 'password' and isinstance(value, str) and not value.strip()):
            if field['required']:
                raise ValueError(f'请填写{field["label"]}')
            continue
        args[name] = _validate(field, value)
    _extra_constraints(operation, args)
    return args


def run(client, operation, argument_mapping):
    """验证并执行一条已登记的只读请求；不开放通用工具转发。"""
    args = validate_args(operation, argument_mapping)
    wire = 'perfdog_' + operation
    try:
        if args.get('include_screenshots'):
            result = client.call_tool(wire, args, include_image_content=True)
        else:
            result = client.call(wire, **args)
        if (isinstance(result, dict) and result.get('success') is False
                and not (result.get('message') or result.get('msg')) and isinstance(result.get('error'), str)):
            # 部分网关版本使用 error 而不是 message 表示同一种 MCP 业务错误。
            result = dict(result, message=result['error'])
        return check(result, wire)
    except (McpError, McpToolError) as exc:
        password = args.get('password')
        # 上游可能在解析错误中回显参数；不把报告分享密码带入 UI 或日志。
        if password and password in str(exc):
            raise type(exc)(str(exc).replace(password, '***')) from None
        raise
