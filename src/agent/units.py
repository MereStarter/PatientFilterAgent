"""单位规范化（SQL 模式与文本病历模式共用）。

条款自然语言里常写 `mmHg` / `kg/m²`，而数据库 observations.units 使用
`mm[Hg]` / `kg/m2`。裁决器的单位检查必须比较规范化后的值，否则
LLM 解析文本得到 `mmHg` 时会被误判为「单位不符 → insufficient」。
"""
from __future__ import annotations

import re
from typing import Optional

_ALIASES = {
    "mmhg": "mm[Hg]",
    "mm[hg]": "mm[Hg]",
    "mm hg": "mm[Hg]",
    "kg/m2": "kg/m2",
    "kg/m²": "kg/m2",
    "kg/m^2": "kg/m2",
    "kg/m 2": "kg/m2",
    "%": "%",
    "percent": "%",
    "year": "year",
    "years": "year",
    "岁": "year",
    "周岁": "year",
}


def normalize_unit(value) -> Optional[str]:
    """把常见单位别名规范化为 DB 中的写法；无法识别时原样返回（去空白）。"""
    if value is None:
        return None
    s = re.sub(r"\s+", " ", str(value)).strip()
    if not s:
        return None
    return _ALIASES.get(s.lower(), s)
