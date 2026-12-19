"""步骤⑤ 判定（adjudicate）：基于条款文本 + 证据表逐条给出状态（LLM）。

status 语义（CONTRACT §4）：met = 条款 text 的陈述成立；对 exclusion 条款 met = 命中排除条件。
not_met = 陈述不成立；expired = 有记录但超出时间窗；insufficient = 证据不足（需补件）。
"""
from __future__ import annotations

import json
from typing import Any

from .llm import LLMClient
from .state import Adjudication, Criterion, Evidence, Intent

TASK_MARK = "任务类型: adjudicate"
_SYSTEM = "你是临床研究入组预筛的裁决员。只输出一个 JSON 对象，不要解释、不要 Markdown。"
ALLOWED = ("met", "not_met", "expired", "insufficient")

_TEMPLATE = """{mark}

请判断下面这条临床研究条款对该患者的状态，只输出 JSON：{{"status": "...", "reason": "..."}}

【条款】
criterion_id: {cid}
kind: {kind}
text: {text}
time_window: {tw}
value_filter: {vf}
aggregate: {agg}

【检索到的证据（共 {n} 条，JSON 数组）】
{ev}

【status 只能取以下之一】
- "met": 条款 text 的陈述成立。（对 exclusion 条款，met 表示命中排除条件）
- "not_met": 证据表明条款的陈述不成立。
- "expired": 有相关记录但不在时间窗内。
- "insufficient": 没有记录足以判断（证据不足，需要补件）。

【规则】
- 证据数组为空：status 必须是 "insufficient"。
- 证据非空：严格依据条款文本和证据判断，不要臆测。
- aggregate=latest 且有多条记录时，按条款规则取最新一条（date 最大；同日 observation_id 最大）再判断。
- reason 用中文，不超过 80 字。

【输出示例】
{{"status": "met", "reason": "2026-10-14 收缩压 130 < 140 且满足时间窗"}}
"""


def _row_for_prompt(e: Evidence) -> dict[str, Any]:
    """取证据里对判定最有用的字段（优先 extra 原始行）。"""
    base: dict[str, Any] = {}
    if e.extra:
        base.update({k: v for k, v in e.extra.items() if v is not None})
    for k in ("code", "description", "value", "value_numeric", "units", "date"):
        v = getattr(e, k)
        if v is not None and k not in base:
            base[k] = v
    if "row_ref" not in base:
        base["row_ref"] = e.row_ref
    return base


def _fmt_evidence(ev: list[Evidence]) -> list[dict[str, Any]]:
    rows = [_row_for_prompt(e) for e in ev]
    return rows


def adjudicate_criterion(criterion: Criterion, intent: Intent, evidence: list[Evidence],
                          llm: LLMClient) -> Adjudication:
    rows = _fmt_evidence(evidence)
    prompt = _TEMPLATE.format(
        mark=TASK_MARK,
        cid=criterion.criterion_id,
        kind=criterion.kind,
        text=criterion.text,
        tw=intent.time_window,
        vf=intent.value_filter,
        agg=intent.aggregate,
        n=len(rows),
        ev=json.dumps(rows, ensure_ascii=False),
    )
    messages = [
        {"role": "system", "content": _SYSTEM},
        {"role": "user", "content": prompt},
    ]
    data: Any = None
    for _ in range(2):
        try:
            data = llm.chat_json(messages, temperature=0.0, max_tokens=250)
            if isinstance(data, dict) and data.get("status") in ALLOWED:
                break
        except (ValueError, KeyError):
            pass
        messages.append({"role": "user", "content": '只输出 JSON：{"status": "met|not_met|expired|insufficient", "reason": "..."}'})
    if not isinstance(data, dict) or data.get("status") not in ALLOWED:
        # 兜底：无证据 → insufficient；有证据但不合法 → 保守地视为 insufficient（由覆盖门校验）
        status = "insufficient" if not evidence else "insufficient"
        return Adjudication(criterion_id=criterion.criterion_id, status=status,
                            reason="(adjudicate fallback) 模型输出不可解析，保守判定为资料不足")
    return Adjudication(
        criterion_id=criterion.criterion_id,
        status=data["status"],
        reason=str(data.get("reason") or "")[:200],
    )


def missing_doc_text(criterion: Criterion) -> str:
    return f"需补件以判定 {criterion.criterion_id}：{criterion.text}"
