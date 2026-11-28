# -*- coding: utf-8 -*-
"""设备型号代码 → 可读机型名。

PerfDog 的 Android 报告只返回 `device`/`device_details.Device Name` 这样的型号
代码（例如 V2196A），没有 marketing name；iOS 的 `device` 一般已经是
`iPhone 17` 这样的可读名。这里只维护「已确认」的代码映射，查不到时调用方
保留原始代码，不根据 case_name 或序列号猜测。

新增机型时直接补充 MODEL_NAMES；用户也可以在「机型别名」里覆盖本表。
"""

from typing import Dict

MODEL_NAMES: Dict[str, str] = {
    # 用户现有报告里实际出现、已从报告名/公开机型信息确认的代码
    "V2196A": "iQOO Neo6",
    "V2183A": "vivo X80",
    "2509FPN0BC": "Xiaomi 17 Pro Max",
    "24031PN0DC": "Xiaomi 14 Ultra",
    # 可继续补充；例如：
    # "V2505A": "vivo ...",
}


def friendly_model(raw: str) -> str:
    """返回可读机型名；未收录时原样返回，绝不猜测。"""
    name = (raw or "").strip()
    if not name:
        return ""
    return MODEL_NAMES.get(name, name)
