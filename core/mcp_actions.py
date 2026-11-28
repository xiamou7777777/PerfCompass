"""PerfDog 官方分享和 Web 展示模板。不是工作台本地的分享快照或 Excel 模板。"""

import math
import re
from typing import Any, Dict

from perfdog_mcp import McpAuthError, McpError, McpToolError

from .fetch import check
from .parse import UUID_RE

_MAX_REPORTS = 50
_MAX_I32 = 2147483647
_DEFAULT_EXPIRY_MINUTES = 1440


def _field(name, label, input_type, required=False, **limits) -> Dict[str, Any]:
    return dict(name=name, label=label, type=input_type, required=required, **limits)


def _action(tool, title, description, fields, confirmation=None) -> Dict[str, Any]:
    entry: Dict[str, Any] = dict(id=tool, title=title, description=description, category='分享与模板', fields=fields)
    if confirmation:
        entry['confirmation'] = confirmation
    return entry


def _template_fields(configs=False):
    fields = [_field('keyword', '匹配关键字', 'text', True, maxLength=120),
              _field('package_name', '匹配包名', 'text', True, maxLength=256)]
    if configs:
        fields.append(_field('configs', 'Web 指标展示配置', 'json', True))
    return fields


ACTION_TOOLS: Dict[str, Dict[str, Any]] = {
    'create_compare': _action(
        'create_compare', '创建官方对比分享',
        '在 PerfDog 创建多报告对比链接，默认需要访问密码且有效期为 24 小时。',
        [_field('report_ids', '无分享密码的报告 UUID 列表', 'json'),
         _field('password_reports', '需密码访问的报告列表', 'json', secret=True),
         _field('need_pass', '用访问密码保护新链接', 'boolean', default=True),
         _field('expire_time', '有效期（分钟，仅密码分享；≤0 不到期）', 'integer',
                min=-2147483648, max=_MAX_I32)],
        '这会在 PerfDog 创建分享链接。未启用密码时链接可公开访问；请确认您有权分享这些报告。',
    ),
    'gen_snapshot': _action(
        'gen_snapshot', '生成 PerfDog Web 快照',
        '在 PerfDog 生成报告的 Web 快照；可按 Label ID 隐藏部分场景，不是本地只读快照。',
        [_field('report_id', '报告 UUID', 'uuid', True),
         _field('hide_labels', '隐藏的 Label ID（逗号分隔）', 'text', maxLength=2048)],
        '这会在 PerfDog 生成可通过链接访问的 Web 快照。当前接口不提供密码或有效期，请确认报告可以分享。',
    ),
    'custom_template_query': _action(
        'custom_template_query', '查询 PerfDog Web 展示模板',
        '查询对应包名和关键字的官方 Web 指标展示设置，不影响工作台本地 Excel 模板。', _template_fields()),
    'custom_template_set': _action(
        'custom_template_set', '设置 PerfDog Web 展示模板',
        '按包名和关键字设置官方 Web 指标展示配置（name / tip / referenceValue / btb）。',
        _template_fields(configs=True), '这会更新 PerfDog Web 的展示配置，可能覆盖该包名和关键字下已有设置。'),
    'custom_template_delete': _action(
        'custom_template_delete', '删除 PerfDog Web 展示模板',
        '删除对应包名和关键字的官方 Web 展示配置，不删除报告或本地 Excel 模板。',
        _template_fields(), '这会删除指定包名和关键字的 PerfDog Web 展示配置，请确认选择正确。'),
}


def _uuid(value):
    if not isinstance(value, str) or not UUID_RE.fullmatch(value.strip()):
        raise ValueError('报告 ID 必须是完整的 UUID')
    return value.strip().lower()


def _text(value, label, limit):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ValueError('%s须填写 1–%d 个字符' % (label, limit))
    value = value.strip()
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError('%s不能含控制字符' % label)
    return value


def _optional_list(value, label):
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > _MAX_REPORTS:
        raise ValueError('%s必须是数组，最多 %d 项' % (label, _MAX_REPORTS))
    return value


def _compare_args(args) -> Dict[str, Any]:
    plain = [_uuid(value) for value in _optional_list(args.get('report_ids'), '报告 UUID 列表')]
    protected = []
    for item in _optional_list(args.get('password_reports'), '需密码访问的报告列表'):
        if not isinstance(item, dict) or set(item) != {'report_id', 'pwd'}:
            raise ValueError('密码报告的每项只允许 report_id 和 pwd')
        pwd = item['pwd']
        if (not isinstance(pwd, str) or not pwd.strip() or len(pwd) > 256
                or any(ord(char) < 32 or ord(char) == 127 for char in pwd)):
            raise ValueError('报告分享密码不能为空，且不得超过 256 字符或包含控制字符')
        protected.append({'report_id': _uuid(item['report_id']), 'pwd': pwd})
    ids = plain + [item['report_id'] for item in protected]
    if not 2 <= len(ids) <= _MAX_REPORTS:
        raise ValueError('每次分享对比需要 2–%d 份报告' % _MAX_REPORTS)
    if len(ids) != len(set(ids)):
        raise ValueError('同一份报告不能同时出现在多个位置')

    need_pass = args.get('need_pass', True)
    if not isinstance(need_pass, bool):
        raise ValueError('是否保护新链接必须是布尔值')
    expiry = args.get('expire_time')
    if expiry is not None and (type(expiry) is not int or not -2147483648 <= expiry <= _MAX_I32):
        raise ValueError('分享有效期必须是整数分钟')
    if expiry is not None and not need_pass:
        raise ValueError('只有密码分享可以指定有效期')
    outgoing: Dict[str, Any] = dict(report_ids=plain, password_reports=protected, need_pass=need_pass)
    if need_pass:
        outgoing['expire_time'] = _DEFAULT_EXPIRY_MINUTES if expiry is None else expiry
    return outgoing


def _hide_labels(value):
    if value is None or value == '':
        return ''
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError('隐藏场景必须是逗号分隔的数字 ID')
    labels = value.replace('，', ',').split(',') if value.strip() else []
    if len(labels) > 200:
        raise ValueError('一次最多指定 200 个隐藏场景')
    parsed = []
    for raw in labels:
        text = raw.strip()
        if not re.fullmatch(r'[0-9]{1,10}', text) or not 0 <= int(text) <= _MAX_I32:
            raise ValueError('隐藏场景必须是逗号分隔的数字 ID')
        parsed.append(str(int(text)))
    return ','.join(dict.fromkeys(parsed))


def _template_configs(value) -> list:
    if not isinstance(value, list) or not 1 <= len(value) <= 200:
        raise ValueError('Web 指标展示配置必须包含 1–200 项')
    configs, names = [], set()
    for item in value:
        if not isinstance(item, dict) or set(item) - {'name', 'tip', 'referenceValue', 'btb'}:
            raise ValueError('展示配置每项只允许 name、tip、referenceValue、btb')
        name = _text(item.get('name'), '指标名', 120)
        if name in names:
            raise ValueError('展示配置不能包含重复指标')
        names.add(name)
        row: Dict[str, Any] = {'name': name}
        for key in ('tip', 'referenceValue', 'btb'):
            if key not in item:
                continue
            cell = item[key]
            # MCP 对配置项开放 JSON 字段；保留基础值的类型，不把 0、false 转成空值。
            if isinstance(cell, str) and len(cell) <= 1024:
                row[key] = cell
            elif cell is None or isinstance(cell, bool):
                row[key] = cell
            elif isinstance(cell, int) and abs(cell) <= 9007199254740991:
                row[key] = cell
            elif isinstance(cell, float) and math.isfinite(cell):
                row[key] = cell
            else:
                raise ValueError('配置项 %s 须为有限数值、布尔值、空值或不超过 1024 字符的文本' % key)
        configs.append(row)
    return configs


def _without_report_passwords(value: Any, secrets) -> Any:
    # 返回新分享密码属于工具功能，但不能把用户输入的原报告密码原样回显。
    if isinstance(value, str):
        return '[已隐藏]' if value in secrets else value
    if isinstance(value, list):
        return [_without_report_passwords(item, secrets) for item in value]
    if isinstance(value, dict):
        return {key: _without_report_passwords(item, secrets) for key, item in value.items()}
    return value


def run_action(client, tool: str, args: dict, *, confirmed: Any = False) -> Dict[str, Any]:
    """单次调用，不缓存、不重试写入；输入只允许相应工具清单中的字段。"""
    if not isinstance(tool, str) or tool not in ACTION_TOOLS:
        raise ValueError('不支持该分享或模板操作')
    entry = ACTION_TOOLS[tool]
    if entry.get('confirmation') and confirmed is not True:
        raise ValueError('该操作会改变 PerfDog 数据；请先确认')
    if not isinstance(args, dict) or set(args) - {field['name'] for field in entry['fields']}:
        raise ValueError('包含不受支持的操作参数')

    outgoing: Dict[str, Any]
    if tool == 'create_compare':
        vendor_tool, outgoing = 'perfdog_create_compare', _compare_args(args)
    elif tool == 'gen_snapshot':
        vendor_tool = 'perfdog_gen_snapshot'
        outgoing = dict(report_id=_uuid(args.get('report_id')), hide_labels=_hide_labels(args.get('hide_labels')))
    else:
        action = {'custom_template_set': 1, 'custom_template_query': 2, 'custom_template_delete': 3}[tool]
        vendor_tool = 'perfdog_custom_template'
        outgoing = dict(action=action, keyword=_text(args.get('keyword'), '匹配关键字', 120),
                        package_name=_text(args.get('package_name'), '匹配包名', 256))
        if action == 1:
            outgoing['configs'] = _template_configs(args.get('configs'))

    secrets = {item['pwd'] for item in outgoing.get('password_reports', [])}
    try:
        result = check(client.call(vendor_tool, **outgoing), vendor_tool)
    except McpAuthError:
        if secrets:
            raise McpAuthError('PerfDog Token 无效或已过期') from None
        raise
    except McpToolError:
        if secrets:
            raise McpToolError('PerfDog 未能创建对比，请核对报告权限和分享密码') from None
        raise
    except McpError:
        if secrets:
            raise McpError('PerfDog 请求失败，未能确认分享是否创建；请先在 PerfDog 核对，不要直接重试') from None
        raise
    return _without_report_passwords(result, secrets) if secrets else result
