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

from .coverage import compute_decision, gate_ok, missing_docs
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
    # 过于通用的词：会把 Blood 生化、Body Height 等无关行也匹配进来
    "blood", "body", "mass", "index", "pressure", "primary", "health",
    "status", "care", "plan", "other", "some", "kind", "you", "are",
    "covered", "total", "level", "rate", "year", "years", "essential",
}

_TEMPLATE = """{mark}

你是临床研究入组预筛系统的病历文书证据抽取器。只输出一个 JSON 对象，不要解释、不要 Markdown。

【筛查基准日】as_of: {as_of}

【待判定条款与候选证据行】
{criteria_block}

【抽取要求】
1. 候选证据行由确定性检索得到：该患者**全部文书（共 {n_docs} 份、{n_lines} 行）均已逐行扫描**，
   下面每行是命中的候选（按日期从新到旧，已截断）；只允许从给出的候选行中抽取，不要引用未出现的行。
2. 候选行常见记录类型前缀：
   `Observation entry` = 观察/测量记录；`Diagnosis entry` = 诊断记录；
   `Medication order` = 用药/处方记录；`Procedure entry` = 操作记录。
   药物/操作行里的 `reason ...` 只是原因说明，不单独算诊断记录。
3. 对“最新一次/最近一次”类条款：候选中已按日期从新到旧排序，只返回日期最新的 1 条相关证据；
   “最近两次”类返回最新 2 条。
4. 对“是否存在某诊断/处方/操作”类条款：返回 1 条相关记录即可。
5. 每条 evidence 对象字段：
   - "file": 与候选行方括号中的路径一致
   - "quote": 从该文件中逐字复制的原文片段（不得改写、不得用省略号、不要跨行拼接；
     可只复制候选行中从数值/名称开始的一段）
   - "line": 该片段起始行号
   - "date": 该记录对应的日期 YYYY-MM-DD（记录行中的 `on YYYY-MM-DD` / `started` / `onset` 等）
   - "record_type": "observation" | "condition" | "medication" | "procedure"
   - "description": 简短英文描述
   - "value": 原始值字符串（如 "140.0" 或 "Medicare"），没有则 null
   - "value_numeric": 数值（没有则 null）
   - "units": 单位（如 "mmHg"、"kg/m2"），没有则 null
6. 只允许抽取候选行里明确写出的内容，不得推测或编造；某条款无候选行时 evidence 为 []。
7. 年龄类条款不需要抽 evidence（程序会自动根据文书中的出生日期或 "NN y/o" 计算）。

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


def build_criteria_block(plans: list[CriterionPlan], terminology=None,
                         candidates_by_cid: Optional[dict[str, list]] = None) -> str:
    lines: list[str] = []
    for p in plans:
        c = p.criterion
        cid = c.criterion_id
        lines.append(f"- {cid} [{c.kind}/{c.category}] {c.text}")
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
        cands = (candidates_by_cid or {}).get(cid, [])
        if not cands:
            lines.append("  候选证据行: （无）")
        else:
            lines.append(f"  候选证据行（{len(cands)} 条，按日期从新到旧）:")
            for cand in cands:
                doc, line_no, text, line_date = cand
                lines.append(f"    [{doc.path}:L{line_no} | {line_date}] {text.strip()}")
    return "\n".join(lines)


def build_extract_prompt(plans: list[CriterionPlan], docs: list[NoteDoc],
                         as_of: str, terminology=None,
                         candidates_by_cid: Optional[dict[str, list]] = None) -> str:
    n_lines = sum(len(d.text.splitlines()) for d in docs)
    return _TEMPLATE.format(
        mark=TASK_MARK,
        as_of=as_of,
        n_docs=len(docs),
        n_lines=n_lines,
        criteria_block=build_criteria_block(plans, terminology, candidates_by_cid),
    )


def extract_notes_evidence(plans: list[CriterionPlan], docs: list[NoteDoc],
                           llm: LLMClient, as_of: str, terminology=None,
                           candidates_by_cid: Optional[dict[str, list]] = None) -> dict[str, list[dict]]:
    """LLM 一次抽取全部条款的候选证据（仅看确定性检索得到的候选行）；解析失败重试一次。"""
    if candidates_by_cid is None:
        candidates_by_cid = shown_map(retrieve_candidates(plans, docs, as_of, terminology)[0])
    prompt = build_extract_prompt(plans, docs, as_of, terminology, candidates_by_cid)
    messages = [
        {"role": "system", "content": _SYSTEM},
        {"role": "user", "content": prompt},
    ]
    data: Any = None
    for _ in range(2):
        try:
            data = llm.chat_json(messages, temperature=0.0, max_tokens=4000)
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
    """概念匹配词：拆条 search_terms 的英文短语/关键词（无英文时回退术语描述）。

    避免从术语描述直接取词的两个坑：
    - 通用词（blood / body / pressure / primary ...）会命中 Blood 生化、Body Height 等无关行；
    - 复方药描述（如 hydrochlorothiazide/lisinopril 复方）会把另一个成分名带进来。
    """
    pred = plan.criterion.predicate or {}
    if pred.get("field") == "encounter_class" and isinstance(pred.get("value"), str):
        want = pred["value"].strip().lower()
        return {want, f"class: {want}", f"encounter_class={want}"}
    kws: set[str] = set()
    has_ascii = False
    for term in plan.intent.search_terms:
        t = re.sub(r"\s+", " ", str(term or "").strip().lower())
        if not t:
            continue
        if re.search(r"[a-z]", t) and " " in t:
            kws.add(t)  # 多词短语整体匹配
        for tok in re.findall(r"[a-z][a-z0-9]{2,}", t):
            has_ascii = True
            if tok not in _STOP_TOKENS:
                kws.add(tok)
    if not has_ascii:
        for code, sys_ in plan.concept.codes:
            desc = _describe_code(terminology, code, sys_) if terminology is not None else ""
            for tok in re.findall(r"[a-z][a-z0-9]{2,}", desc.lower()):
                if tok not in _STOP_TOKENS:
                    kws.add(tok)
    joined = " ".join(kws)
    if "systolic" in joined or "收缩压" in " ".join(plan.intent.search_terms):
        kws.update({"systolic blood pressure", "sbp", "systolic"})
    if "hypertension" in joined or "原发性高血压" in " ".join(plan.intent.search_terms):
        kws.add("hypertens")
    return kws


# ---------------------------------------------------------------------------
# 确定性候选行检索（全文逐行扫描；适配大语料，避免整份病历进一次 prompt）
# ---------------------------------------------------------------------------

MAX_LATEST_CANDIDATES = 8      # “最新一次/最近两次”类：仅取日期最新的若干候选行
MAX_EXISTENCE_CANDIDATES = 15  # 诊断/操作存在性
MAX_OTHER_CANDIDATES = 30      # 其他（用药/any 数值）候选

# 完整转写文书中的记录类型前缀（旧版摘要式文书无这些前缀，自动回退为不过滤）
_RECORD_MARKERS = {
    "observation": ("observation entry",),
    "condition": ("diagnosis entry",),
    "medication": ("medication order",),
    "procedure": ("procedure entry",),
}


def _line_date(text: str, doc: NoteDoc) -> str:
    """记录行日期：行内首个 YYYY-MM-DD，否则退文书日期。"""
    m = re.search(r"\d{4}-\d{2}-\d{2}", text)
    return m.group(0) if m else doc.date


def _has_marker(line: str, markers: tuple[str, ...]) -> bool:
    low = line.lower()
    return any(mk in low for mk in markers)


@dataclass
class CriterionRetrieval:
    """一条条款的文本检索结果（记录真实搜索过程，供覆盖账本/覆盖门使用）。"""
    criterion_id: str
    shown: list            # 截断后的候选行：[(doc, line_no, text, line_date)]
    matched: list          # 完整命中集合（记录类型过滤 + 未来日期过滤 + 适用时间窗过滤后）
    truncated: bool        # len(matched) > len(shown)
    window: Optional[dict]
    documents_total: int
    lines_scanned: int


def shown_map(retr: dict[str, CriterionRetrieval]) -> dict[str, list]:
    return {cid: r.shown for cid, r in retr.items()}


def retrieve_candidates(plans: list[CriterionPlan], docs: list[NoteDoc], as_of: str,
                        terminology=None) -> tuple[dict[str, CriterionRetrieval], dict[str, int]]:
    """确定性逐行扫描全部文书，为每条条款收集候选证据行（含完整命中集与截断信息）。

    - 命中规则：行内含概念编码（如 LOINC 8480-6）或概念关键词（如 systolic / sbp）；
      encounter_class 条款按 `class: <value>` 匹配；
    - 若条款类别对应记录类型前缀存在，则只保留该类型行（如诊断只留 Diagnosis entry，
      排除药物行里 `reason ...` 的提及）；
    - 丢弃行日期 > as_of 的行；
    - 对“最新/最近两次/文本最新/就诊类型”类条款按条款时间窗过滤；
    - 候选截断：最新类最多 8 条、存在性 15 条、其他 30 条；`matched` 保留完整集合，
      `truncated` 标记截断（D 臂覆盖门据此补查，C 臂原样保留非穷尽状态）。
    """
    all_lines: list[tuple[NoteDoc, int, str, str]] = []
    for doc in docs:
        for i, line in enumerate(doc.text.splitlines(), 1):
            d = _line_date(line, doc)
            if as_of and d and d > as_of:
                continue
            all_lines.append((doc, i, line, d))

    out: dict[str, CriterionRetrieval] = {}
    for p in plans:
        cid = p.criterion.criterion_id
        category = p.criterion.category
        pred = p.criterion.predicate or {}
        field = pred.get("field")
        tw = p.criterion.time_window or p.intent.time_window
        if field == "encounter_class" and isinstance(pred.get("value"), str):
            want = pred["value"].strip().lower()
            pat = re.compile(rf"\bclass\s*:\s*{re.escape(want)}\b", re.IGNORECASE)
            matched = [row for row in all_lines
                       if pat.search(row[2]) or f"encounter_class={want}" in row[2].lower()]
        else:
            codes = [code for code, _ in p.concept.codes]
            keywords = _concept_keywords(p, terminology)
            matched = [
                row for row in all_lines
                if (any(code in row[2] for code in codes)
                    or any(k in row[2].lower() for k in keywords))
            ]
            markers = _RECORD_MARKERS.get(category, ())
            if markers:
                typed = [row for row in matched if _has_marker(row[2], markers)]
                if typed:
                    matched = typed
        matched.sort(key=lambda r: (r[3], r[0].path, r[1]), reverse=True)
        if tw and field in ("value_numeric", "value", "last_two_mean",
                            "latest_vs_previous", "encounter_class"):
            matched = [row for row in matched if _in_window(row[3], tw)]
        if field in ("value_numeric", "value", "last_two_mean", "latest_vs_previous") \
                or p.intent.aggregate == "latest":
            cap = MAX_LATEST_CANDIDATES
        elif field == "encounter_class" or category in ("condition", "procedure"):
            cap = MAX_EXISTENCE_CANDIDATES
        else:
            cap = MAX_OTHER_CANDIDATES
        shown = matched[:cap]
        out[cid] = CriterionRetrieval(
            criterion_id=cid, shown=shown, matched=matched,
            truncated=len(matched) > len(shown), window=tw,
            documents_total=len(docs), lines_scanned=len(all_lines),
        )
    stats = {"documents_scanned": len(docs),
             "lines_scanned": len(all_lines),
             "candidate_lines": sum(len(r.shown) for r in out.values()),
             "matched_lines": sum(len(r.matched) for r in out.values()),
             "truncated_criteria": sum(1 for r in out.values() if r.truncated)}
    return out, stats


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

        extra = {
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
        }
        if field == "encounter_class":
            cls = raw.get("encounter_class") or raw.get("value")
            if not (isinstance(cls, str) and cls.strip()):
                m = re.search(r"\bclass\s*:\s*([A-Za-z0-9_-]+)", raw_quote, re.IGNORECASE)
                cls = m.group(1) if m else None
            if not cls:
                continue
            extra["encounter_class"] = str(cls).strip()
            value_str = extra["encounter_class"]
            table = "encounters"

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
            extra=extra,
        ))
    return out


# ---------------------------------------------------------------------------
# 结构化转写行的确定性解析（完整转写语料 v2 快路径；不匹配则交 LLM）
# ---------------------------------------------------------------------------

_RECORD_DATE_RE = re.compile(
    r"\b(?:on|started|began|onset|date)\s+(\d{4}-\d{2}-\d{2})", re.IGNORECASE)
_ANY_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _record_date(line: str, fallback: str) -> str:
    m = _RECORD_DATE_RE.search(line)
    if m:
        return m.group(1)
    m = _ANY_DATE_RE.search(line)
    return m.group(0) if m else fallback


def _structured_evidence(plan: CriterionPlan, doc: NoteDoc, line_no: int,
                         text: str, line_date: str) -> Optional[Evidence]:
    """解析形如 `Observation entry N on DATE: NAME (LOINC code) = VAL; type numeric; parsed numeric X`
    或 `Diagnosis entry N: ...` 的结构化转写行；不可识别时返回 None。"""
    line = text.strip()
    category = plan.criterion.category
    cid = plan.criterion.criterion_id
    table = CATEGORY_TABLE.get(category)
    m_entry = re.match(r"[A-Za-z ]+? entry (\d+)", line)
    entry_id = int(m_entry.group(1)) if m_entry else line_no
    base = {
        "file": doc.path, "line": line_no, "quote": line,
        "note_date": doc.date, "observation_id": entry_id,
    }
    pred = plan.criterion.predicate or {}
    if category == "temporal" or pred.get("field") == "encounter_class":
        if not re.match(r"Encounter\b", line, re.IGNORECASE):
            return None
        m = re.search(r"\bclass\s*:\s*([A-Za-z0-9_-]+)", line, re.IGNORECASE)
        if not m:
            return None
        cls = m.group(1)
        d = _record_date(line, line_date)
        b2 = dict(base)
        b2["encounter_class"] = cls
        return _make_evidence(cid, "encounters", f"Encounter class {cls}",
                              doc.path, line_no, line, d, value=cls,
                              value_numeric=None, units=None, base=b2)
    if category == "observation":
        m = re.search(r"=\s*(-?\d+(?:\.\d+)?)\s*([^;]*);\s*type\s+numeric", line)
        if m:
            num = float(m.group(1))
            unit = normalize_unit(m.group(2).strip())
            d = _record_date(line, line_date)
            return _make_evidence(cid, "observations", "Parsed numeric observation",
                                  doc.path, line_no, line, d, value=f"{num:g}",
                                  value_numeric=num, units=unit, base=base)
        m = re.search(r"=\s*(.+?);\s*type\s+text", line)
        if m:
            val = m.group(1).strip()
            d = _record_date(line, line_date)
            return _make_evidence(cid, "observations", "Parsed text observation",
                                  doc.path, line_no, line, d, value=val,
                                  value_numeric=None, units=None, base=base)
        return None
    markers = _RECORD_MARKERS.get(category, ())
    if category in ("condition", "medication", "procedure") and _has_marker(line, markers):
        d = _record_date(line, line_date)
        return _make_evidence(cid, table, "Parsed " + category + " record",
                              doc.path, line_no, line, d, value=None,
                              value_numeric=None, units=None, base=base)
    return None


def _make_evidence(cid: str, table: str, description: str, file_path: str,
                   line_no: int, quote: str, d: str, *, value, value_numeric,
                   units, base: dict) -> Evidence:
    extra = dict(base)
    extra.update({"date": d, "value": value, "value_numeric": value_numeric,
                  "units": units, "record_type": table})
    return Evidence(
        criterion_id=cid, table=table, description=description,
        query=f"notes:{file_path}", row_ref=f"{file_path}:L{line_no}",
        code=None, code_system=None, value=value, value_numeric=value_numeric,
        units=units, date=d, extra=extra,
    )


def parse_structured_candidates(plan: CriterionPlan, candidates: list,
                                as_of: str) -> list[Evidence]:
    """把候选行中带结构化转写格式的行直接解析为 Evidence（确定性，无需 LLM）。"""
    out: list[Evidence] = []
    seen: set[tuple[str, int]] = set()
    for doc, line_no, text, line_date in candidates:
        if as_of and line_date and line_date > as_of:
            continue
        ev = _structured_evidence(plan, doc, line_no, text, line_date)
        if ev is None or (doc.path, line_no) in seen:
            continue
        seen.add((doc.path, line_no))
        out.append(ev)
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


_DOB_RE = re.compile(r"(?:date of birth|birth date|dob)\s*:?\s*(\d{4}-\d{2}-\d{2})", re.IGNORECASE)
_AGE_OPS = {">=": lambda a, b: a >= b, ">": lambda a, b: a > b,
            "<=": lambda a, b: a <= b, "<": lambda a, b: a < b, "=": lambda a, b: a == b}


def age_evidence_and_status(criterion: Criterion, plan: CriterionPlan,
                            docs: list[NoteDoc], as_of: str) -> tuple[list[Evidence], Adjudication]:
    asof = date.fromisoformat(as_of)
    pred = criterion.predicate or {}
    op, thr = pred.get("op"), pred.get("value")
    if op not in _AGE_OPS or not isinstance(thr, (int, float)):
        return [], Adjudication(criterion.criterion_id, "insufficient", "年龄条款缺少可用比较谓词")

    # 1) 优先用文书抬头 DOB（精确）
    for doc in docs:
        m = _DOB_RE.search(doc.text)
        if not m:
            continue
        try:
            birth = date.fromisoformat(m.group(1))
        except ValueError:
            continue
        if birth > asof:
            continue
        line = doc.text.count("\n", 0, m.start()) + 1
        quote_line = doc.text.splitlines()[line - 1].strip()
        age = _age_at(birth, asof)
        evidence = [Evidence(
            criterion_id=criterion.criterion_id, table="patients",
            description=f"Date of birth {birth.isoformat()}",
            query=f"notes:{doc.path}", row_ref=f"{doc.path}:L{line}",
            value=birth.isoformat(), date=doc.date,
            extra={"file": doc.path, "line": line, "quote": quote_line,
                   "date": doc.date, "note_date": doc.date,
                   "birthdate": birth.isoformat(), "age_at_as_of": age},
        )]
        ok = _AGE_OPS[op](age, thr)
        detail = (f"文书记载出生日期 {birth.isoformat()}（{doc.path}:L{line}），"
                  f"截至 {as_of} 年龄 {age} 岁，{op} {thr}")
        return evidence, Adjudication(criterion.criterion_id, "met" if ok else "not_met",
                                      detail + (" → 满足" if ok else " → 不满足"))

    # 2) 回退：文书 "NN y/o" + 文书日期 → 可行年龄区间
    evidence = []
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
    if lo > hi:
        return evidence, Adjudication(criterion.criterion_id, "insufficient",
                                      f"文书记录的年龄区间不一致（{ranges}），无法判定")
    ok_lo, ok_hi = _AGE_OPS[op](lo, thr), _AGE_OPS[op](hi, thr)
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

def _text_coverage(plan: CriterionPlan, docs: list[NoteDoc],
                   retr: CriterionRetrieval, *, exhaustive: bool,
                   supplemented: list[str], gap_note: str = "") -> Coverage:
    tables = {"notes"} | ({d.kind for d in docs} & {"notes", "registration"})
    scope = {
        "scope_note": "覆盖穷尽指对已提供文书的检索；不代表患者病历本身完整",
        "documents_total": len(docs),
        "documents_searched": len(docs),
        "lines_scanned": retr.lines_scanned,
        "window": retr.window,
        "matched_lines": len(retr.matched),
        "candidate_lines": len(retr.shown),
        "truncated": bool(retr.truncated),
        "supplements": list(supplemented),
    }
    return Coverage(
        criterion_id=plan.criterion.criterion_id,
        exhaustive=exhaustive,
        codes_searched=set(plan.concept.codes),
        tables_queried=tables,
        gap_note=gap_note,
        search_scope=scope,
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
                              docs: list[NoteDoc], as_of: str,
                              cov: Optional[Coverage] = None) -> Adjudication:
    criterion = plan.criterion
    if cov is None:
        cov = Coverage(criterion_id=criterion.criterion_id, exhaustive=True,
                       codes_searched=set(plan.concept.codes),
                       tables_queried={"notes"})
    pred = criterion.predicate or {}
    field = pred.get("field")

    if field == "age":
        _, adj = age_evidence_and_status(criterion, plan, docs, as_of)
        return adj

    if field in ("value_numeric", "last_two_mean", "latest_vs_previous", "value", "encounter_class"):
        adj = deterministic_adjudicate(criterion, plan.intent, plan.concept, evidence, cov)
        if adj is not None:
            return adj

    if criterion.predicate is None and criterion.category in ("condition", "procedure"):
        adj = deterministic_adjudicate(criterion, plan.intent, plan.concept, evidence, cov)
        if adj is not None:
            return adj

    # 用药：有窗内证据 → met；只有窗前证据 → expired；穷尽且无 → not_met
    if criterion.predicate is None and criterion.category == "medication" and plan.concept.codes:
        tw = criterion.time_window or plan.intent.time_window or {}
        in_win = [e for e in evidence if _in_window(e.date, tw)]
        if in_win:
            return Adjudication(criterion.criterion_id, "met",
                                f"文书检索到 {len(in_win)} 条相关用药记录（如 {in_win[0].date}）")
        before = [e for e in evidence if e.date and tw.get("start") and e.date < tw["start"]]
        if before:
            return Adjudication(criterion.criterion_id, "expired",
                                "仅找到时间窗之前的相关用药记录")
        return Adjudication(criterion.criterion_id, "not_met",
                            "已检索全部已提供文书，未记录时间窗内相关用药")

    return Adjudication(criterion.criterion_id, "insufficient", "文书证据不足，无法判定")


# ---------------------------------------------------------------------------
# 患者级入口（文本模式 S/C/D 三臂：S 固定规则见 fixed_text.py；此处 D/C）
# ---------------------------------------------------------------------------

def run_text_patient(patient_id: str, protocol_id: str, plan_res: PlanResult,
                     notes_dir: str | Path, llm: LLMClient, as_of: str = "2026-12-15",
                     arm: str = "D", terminology=None,
                     use_gate: Optional[bool] = None) -> dict[str, Any]:
    """自由文本 Agent 流程。arm="D" 启用覆盖门；arm="C" 同流程无覆盖门。

    覆盖账本记录：实际搜索文书范围、时间窗、命中/候选截断、补查过程；
    D 臂对候选截断的条款先确定性补查（展开到全部命中行），仍不充分则转待复核。
    """
    if use_gate is None:
        use_gate = (arm == "D")
    plans = plan_res.plans
    docs = load_patient_docs(notes_dir, patient_id)
    if not docs:
        raise ValueError(f"no note documents for patient {patient_id} under {notes_dir}")

    retr_map, retr_stats = retrieve_candidates(plans, docs, as_of, terminology)
    evidence_map: dict[str, list[Evidence]] = {}
    supplements_log: dict[str, list[str]] = {p.criterion.criterion_id: [] for p in plans}
    llm_used = False

    # 1) 年龄 + 结构化转写行确定性解析（仅看截断后的候选行）
    pending: list[CriterionPlan] = []
    for p in plans:
        cid = p.criterion.criterion_id
        retr = retr_map[cid]
        if (p.criterion.predicate or {}).get("field") == "age":
            ev, _ = age_evidence_and_status(p.criterion, p, docs, as_of)
            evidence_map[cid] = ev
            continue
        det = parse_structured_candidates(p, retr.shown, as_of)
        if det:
            evidence_map[cid] = det
        elif retr.shown:
            pending.append(p)
        else:
            evidence_map[cid] = []

    def _llm_extract(subset: list[CriterionPlan], cand_map: dict[str, list]) -> dict[str, list[Evidence]]:
        nonlocal llm_used
        if not subset:
            return {}
        llm_used = True
        raw = extract_notes_evidence(subset, docs, llm, as_of, terminology=terminology,
                                     candidates_by_cid=cand_map)
        out: dict[str, list[Evidence]] = {}
        for p in subset:
            cid = p.criterion.criterion_id
            out[cid] = verify_evidence(p, raw.get(cid, []), docs, terminology, as_of)
        return out

    # 2) 候选行不可结构化解析 → LLM 抽取（只就这些条款提问）；漏抽再聚焦一次
    if pending:
        cand = {p.criterion.criterion_id: retr_map[p.criterion.criterion_id].shown for p in pending}
        evs = _llm_extract(pending, cand)
        for p in pending:
            cid = p.criterion.criterion_id
            evidence_map[cid] = evs.get(cid, [])
    still = [p for p in plans
             if not evidence_map.get(p.criterion.criterion_id)
             and retr_map[p.criterion.criterion_id].shown
             and (p.criterion.predicate or {}).get("field") != "age"]
    if still:
        cand = {p.criterion.criterion_id: retr_map[p.criterion.criterion_id].shown for p in still}
        evs = _llm_extract(still, cand)
        for p in still:
            cid = p.criterion.criterion_id
            if evs.get(cid):
                evidence_map[cid] = evs[cid]
    for p in plans:
        evidence_map.setdefault(p.criterion.criterion_id, [])

    # 3) 初始覆盖账本 + 判定
    adjudications: dict[str, Adjudication] = {}
    coverage_map: dict[str, Coverage] = {}
    for p in plans:
        cid = p.criterion.criterion_id
        retr = retr_map[cid]
        field = (p.criterion.predicate or {}).get("field")
        if field == "age":
            cov = _text_coverage(p, docs, retr, exhaustive=True,
                                 supplemented=supplements_log[cid])
        else:
            truncated = retr.truncated
            gap = (f"候选行截断：matched={len(retr.matched)} > shown={len(retr.shown)}"
                   if truncated else "")
            cov = _text_coverage(p, docs, retr, exhaustive=not truncated,
                                 supplemented=supplements_log[cid], gap_note=gap)
        coverage_map[cid] = cov
        adjudications[cid] = adjudicate_text_criterion(p, evidence_map[cid], docs, as_of, cov)

    # 4) 覆盖门（D 臂）：对候选截断的条款补查（展开到全部命中行）→ 仍不充分则转待复核
    if use_gate:
        to_supplement = [p for p in plans if retr_map[p.criterion.criterion_id].truncated]
        if to_supplement:
            need_llm: list[CriterionPlan] = []
            for p in to_supplement:
                cid = p.criterion.criterion_id
                retr = retr_map[cid]
                det = parse_structured_candidates(p, retr.matched, as_of)
                if det:
                    evidence_map[cid] = det
                    supplements_log[cid].append(
                        f"expand_candidates {len(retr.shown)}→{len(retr.matched)} (deterministic re-parse)")
                else:
                    need_llm.append(p)
            if need_llm:
                cand = {p.criterion.criterion_id: retr_map[p.criterion.criterion_id].matched
                        for p in need_llm}
                evs = _llm_extract(need_llm, cand)
                for p in need_llm:
                    cid = p.criterion.criterion_id
                    retr = retr_map[cid]
                    evidence_map[cid] = evs.get(cid, [])
                    supplements_log[cid].append(
                        f"expand_candidates {len(retr.shown)}→{len(retr.matched)} (LLM re-extract)")
            for p in to_supplement:
                cid = p.criterion.criterion_id
                cov = _text_coverage(p, docs, retr_map[cid], exhaustive=True,
                                     supplemented=supplements_log[cid])
                coverage_map[cid] = cov
                adjudications[cid] = adjudicate_text_criterion(
                    p, evidence_map[cid], docs, as_of, cov)
        for p in plans:
            cid = p.criterion.criterion_id
            cov = coverage_map[cid]
            adj = adjudications[cid]
            if not gate_ok(adj.status, cov) and not cov.exhaustive:
                cov.gap_note = (cov.gap_note + "；" if cov.gap_note else "") + "覆盖未充分完成，转待复核"
                adjudications[cid] = Adjudication(
                    cid, "insufficient", "覆盖未充分完成，转待复核：" + adj.reason)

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
    n_trunc = sum(1 for r in retr_map.values() if r.truncated)
    n_supp = sum(1 for v in supplements_log.values() if v)
    n_nonexh = sum(1 for c in coverage_map.values() if not c.exhaustive)
    steps = [
        {"step": 1, "name": "decompose", "summary": f"拆解 {len(plans)} 条 text-only 条款（LLM 解析）"},
        {"step": 2, "name": "ground", "summary": "; ".join(
            f"{p.criterion.criterion_id}->{[c for c, _ in p.concept.codes]}" for p in plans)},
        {"step": 3, "name": "retrieve_notes",
         "summary": (f"逐行扫描 {len(docs)} 份文书 / {retr_stats['lines_scanned']} 行；"
                     f"命中 {retr_stats['matched_lines']} 行、候选 {retr_stats['candidate_lines']} 行、"
                     f"截断条款 {n_trunc}；最终证据 {n_ev} 条（LLM 兜底={'是' if llm_used else '否'}）")},
        {"step": 5, "name": "adjudicate", "summary": "; ".join(
            f"{cid}={a.status}" for cid, a in adjudications.items())},
        {"step": 6, "name": "coverage",
         "summary": (f"覆盖门={'开' if use_gate else '关'}；补查条款 {n_supp}；"
                     f"未穷尽条款 {n_nonexh}；覆盖穷尽仅指已提供文书")},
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
            "documents_count": len(docs),
            "retrieval": retr_stats,
            "gate": use_gate,
            "supplements": {cid: v for cid, v in supplements_log.items() if v},
            "llm_extraction": llm_used,
            "token_usage": {"prompt": llm.usage.get("prompt", 0),
                            "completion": llm.usage.get("completion", 0)},
        },
    }
