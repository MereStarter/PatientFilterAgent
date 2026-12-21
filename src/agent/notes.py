"""自由文本病历（notes）输入模式：读多份临床文书 → 抽证据 → 三态判定。

数据侧交付：`data/p1_clinical_text_dev/{notes,registration}/<patient_id>/*.txt`
（仅 `.txt` 为 Agent 输入；manifest.json / provenance.json 属评估侧，本模块**不读取**）。

与 SQL 模式共用同一套三态语义与契约输出（CONTRACT §4）：
- 步骤 ① 拆条 / ② 概念落地：`build_semantic_plan()`（text-only 协议由 LLM 从 text 解析
  predicate / time_window / search_terms，再由术语表落地编码）；
- 检索：确定性读取该患者全部 notes + registration 文书，覆盖账本 exhaustive=true
  （文本可见 = 手上全部病历文书）；
- 证据抽取（LLM，1 次/患者）：按条款返回原文行级候选证据（file / quote / date / value / units）；
- 证据校验（确定性，防幻觉）：quote 必须**逐字**命中文件（空白归一化后匹配）、日期须出现在
  文件或等于文书日期、数值/文本值须出现在 quote 中、quote 须含概念关键词；不通过即丢弃；
- 判定：年龄按文书 "NN y/o" + 文书日期算可行区间；数值/文本值/诊断存在性/用药到期复用
  `deterministic_adjudicate`（与 SQL 模式同一实现）；无证据且穷尽 → 按三态规则给
  insufficient（数值类）或 not_met（诊断/操作存在性）。
- 证据输出：row_ref = "<file>:L<line>"，extra 保留 file/line/quote/date。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Optional

from .coverage import compute_decision, missing_docs
from .deterministic import deterministic_adjudicate
from .llm import LLMClient
from .loop import CriterionPlan, PlanResult
from .state import Adjudication, Coverage, Criterion, Evidence
from .units import normalize_unit

TASK_MARK = "任务类型: notes_extract"
_SYSTEM = "你是临床研究入组预筛系统的病历文书证据抽取器。只输出一个 JSON 对象，不要解释、不要 Markdown。"

CATEGORY_TABLE = {
    "demographic": "patients",
    "condition": "conditions",
    "medication": "medications",
    "observation": "observations",
    "procedure": "procedures",
    "temporal": "encounters",
}
RECORD_TABLE = {
    "observation": "observations",
    "condition": "conditions",
    "medication": "medications",
    "procedure": "procedures",
    "demographic": "patients",
    "encounter": "encounters",
}
_STOP_TOKENS = {
    "disorder", "finding", "ratio", "and", "for", "the", "with", "per", "age",
    "sex", "oral", "tablet", "extended", "release", "mg", "ml", "hr",
}

_TEMPLATE = """{mark}

你是临床研究入组预筛系统的病历文书证据抽取器。只输出一个 JSON 对象，不要解释、不要 Markdown。

【筛查基准日】as_of: {as_of}

【待判定条款】
{criteria_block}

注意：每条条款的 [解析提示] 只是程序对 text 的初步解析，一切以条款 text 为准。

【患者病历文书】（每行以 [L行号] 开头，行号从 1 开始；FILE 头给出路径与文书日期）
{corpus}

【抽取要求】
1. 对每条条款，抽出文书中与该条款**临床概念**相关的全部记录行（不是只抽满足阈值的）。
   例：条款问“最新一次收缩压是否≥140”，就列出文中所有收缩压测量（含更早日期的）；
   条款问是否记录过某诊断，就列出出现该诊断名的原文行；条款问某药处方，就列出该药的用药订单行；
   条款问主要保险回答，就列出 registration 文书中的保险答复行。
2. 每条 evidence 对象字段：
   - "file": 与 FILE 头完全一致的路径字符串
   - "quote": 从该文件中逐字复制的原文片段（不得改写、不得用省略号、不要跨行拼接；应包含数值/日期/诊断名等关键信息）
   - "line": 该片段起始行号（与 [L行号] 一致）
   - "date": 该证据对应的日期 YYYY-MM-DD。注意：形如
     "Earlier chart excerpt (2022-10-30): SBP 149.0 mmHg" 的测量日期是括号内的 2022-10-30，
     而不是文书开头/文件名上的文书日期；文书当天记录的测量用文书日期。
   - "record_type": "observation" | "condition" | "medication" | "procedure"
   - "description": 简短英文描述
   - "value": 原始值字符串（如 "138.0" 或 "Medicare"），没有则 null
   - "value_numeric": 数值（没有则 null）
   - "units": 单位（如 "mmHg"、"kg/m2"），没有则 null
3. 只允许抽取文书里明确写出的内容，不得推测或编造；找不到任何相关记录时 evidence 为 []。
4. 对年龄类条款不需要抽 evidence（程序会自动从文书的 "NN y/o" / "NN-year-old" 与文书日期推算）。

【输出 JSON 结构】
{{"criteria": {{"<criterion_id>": {{"evidence": [ ... ]}}, ...}}}}
"""


@dataclass
class NoteDoc:
    path: str     # 相对 notes 根目录，如 "notes/<pid>/01_...txt"
    kind: str     # "notes" | "registration"
    date: str     # 文书日期 YYYY-MM-DD
    text: str


# ---------------------------------------------------------------------------
# 文书读取（确定性；只读 .txt）
# ---------------------------------------------------------------------------


def list_note_patients(notes_dir: str | Path) -> list[str]:
    root = Path(notes_dir) / "notes"
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir()
                  if p.is_dir() and any(p.glob("*.txt")))


def _file_date(path: Path, text: str) -> str:
    m = re.search(r"(\d{4}-\d{2}-\d{2})", path.name)
    if m:
        return m.group(1)
    m = re.search(r"(\d{4}-\d{2}-\d{2})", text)
    return m.group(1) if m else ""


def load_patient_docs(notes_dir: str | Path, patient_id: str) -> list[NoteDoc]:
    """读取患者全部文本文书（notes + registration）。"""
    root = Path(notes_dir)
    docs: list[NoteDoc] = []
    for kind in ("notes", "registration"):
        folder = root / kind / patient_id
        if not folder.is_dir():
            continue
        for f in sorted(folder.glob("*.txt")):
            text = f.read_text(encoding="utf-8")
            docs.append(NoteDoc(path=f"{kind}/{patient_id}/{f.name}", kind=kind,
                                date=_file_date(f, text), text=text))
    docs.sort(key=lambda d: (d.kind != "notes", d.date, d.path))
    return docs


def format_corpus(docs: list[NoteDoc]) -> str:
    parts: list[str] = []
    for d in docs:
        parts.append(f"===== FILE: {d.path} | date {d.date} =====")
        for i, line in enumerate(d.text.splitlines(), 1):
            parts.append(f"[L{i}] {line}")
    return "\n".join(parts)


def _describe_code(terminology, code: str, code_system: str) -> str:
    try:
        rows = terminology.search(code, code_system=code_system, limit=1)
    except Exception:  # noqa: BLE001
        rows = []
    for r in rows:
        if r.get("code") == code:
            return str(r.get("description") or "")
    return ""


def build_criteria_block(plans: list[CriterionPlan], terminology=None) -> str:
    lines: list[str] = []
    for p in plans:
        c = p.criterion
        lines.append(f"- {c.criterion_id} [{c.kind}/{c.category}] {c.text}")
        lines.append(f"  解析提示: predicate={p.intent.predicate}; time_window={c.time_window or p.intent.time_window}")
        if terminology is not None:
            hints: list[str] = []
            if p.intent.search_terms:
                hints.append(" / ".join(p.intent.search_terms))
            for code, sys_ in p.concept.codes:
                desc = _describe_code(terminology, code, sys_)
                hints.append(f"{desc} [{sys_} {code}]" if desc else f"[{sys_} {code}]")
            if hints:
                lines.append("  术语提示: " + " | ".join(hints))
    return "\n".join(lines)


def build_extract_prompt(plans: list[CriterionPlan], docs: list[NoteDoc],
                         as_of: str, terminology=None) -> str:
    return _TEMPLATE.format(
        mark=TASK_MARK,
        as_of=as_of,
        criteria_block=build_criteria_block(plans, terminology),
        corpus=format_corpus(docs),
    )


def extract_notes_evidence(plans: list[CriterionPlan], docs: list[NoteDoc],
                           llm: LLMClient, as_of: str, terminology=None) -> dict[str, list[dict]]:
    """LLM 一次抽取全部条款的候选证据；解析失败重试一次，再失败返回 {}。"""
    prompt = build_extract_prompt(plans, docs, as_of, terminology)
    messages = [
        {"role": "system", "content": _SYSTEM},
        {"role": "user", "content": prompt},
    ]
    data: Any = None
    for _ in range(2):
        try:
            data = llm.chat_json(messages, temperature=0.0, max_tokens=8000)
            if isinstance(data, dict) and isinstance(data.get("criteria"), dict):
                break
        except (ValueError, KeyError):
            pass
        messages.append({
            "role": "user",
            "content": '只输出 JSON：{"criteria": {"<criterion_id>": {"evidence": [...]}, ...}}',
        })
    out: dict[str, list[dict]] = {}
    if isinstance(data, dict) and isinstance(data.get("criteria"), dict):
        for cid, item in data["criteria"].items():
            if isinstance(item, dict) and isinstance(item.get("evidence"), list):
                out[str(cid)] = [e for e in item["evidence"] if isinstance(e, dict)]
    return out


# ---------------------------------------------------------------------------
# 证据校验（确定性）
# ---------------------------------------------------------------------------


def _norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def _locate_quote(text: str, quote: str) -> Optional[tuple[str, int]]:
    """在文书中按空白归一化逐字定位 quote；返回 (原文片段, 起始行号)。"""
    q = _norm_ws(quote)
    if len(q) < 4:
        return None
    pattern = r"\s+".join(re.escape(tok) for tok in q.split(" "))
    m = re.search(pattern, text)
    if not m:
        return None
    raw = text[m.start():m.end()]
    line = text.count("\n", 0, m.start()) + 1
    return raw, line


def _concept_keywords(plan: CriterionPlan, terminology) -> set[str]:
    kws: set[str] = set()
    for t in plan.intent.search_terms:
        for tok in re.findall(r"[a-z][a-z0-9]{2,}", str(t).lower()):
            kws.add(tok)
    for code, sys_ in plan.concept.codes:
        desc = _describe_code(terminology, code, sys_) if terminology is not None else ""
        for tok in re.findall(r"[a-z][a-z0-9]{2,}", desc.lower()):
            if tok not in _STOP_TOKENS:
                kws.add(tok)
    if "systolic" in kws or "pressure" in kws:
        kws.update({"sbp", "blood pressure"})
    if "hypertension" in kws:
        kws.add("hypertens")
    return kws


def _date_ok(date_str: str, doc: NoteDoc, as_of: str) -> bool:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_str or ""):
        return False
    if as_of and date_str > as_of:
        return False
    return date_str == doc.date or date_str in doc.text


def verify_evidence(plan: CriterionPlan, raw_items: list[dict],
                    docs: list[NoteDoc], terminology, as_of: str) -> list[Evidence]:
    """把 LLM 候选证据校验为 Evidence；任何一项对不上原文即丢弃。"""
    by_path = {d.path: d for d in docs}
    by_suffix = {d.path.split("/", 1)[-1]: d for d in docs}
    criterion = plan.criterion
    pred = criterion.predicate or {}
    field = pred.get("field")
    kws = _concept_keywords(plan, terminology) if field not in ("age",) else set()
    out: list[Evidence] = []
    seen: set[tuple] = set()

    for idx, raw in enumerate(raw_items):
        file_ = str(raw.get("file") or "").strip()
        quote = str(raw.get("quote") or "")
        doc = by_path.get(file_) or by_path.get(file_.replace("\\", "/"))
        if doc is None and "/" not in file_:
            doc = by_suffix.get(file_)
        if doc is None:
            # 路径写错/缺失时，在全部文书中按逐字 quote 定位（仍须原文命中）
            for cand in docs:
                if _locate_quote(cand.text, quote):
                    doc = cand
                    break
        if doc is None:
            continue
        loc = _locate_quote(doc.text, quote)
        if loc is None:
            continue
        raw_quote, line = loc

        # 日期：优先用 LLM 给的证据日期；不合法/未在文件出现时从 quote 中的日期推断，再退文书日期
        d = str(raw.get("date") or "").strip()
        if not _date_ok(d, doc, as_of):
            m = re.search(r"\d{4}-\d{2}-\d{2}", raw_quote)
            cand_date = m.group(0) if m else ""
            if cand_date and _date_ok(cand_date, doc, as_of):
                d = cand_date
            elif doc.date and _date_ok(doc.date, doc, as_of):
                d = doc.date
            else:
                continue

        rtype = str(raw.get("record_type") or "").strip().lower()
        table = RECORD_TABLE.get(rtype) or CATEGORY_TABLE.get(criterion.category, "observations")

        # 概念相关性（非年龄条款）：quote 必须含概念关键词之一
        if field != "age" and kws:
            ql = raw_quote.lower()
            if not any(k in ql for k in kws):
                continue

        value = raw.get("value")
        value_str = str(value).strip() if value is not None and str(value).strip() else None
        num = raw.get("value_numeric")
        if num is not None and not isinstance(num, (int, float)):
            try:
                num = float(str(num))
            except ValueError:
                num = None
        if num is not None:
            numbers = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", raw_quote)]
            if not any(abs(n - float(num)) < 1e-6 for n in numbers):
                continue
        if value_str is not None and value_str.lower() not in raw_quote.lower():
            continue
        if table == "observations":
            if num is None and value_str is None:
                continue
            if num is not None and value_str is None:
                value_str = f"{float(num):g}"

        units = normalize_unit(raw.get("units"))

        key = (doc.path, line, _norm_ws(raw_quote), value_str, None if num is None else float(num))
        if key in seen:
            continue
        seen.add(key)
        out.append(Evidence(
            criterion_id=criterion.criterion_id,
            table=table,
            description=str(raw.get("description") or "")[:160],
            query=f"notes:{doc.path}",
            row_ref=f"{doc.path}:L{line}",
            code=None,
            code_system=None,
            value=value_str,
            value_numeric=float(num) if num is not None else None,
            units=units,
            date=d,
            extra={
                "file": doc.path,
                "line": line,
                "quote": raw_quote,
                "date": d,
                "note_date": doc.date,
                "value": value_str,
                "value_numeric": float(num) if num is not None else None,
                "units": units,
                "record_type": rtype or criterion.category,
                "observation_id": idx,
            },
        ))
    return out


# ---------------------------------------------------------------------------
# 年龄（文书 "NN y/o" + 文书日期 → 可行年龄区间）
# ---------------------------------------------------------------------------

_AGE_RE = re.compile(r"(?<![\d-])(\d{1,3})\s*(?:y/o|-year-old|year-old|years old)")


def _shift_years(d: date, years: int) -> date:
    try:
        return date(d.year + years, d.month, d.day)
    except ValueError:  # Feb 29
        return date(d.year + years, d.month, 28)


def _age_at(birth: date, asof: date) -> int:
    return asof.year - birth.year - ((asof.month, asof.day) < (birth.month, birth.day))


def _age_bounds_for_mention(age: int, observed: date) -> tuple[date, date]:
    """返回可选出生日期边界 (最早出生日, 最晚出生日)。"""
    earliest_birth = _shift_years(observed, -(age + 1)) + timedelta(days=1)
    latest_birth = _shift_years(observed, -age)
    return earliest_birth, latest_birth


def age_evidence_and_status(criterion: Criterion, plan: CriterionPlan,
                            docs: list[NoteDoc], as_of: str) -> tuple[list[Evidence], Adjudication]:
    asof = date.fromisoformat(as_of)
    evidence: list[Evidence] = []
    ranges: list[tuple[int, int]] = []
    seen_lines: set[tuple[str, int]] = set()
    for doc in docs:
        if not doc.date:
            continue
        try:
            observed = date.fromisoformat(doc.date)
        except ValueError:
            continue
        if observed > asof:
            continue
        for m in _AGE_RE.finditer(doc.text):
            age = int(m.group(1))
            if age < 18 or age > 120:
                continue
            line = doc.text.count("\n", 0, m.start()) + 1
            if (doc.path, line) in seen_lines:
                continue
            seen_lines.add((doc.path, line))
            quote_line = doc.text.splitlines()[line - 1].strip()
            earliest_birth, latest_birth = _age_bounds_for_mention(age, observed)
            lo = _age_at(latest_birth, asof)
            hi = _age_at(earliest_birth, asof)
            ranges.append((lo, hi))
            evidence.append(Evidence(
                criterion_id=criterion.criterion_id, table="patients",
                description=f"Documented age {age} at {doc.date}",
                query=f"notes:{doc.path}", row_ref=f"{doc.path}:L{line}",
                value=str(age), date=doc.date,
                extra={"file": doc.path, "line": line, "quote": quote_line,
                       "date": doc.date, "note_date": doc.date, "age": age},
            ))
    if not ranges:
        return evidence, Adjudication(criterion.criterion_id, "insufficient",
                                      "病历文书中未找到可用的年龄记录")
    lo = max(r[0] for r in ranges)
    hi = min(r[1] for r in ranges)
    pred = criterion.predicate or {}
    op, thr = pred.get("op"), pred.get("value")
    if lo > hi or op not in (">=", ">", "<=", "<", "=") or not isinstance(thr, (int, float)):
        return evidence, Adjudication(criterion.criterion_id, "insufficient",
                                      f"文书记录的年龄区间不一致（{ranges}），无法判定")
    ops = {">=": lambda a, b: a >= b, ">": lambda a, b: a > b,
           "<=": lambda a, b: a <= b, "<": lambda a, b: a < b, "=": lambda a, b: a == b}
    ok_lo, ok_hi = ops[op](lo, thr), ops[op](hi, thr)
    detail = (f"文书 {evidence[0].date} 记录 {evidence[0].value} 岁（{evidence[0].row_ref}）；"
              f"推算 {as_of} 年龄区间 {lo}–{hi} 岁，{op} {thr}")
    if ok_lo and ok_hi:
        return evidence, Adjudication(criterion.criterion_id, "met", detail + " → 满足")
    if not ok_lo and not ok_hi:
        return evidence, Adjudication(criterion.criterion_id, "not_met", detail + " → 不满足")
    return evidence, Adjudication(criterion.criterion_id, "insufficient", detail + " → 区间跨阈值，不能确定")


# ---------------------------------------------------------------------------
# 判定
# ---------------------------------------------------------------------------

def _coverage_for(plan: CriterionPlan, docs: list[NoteDoc]) -> Coverage:
    tables = {"notes"} | ({d.kind for d in docs} & {"notes", "registration"})
    return Coverage(
        criterion_id=plan.criterion.criterion_id,
        exhaustive=True,  # 文本模式：该患者全部文书都被读入并抽取
        codes_searched=set(plan.concept.codes),
        tables_queried=tables,
        gap_note="",
    )


def _in_window(value_date: Optional[str], tw: Optional[dict]) -> bool:
    if not tw:
        return True
    if not value_date:
        return False
    if tw.get("start") and value_date < tw["start"]:
        return False
    if tw.get("end") and value_date[:10] > tw["end"][:10]:
        return False
    return True


def adjudicate_text_criterion(plan: CriterionPlan, evidence: list[Evidence],
                              docs: list[NoteDoc], as_of: str) -> tuple[Adjudication, Coverage]:
    criterion = plan.criterion
    cov = _coverage_for(plan, docs)
    pred = criterion.predicate or {}
    field = pred.get("field")

    if field == "age":
        _, adj = age_evidence_and_status(criterion, plan, docs, as_of)
        return adj, cov

    if field in ("value_numeric", "last_two_mean", "latest_vs_previous", "value", "encounter_class"):
        adj = deterministic_adjudicate(criterion, plan.intent, plan.concept, evidence, cov)
        if adj is not None:
            return adj, cov

    if criterion.predicate is None and criterion.category in ("condition", "procedure"):
        adj = deterministic_adjudicate(criterion, plan.intent, plan.concept, evidence, cov)
        if adj is not None:
            return adj, cov

    # 用药：有窗内证据 → met；只有窗前证据 → expired；穷尽且无 → not_met
    if criterion.predicate is None and criterion.category == "medication" and plan.concept.codes:
        tw = criterion.time_window or plan.intent.time_window or {}
        in_win = [e for e in evidence if _in_window(e.date, tw)]
        if in_win:
            return Adjudication(criterion.criterion_id, "met",
                                f"文书检索到 {len(in_win)} 条相关用药记录（如 {in_win[0].date}）"), cov
        before = [e for e in evidence if e.date and tw.get("start") and e.date < tw["start"]]
        if before:
            return Adjudication(criterion.criterion_id, "expired",
                                "仅找到时间窗之前的相关用药记录"), cov
        return Adjudication(criterion.criterion_id, "not_met",
                            "已通读全部病历文书，未记录时间窗内相关用药"), cov

    return Adjudication(criterion.criterion_id, "insufficient",
                        "文书证据不足，无法判定"), cov


# ---------------------------------------------------------------------------
# 患者级入口
# ---------------------------------------------------------------------------

def run_text_patient(patient_id: str, protocol_id: str, plan_res: PlanResult,
                     notes_dir: str | Path, llm: LLMClient, as_of: str = "2026-12-15",
                     arm: str = "T", terminology=None) -> dict[str, Any]:
    plans = plan_res.plans
    docs = load_patient_docs(notes_dir, patient_id)
    if not docs:
        raise ValueError(f"no note documents for patient {patient_id} under {notes_dir}")

    raw_by_cid = extract_notes_evidence(plans, docs, llm, as_of, terminology=terminology)
    n_raw = sum(len(v) for v in raw_by_cid.values())

    evidence_map: dict[str, list[Evidence]] = {}
    adjudications: dict[str, Adjudication] = {}
    coverage_map: dict[str, Coverage] = {}
    for p in plans:
        cid = p.criterion.criterion_id
        ev = verify_evidence(p, raw_by_cid.get(cid, []), docs, terminology, as_of)
        if (p.criterion.predicate or {}).get("field") == "age":
            ev_age, _ = age_evidence_and_status(p.criterion, p, docs, as_of)
            ev = ev_age  # 年龄证据由程序按 "NN y/o" 解析，不依赖 LLM
        evidence_map[cid] = ev
        adj, cov = adjudicate_text_criterion(p, ev, docs, as_of)
        adjudications[cid] = adj
        coverage_map[cid] = cov

    criteria = [p.criterion for p in plans]
    adj_list = [adjudications[p.criterion.criterion_id] for p in plans]
    decision = compute_decision(criteria, adj_list)
    miss = missing_docs(criteria, adj_list)

    criteria_out = []
    for p in plans:
        cid = p.criterion.criterion_id
        criteria_out.append({
            "criterion_id": cid,
            "status": adjudications[cid].status,
            "reason": adjudications[cid].reason,
            "evidence": [e.to_output() for e in evidence_map[cid]],
            "coverage": coverage_map[cid].to_output(),
        })

    n_ev = sum(len(v) for v in evidence_map.values())
    steps = [
        {"step": 1, "name": "decompose", "summary": f"拆解 {len(plans)} 条 text-only 条款（LLM 解析）"},
        {"step": 2, "name": "ground", "summary": "; ".join(
            f"{p.criterion.criterion_id}->{[c for c, _ in p.concept.codes]}" for p in plans)},
        {"step": 3, "name": "retrieve_notes",
         "summary": f"通读 {len(docs)} 份文书（notes+registration）；抽取候选 {n_raw} 条，校验通过 {n_ev} 条"},
        {"step": 5, "name": "adjudicate", "summary": "; ".join(
            f"{cid}={a.status}" for cid, a in adjudications.items())},
        {"step": 6, "name": "coverage", "summary": "文本病例：全部文书已读，覆盖穷尽（exhaustive=true）"},
    ]
    return {
        "patient_id": patient_id,
        "protocol_id": protocol_id,
        "arm": arm,
        "mode": "notes",
        "model": llm.model,
        "decision": decision,
        "criteria": criteria_out,
        "missing_docs": miss,
        "trace": {
            "steps": steps,
            "documents": [d.path for d in docs],
            "token_usage": {"prompt": llm.usage.get("prompt", 0),
                            "completion": llm.usage.get("completion", 0)},
        },
    }
