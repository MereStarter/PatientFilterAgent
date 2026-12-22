"""自由文本病历（notes）输入模式：读多份临床文书 → 检索/抽取证据 → 逻辑树裁决。

两种文本格式均支持：
1) 旧版结构化转写行（`Observation entry ... (LOINC ...) = ...; type numeric` 等）；
2) 真实风格/版本化叙事文书（`Systolic Blood Pressure: 140.0 mm[Hg].`、
   `Diagnosis documented ...: Essential hypertension (disorder).`、
   `Prescription started ...: lisinopril 10 MG Oral Tablet. Stop date ...`、
   `2025-01-01T...: emergency encounter, ...` 等四种 persona 写法）。
先尝试确定性结构化/叙事解析，不能识别的候选行才交 LLM 抽取；逐字 quote 校验。

每条条款（CriterionPlan）可带 AND/OR 逻辑树（LeafPlan 列表）：每个叶节点独立检索、
独立覆盖账本、独立确定性裁决，再按三值逻辑组合；覆盖门在叶节点粒度补查/转待复核。
"""
from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Optional

from .coverage import compute_decision, gate_ok, missing_docs
from .llm import LLMClient
from .logic_eval import adjudicate_leaf, combine_logic
from .loop import CriterionPlan, LeafPlan, PlanResult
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
    "blood", "body", "mass", "index", "pressure", "primary", "health",
    "status", "care", "plan", "other", "some", "kind", "you", "are",
    "covered", "total", "level", "rate", "year", "years", "essential",
}

_TEMPLATE = """{mark}

你是临床研究入组预筛系统的病历文书证据抽取器。只输出一个 JSON 对象，不要解释、不要 Markdown。

【筛查基准日】as_of: {as_of}

【待判定子条件与候选证据行】
{criteria_block}

【抽取要求】
1. 候选证据行由确定性检索得到：该患者**全部文书（共 {n_docs} 份、{n_lines} 行）均已逐行扫描**，
   下面每行是命中的候选（按日期从新到旧，已截断）；只允许从给出的候选行中抽取，不要引用未出现的行。
2. 候选行可能是结构化转写行（`Observation entry`/`Diagnosis entry`/`Medication order`/`Procedure entry`），
   也可能是自然叙事行（如 `Systolic Blood Pressure: 140.0 mm[Hg]`、`Diagnosis documented ...: ...`、
   `Prescription started ...: ... Stop date ...`、`emergency encounter` 等）；按原文引用。
3. 对“最新一次/最近一次”类条款：候选中已按日期从新到旧排序，只返回日期最新的 1 条相关证据；
   “最近两次”类返回最新 2 条（不同日期优先，同日多条都要列出）。对诊断/用药/就诊存在性条款返回 1 条即可。
4. 每条 evidence 对象字段：
   - "file": 与候选行方括号中的路径一致
   - "quote": 从该文件中逐字复制的原文片段（不得改写、不得用省略号、不要跨行拼接）
   - "line": 该片段起始行号
   - "date": 记录日期 YYYY-MM-DD（对诊断是 onset/记录日期；对用药是处方开始日期；对就诊是就诊日期）
   - "record_type": "observation" | "condition" | "medication" | "procedure" | "encounter"
   - "description": 简短英文描述
   - "value": 原始值字符串（如 "140.0" 或 "Medicare"），没有则 null
   - "value_numeric": 数值（没有则 null）
   - "units": 单位（如 "mmHg"、"kg/m2"），没有则 null
5. 只允许抽取候选行里明确写出的内容，不得推测或编造；某条款无候选行时 evidence 为 []。
6. 年龄类条款不需要抽 evidence（程序会自动根据文书中的出生日期计算）。

【输出 JSON 结构】
{{"criteria": {{"<criterion_id>": {{"evidence": [ ... ]}}, ...}}}}
"""


@dataclass
class NoteDoc:
    path: str
    kind: str
    date: str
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


def _unit_of(term: str) -> Optional[str]:
    t = str(term or "").lower()
    if "mm[hg]" in t or "mmhg" in t or "mm hg" in t:
        return "mm[Hg]"
    if "kg/m2" in t or "kg/m²" in t or "kg/m^2" in t:
        return "kg/m2"
    if "%" in t:
        return "%"
    return None


def _labels_for(plan, terminology) -> list[tuple[str, str]]:
    """返回 [(描述标签小写, code)]；优先术语表描述，其次 search_terms 中的英文词。"""
    out: list[tuple[str, str]] = []
    if terminology is not None:
        for code, sys_ in getattr(plan.concept, "codes", []) or []:
            desc = _describe_code(terminology, code, sys_)
            if desc:
                out.append((desc.strip().lower(), code))
                base = re.sub(r"\s*\((?:disorder|finding|procedure|regime/therapy)\)\s*$", "", desc, flags=re.I)
                if base and base.lower() != desc.strip().lower():
                    out.append((base.strip().lower(), code))
    return out


# ---------------------------------------------------------------------------
# 候选分词
# ---------------------------------------------------------------------------

def _concept_keywords(plan, terminology) -> set[str]:
    """概念匹配词：编码/术语描述整词/短语 + search_terms 关键词（避免通用词误伤）。"""
    pred = plan.criterion.predicate or {}
    if pred.get("field") == "encounter_class" and isinstance(pred.get("value"), str):
        want = pred["value"].strip().lower()
        return {want, f"class: {want}", f"encounter_class={want}"}
    kws: set[str] = set()
    for code, sys_ in getattr(plan.concept, "codes", []) or []:
        if not code:
            continue
        kws.add(str(code))
        if terminology is not None:
            desc = _describe_code(terminology, code, sys_)
            if desc:
                d = re.sub(r"\s+", " ", desc.strip().lower())
                kws.add(d)
                base = re.sub(r"\s*\((?:disorder|finding|procedure)\)\s*$", "", d).strip()
                if base:
                    kws.add(base)
    has_ascii = False
    for term in getattr(plan.intent, "search_terms", []) or []:
        t = re.sub(r"\s+", " ", str(term or "").strip().lower())
        if not t:
            continue
        if re.search(r"[a-z]", t) and " " in t:
            kws.add(t)
        for tok in re.findall(r"[a-z][a-z0-9]{2,}", t):
            has_ascii = True
            if tok not in _STOP_TOKENS:
                kws.add(tok)
    if not has_ascii and not any(re.search(r"[a-z]", k) for k in kws):
        for code, sys_ in getattr(plan.concept, "codes", []) or []:
            desc = _describe_code(terminology, code, sys_) if terminology is not None else ""
            for tok in re.findall(r"[a-z][a-z0-9]{2,}", desc.lower()):
                if tok not in _STOP_TOKENS:
                    kws.add(tok)
    joined = " ".join(kws)
    terms_text = " ".join(str(t) for t in getattr(plan.intent, "search_terms", []) or [])
    if "systolic" in joined or "收缩压" in terms_text:
        kws.update({"systolic blood pressure", "sbp", "systolic"})
    if "hypertension" in joined or "原发性高血压" in terms_text:
        kws.add("hypertens")
    return kws


# ---------------------------------------------------------------------------
# 确定性候选行检索（全文逐行扫描；适配大语料与叙事文本）
# ---------------------------------------------------------------------------

MAX_LATEST_CANDIDATES = 8
MAX_EXISTENCE_CANDIDATES = 15
MAX_OTHER_CANDIDATES = 30

_RECORD_MARKERS = {
    "observation": ("observation entry",),
    "condition": ("diagnosis entry",),
    "medication": ("medication order",),
    "procedure": ("procedure entry",),
}
_CONDS_CUES = ("diagnosis", "problem:", "dx ", "charted conditions", "hx on chart",
               "conditions appearing", "was entered with onset")
_MED_CUES = ("prescription", "order for", "medication:", "rx ", "medication order",
             "medication orders")
_ENC_CLASSES = {"wellness", "ambulatory", "emergency", "inpatient", "outpatient",
                "urgentcare", "home", "hospice", "snf", "dialysis", "virtual"}
_NUM_UNIT_RE = re.compile(r"-?\d+(?:\.\d+)?\s*[A-Za-z%\[]")


def _line_date(text: str, doc: NoteDoc) -> str:
    m = re.search(r"\d{4}-\d{2}-\d{2}", text)
    return m.group(0) if m else doc.date


def _has_marker(line: str, markers: tuple[str, ...]) -> bool:
    low = line.lower()
    return any(mk in low for mk in markers)


def _has_cue(line: str, cues: tuple[str, ...]) -> bool:
    low = line.lower()
    return any(c in low for c in cues)


def _encounter_info(line: str) -> Optional[tuple[str, str]]:
    """解析叙事/结构化就诊行的 (日期, encounter_class)；不匹配返回 None。"""
    s = line.strip()
    low = s.lower()
    klass = None
    m = re.search(r"\bclass\s*:\s*([A-Za-z0-9_-]+)", s, re.IGNORECASE)
    if m:
        klass = m.group(1).lower()
    if klass is None:
        m = re.search(r"\bsetting\s*:\s*([A-Za-z0-9_-]+)", s, re.IGNORECASE)
        if m:
            klass = m.group(1).lower()
    if klass is None:
        m = re.search(r"\b([A-Za-z_-]+)\s+(?:encounter|visit)\b", s, re.IGNORECASE)
        if m and m.group(1).lower() in _ENC_CLASSES:
            klass = m.group(1).lower()
    if klass is None:
        for k in ("emergency", "inpatient"):
            if f"encounter_class={k}" in low:
                klass = k
    if klass is None:
        return None
    # 必须有就诊线索，避免单纯病史转述/其他含该词的行
    if not (("encounter" in low) or ("visit" in low) or ("setting:" in low)
            or ("class:" in low) or ("encounter_class=" in low)):
        return None
    dm = re.search(r"\d{4}-\d{2}-\d{2}", s)
    if not dm:
        return None
    return dm.group(0), klass


@dataclass
class CriterionRetrieval:
    criterion_id: str
    shown: list
    matched: list
    truncated: bool
    window: Optional[dict]
    documents_total: int
    lines_scanned: int
    search_terms: list[str] = field(default_factory=list)
    searchable: bool = True


def shown_map(retr: dict[str, CriterionRetrieval]) -> dict[str, list]:
    return {cid: r.shown for cid, r in retr.items()}


def retrieve_candidates(units: list, docs: list[NoteDoc], as_of: str,
                        terminology=None) -> tuple[dict[str, CriterionRetrieval], dict[str, int]]:
    """确定性逐行扫描全部文书，为单位（叶节点/单条件）收集候选证据行。"""
    all_lines: list[tuple[NoteDoc, int, str, str]] = []
    for doc in docs:
        for i, line in enumerate(doc.text.splitlines(), 1):
            d = _line_date(line, doc)
            if as_of and d and d > as_of:
                continue
            all_lines.append((doc, i, line, d))

    out: dict[str, CriterionRetrieval] = {}
    for p in units:
        cid = p.criterion.criterion_id
        category = p.criterion.category
        pred = p.criterion.predicate or {}
        field = pred.get("field")
        tw = p.criterion.time_window or p.intent.time_window
        codes = [c for c, _ in getattr(p.concept, "codes", []) or []]
        keywords = _concept_keywords(p, terminology)
        if field == "encounter_class" and isinstance(pred.get("value"), str):
            want = pred["value"].strip().lower()
            matched = []
            for row in all_lines:
                info = _encounter_info(row[2])
                if info and info[1] == want:
                    matched.append((row[0], row[1], row[2], info[0]))
        else:
            matched = [
                row for row in all_lines
                if (any(code and code in row[2] for code in codes)
                    or any(k in row[2].lower() for k in keywords))
            ]
            if category == "observation":
                # 观察类优先保留带数值+单位的行（或明确的文本观察标签行）
                if field in ("value_numeric", "value_numeric_any", "last_two_mean",
                             "latest_vs_previous") or pred is None:
                    typed = [r for r in matched if _NUM_UNIT_RE.search(r[2])]
                else:  # value text
                    typed = [r for r in matched if any(
                        k in r[2].lower() for k in keywords if " " in k or k in ("insurance", "medicare"))]
                if typed:
                    matched = typed
            elif category == "condition":
                typed = [r for r in matched if _has_cue(r[2], _CONDS_CUES)]
                if typed:
                    matched = typed
            elif category == "medication":
                typed = [r for r in matched if _has_cue(r[2], _MED_CUES)]
                if typed:
                    matched = typed
            else:
                markers = _RECORD_MARKERS.get(category, ())
                if markers:
                    typed = [r for r in matched if _has_marker(r[2], markers)]
                    if typed:
                        matched = typed
        matched.sort(key=lambda r: (r[3], r[0].path, r[1]), reverse=True)
        if tw and field in ("value_numeric", "value_numeric_any", "value",
                            "last_two_mean", "latest_vs_previous", "encounter_class"):
            matched = [row for row in matched if _in_window(row[3], tw)]
        if field in ("value_numeric", "value", "last_two_mean", "latest_vs_previous") \
                or p.intent.aggregate == "latest":
            cap = MAX_LATEST_CANDIDATES
        elif field in ("value_numeric_any", "encounter_class") or category in ("condition", "procedure"):
            cap = MAX_EXISTENCE_CANDIDATES
        else:
            cap = MAX_OTHER_CANDIDATES
        shown = matched[:cap]
        if field == "encounter_class":
            searchable = isinstance(pred.get("value"), str) and bool(pred.get("value").strip())
        elif field == "age" or category == "demographic":
            searchable = True
        else:
            searchable = bool(codes or keywords)
        out[cid] = CriterionRetrieval(
            criterion_id=cid, shown=shown, matched=matched,
            truncated=len(matched) > len(shown), window=tw,
            documents_total=len(docs), lines_scanned=len(all_lines),
            search_terms=sorted(keywords)[:40], searchable=searchable,
        )
    stats = {"documents_scanned": len(docs),
             "lines_scanned": len(all_lines),
             "candidate_lines": sum(len(r.shown) for r in out.values()),
             "matched_lines": sum(len(r.matched) for r in out.values()),
             "truncated_criteria": sum(1 for r in out.values() if r.truncated)}
    return out, stats


# ---------------------------------------------------------------------------
# 证据校验（确定性）
# ---------------------------------------------------------------------------

def _norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def _locate_quote(text: str, quote: str) -> Optional[tuple[str, int]]:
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


def _date_ok(date_str: str, doc: NoteDoc, as_of: str) -> bool:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_str or ""):
        return False
    if as_of and date_str > as_of:
        return False
    return date_str == doc.date or date_str in doc.text


def verify_evidence(plan, raw_items: list[dict], docs: list[NoteDoc],
                    terminology, as_of: str) -> list[Evidence]:
    """把 LLM 候选证据校验为 Evidence；对不上原文即丢弃。"""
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
        units = normalize_unit(raw.get("units"))
        extra: dict[str, Any] = {
            "file": doc.path, "line": line, "quote": raw_quote, "date": d,
            "note_date": doc.date, "value": value_str,
            "value_numeric": float(num) if num is not None else None,
            "units": units, "record_type": rtype or criterion.category,
            "observation_id": idx,
        }
        if field in ("condition_any", "condition_active") or table == "conditions":
            dates = re.findall(r"\d{4}-\d{2}-\d{2}", raw_quote)
            onset = dates[0] if dates else d
            m = re.search(r"(?:Resolution recorded|resolved|ended|stop date)\s+(\d{4}-\d{2}-\d{2})",
                          raw_quote, re.IGNORECASE)
            extra["onset"] = onset
            extra["stop"] = m.group(1) if m else None
            d = onset
            extra["date"] = onset
            table = "conditions"
        elif field in ("medication_washout", "medication_stable") or table == "medications":
            dates = re.findall(r"\d{4}-\d{2}-\d{2}", raw_quote)
            start = dates[0] if dates else d
            m = re.search(r"(?:Stop date|stopped|ended)\s+(\d{4}-\d{2}-\d{2})", raw_quote,
                          re.IGNORECASE)
            extra["start"] = start
            extra["stop"] = m.group(1) if m else None
            d = start
            extra["date"] = start
            table = "medications"
        elif field == "encounter_class":
            info = _encounter_info(raw_quote)
            cls = info[1] if info else (raw.get("encounter_class") or raw.get("value"))
            if not (isinstance(cls, str) and cls.strip()):
                continue
            extra["encounter_class"] = str(cls).strip()
            value_str = extra["encounter_class"]
            table = "encounters"
        if table == "observations":
            if num is None and value_str is None:
                continue
            if num is not None and value_str is None:
                value_str = f"{float(num):g}"
        key = (doc.path, line, _norm_ws(raw_quote), value_str,
               None if num is None else float(num))
        if key in seen:
            continue
        seen.add(key)
        out.append(Evidence(
            criterion_id=criterion.criterion_id, table=table,
            description=str(raw.get("description") or "")[:160],
            query=f"notes:{doc.path}", row_ref=f"{doc.path}:L{line}",
            code=None, code_system=None, value=value_str,
            value_numeric=float(num) if num is not None else None,
            units=units, date=d, extra=extra,
        ))
    return out


# ---------------------------------------------------------------------------
# 确定性证据解析：结构化转写行 + 叙事文书行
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


def _structured_evidence(plan, doc: NoteDoc, line_no: int,
                         text: str, line_date: str) -> Optional[Evidence]:
    line = text.strip()
    category = plan.criterion.category
    cid = plan.criterion.criterion_id
    m_entry = re.match(r"[A-Za-z ]+? entry (\d+)", line)
    entry_id = int(m_entry.group(1)) if m_entry else line_no
    base = {"file": doc.path, "line": line_no, "quote": line,
            "note_date": doc.date, "observation_id": entry_id}
    pred = plan.criterion.predicate or {}
    if category == "temporal" or pred.get("field") == "encounter_class":
        if not re.match(r"Encounter\b", line, re.IGNORECASE):
            return None
        info = _encounter_info(line)
        if not info:
            return None
        d, cls = info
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
        return _make_evidence(cid, CATEGORY_TABLE.get(category), "Parsed " + category + " record",
                              doc.path, line_no, line, d, value=None,
                              value_numeric=None, units=None, base=base)
    return None


def _narrative_obs(plan, doc: NoteDoc, line_no: int, line: str,
                   line_date: str, terminology) -> Optional[Evidence]:
    pred = plan.criterion.predicate or {}
    field = pred.get("field")
    if field in ("value_numeric", "value_numeric_any", "last_two_mean", "latest_vs_previous"):
        unit = normalize_unit(pred.get("unit") or getattr(plan.intent, "units", None))
        m = _NUM_UNIT_RE.search(line)
        if not m:
            return None
        labels = _labels_for(plan, terminology)
        if labels:
            low = line.lower()
            chosen = None
            for lab, code in labels:
                if lab and lab in low:
                    chosen = (lab, code)
                    break
            if chosen is None:
                return None
            lab, code = chosen
            tail = line[low.find(lab) + len(lab):]
        else:
            code = plan.concept.codes[0][0] if getattr(plan.concept, "codes", None) else None
            tail = line
        tail = tail.strip()
        tail = re.sub(r"^\s*(?:\([^)]*\)\s*)?(?:was recorded as|[:|])\s*", "", tail, flags=re.IGNORECASE).strip()
        mm = re.match(r"^(-?\d+(?:\.\d+)?)\s*([A-Za-z0-9%\[\]/^]+)", tail)
        if not mm:
            return None
        val = float(mm.group(1))
        u = normalize_unit(mm.group(2))
        if unit and u != unit:
            # 行内单位与条款不一致时仍生成证据，由裁决器判 invalid/insufficient
            pass
        d = _ANY_DATE_RE.search(line)
        d = d.group(0) if d else line_date
        base = {"file": doc.path, "line": line_no, "quote": line.strip(),
                "note_date": doc.date, "observation_id": line_no}
        return _make_evidence(plan.criterion.criterion_id, "observations",
                              "Narrative numeric observation", doc.path, line_no,
                              line.strip(), d, value=f"{val:g}", value_numeric=val,
                              units=u, base=base)
    if field == "value" or (pred.get("field") is None and plan.criterion.category == "observation"):
        labels = _labels_for(plan, terminology)
        if not labels:
            return None
        low = line.lower()
        chosen = None
        for lab, code in labels:
            if lab and lab in low:
                chosen = (lab, code)
                break
        if chosen is None:
            return None
        lab, code = chosen
        tail = line[low.find(lab) + len(lab):].strip()
        tail = re.sub(r"^\s*(?:\([^)]*\)\s*)?(?:was recorded as|[:|])\s*", "", tail, flags=re.IGNORECASE).strip()
        if tail.endswith("."):
            tail = tail[:-1].strip()
        if not tail:
            return None
        dm = _ANY_DATE_RE.search(line)
        d = dm.group(0) if dm else line_date
        base = {"file": doc.path, "line": line_no, "quote": line.strip(),
                "note_date": doc.date, "observation_id": line_no}
        return _make_evidence(plan.criterion.criterion_id, "observations",
                              "Narrative text observation", doc.path, line_no,
                              line.strip(), d, value=tail, value_numeric=None,
                              units=None, base=base)
    return None


def _narrative_cond(plan, doc: NoteDoc, line_no: int, line: str,
                    line_date: str, terminology) -> Optional[Evidence]:
    if plan.criterion.category != "condition":
        return None
    if not _has_cue(line, _CONDS_CUES):
        return None
    pred = plan.criterion.predicate or {}
    if pred.get("field") not in ("condition_any", "condition_active"):
        return None
    labels = _labels_for(plan, terminology)
    low = line.lower()
    if labels:
        if not any(lab and lab in low for lab, _ in labels):
            return None
        code = next(code for lab, code in labels if lab and lab in low)
    else:
        kws = _concept_keywords(plan, terminology)
        if not any(k in low for k in kws):
            return None
        code = plan.concept.codes[0][0] if getattr(plan.concept, "codes", None) else None
    dates = re.findall(r"\d{4}-\d{2}-\d{2}", line)
    if not dates:
        return None
    onset = dates[0]
    m = re.search(r"(?:Resolution recorded|resolved|ended|stop date)\s+(\d{4}-\d{2}-\d{2})",
                  line, re.IGNORECASE)
    stop = m.group(1) if m else None
    base = {"file": doc.path, "line": line_no, "quote": line.strip(),
            "note_date": doc.date, "onset": onset, "stop": stop,
            "observation_id": line_no}
    ev = _make_evidence(plan.criterion.criterion_id, "conditions",
                        "Narrative condition record", doc.path, line_no,
                        line.strip(), onset, value=None, value_numeric=None,
                        units=None, base=base)
    ev.code = code
    ev.code_system = "SNOMED-CT" if code else None
    return ev


def _narrative_med(plan, doc: NoteDoc, line_no: int, line: str,
                   line_date: str, terminology) -> Optional[Evidence]:
    if plan.criterion.category != "medication":
        return None
    if not _has_cue(line, _MED_CUES):
        return None
    kws = _concept_keywords(plan, terminology)
    low = line.lower()
    if kws and not any(k in low for k in kws):
        return None
    dates = re.findall(r"\d{4}-\d{2}-\d{2}", line)
    if not dates:
        return None
    start = dates[0]
    m = re.search(r"(?:Stop date|stopped|ended)\s+(\d{4}-\d{2}-\d{2})", line, re.IGNORECASE)
    stop = m.group(1) if m else None
    code = None
    if getattr(plan.concept, "codes", None):
        for c, _ in plan.concept.codes:
            # 若行内含该药的术语描述主干名则用对应 code
            code = code or c
    base = {"file": doc.path, "line": line_no, "quote": line.strip(),
            "note_date": doc.date, "start": start, "stop": stop,
            "observation_id": line_no}
    ev = _make_evidence(plan.criterion.criterion_id, "medications",
                        "Narrative medication order", doc.path, line_no,
                        line.strip(), start, value=None, value_numeric=None,
                        units=None, base=base)
    ev.code = code
    ev.code_system = "RxNorm" if code else None
    return ev


def _narrative_enc(plan, doc: NoteDoc, line_no: int, line: str,
                   line_date: str) -> Optional[Evidence]:
    pred = plan.criterion.predicate or {}
    if plan.criterion.category != "temporal" and pred.get("field") != "encounter_class":
        return None
    info = _encounter_info(line)
    if not info:
        return None
    d = info[0]
    klass = info[1]
    if isinstance(pred.get("value"), str) and klass != pred["value"].strip().lower():
        return None
    base = {"file": doc.path, "line": line_no, "quote": line.strip(),
            "note_date": doc.date, "encounter_class": klass,
            "observation_id": line_no}
    return _make_evidence(plan.criterion.criterion_id, "encounters",
                          f"Narrative encounter class {klass}", doc.path,
                          line_no, line.strip(), d, value=klass,
                          value_numeric=None, units=None, base=base)


def parse_structured_candidates(plan, candidates: list, as_of: str,
                                terminology=None) -> list[Evidence]:
    out: list[Evidence] = []
    seen: set[tuple[str, int]] = set()
    for doc, line_no, text, line_date in candidates:
        if as_of and line_date and line_date > as_of:
            continue
        ev = _structured_evidence(plan, doc, line_no, text, line_date)
        if ev is None:
            ev = _narrative_obs(plan, doc, line_no, text, line_date, terminology)
        if ev is None:
            ev = _narrative_cond(plan, doc, line_no, text, line_date, terminology)
        if ev is None:
            ev = _narrative_med(plan, doc, line_no, text, line_date, terminology)
        if ev is None:
            ev = _narrative_enc(plan, doc, line_no, text, line_date)
        if ev is None or (doc.path, line_no) in seen:
            continue
        seen.add((doc.path, line_no))
        out.append(ev)
    return out


# ---------------------------------------------------------------------------
# 年龄（DOB 优先；回退 "NN y/o" 可行区间）
# ---------------------------------------------------------------------------

_AGE_RE = re.compile(r"(?<![\d-])(\d{1,3})\s*(?:y/o|-year-old|year-old|years old)")
_DOB_RE = re.compile(r"(?:date of birth|birth date|dob)\s*:?\s*(\d{4}-\d{2}-\d{2})", re.IGNORECASE)
_AGE_OPS = {">=": lambda a, b: a >= b, ">": lambda a, b: a > b,
            "<=": lambda a, b: a <= b, "<": lambda a, b: a < b, "=": lambda a, b: a == b}


def _shift_years(d: date, years: int) -> date:
    try:
        return date(d.year + years, d.month, d.day)
    except ValueError:
        return date(d.year + years, d.month, 28)


def _age_at(birth: date, asof: date) -> int:
    return asof.year - birth.year - ((asof.month, asof.day) < (birth.month, birth.day))


def _age_bounds_for_mention(age: int, observed: date) -> tuple[date, date]:
    earliest_birth = _shift_years(observed, -(age + 1)) + timedelta(days=1)
    latest_birth = _shift_years(observed, -age)
    return earliest_birth, latest_birth


def age_evidence_and_status(criterion: Criterion, plan, docs: list[NoteDoc],
                            as_of: str) -> tuple[list[Evidence], Adjudication]:
    asof = date.fromisoformat(as_of)
    pred = criterion.predicate or {}
    op, thr = pred.get("op"), pred.get("value")
    if op not in _AGE_OPS or not isinstance(thr, (int, float)):
        return [], Adjudication(criterion.criterion_id, "insufficient", "年龄条款缺少可用比较谓词")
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
    detail = (f"文书 {evidence[0].date} 记录 {evidence[0].value} 岁；"
              f"推算 {as_of} 年龄区间 {lo}–{hi} 岁，{op} {thr}")
    if ok_lo and ok_hi:
        return evidence, Adjudication(criterion.criterion_id, "met", detail + " → 满足")
    if not ok_lo and not ok_hi:
        return evidence, Adjudication(criterion.criterion_id, "not_met", detail + " → 不满足")
    return evidence, Adjudication(criterion.criterion_id, "insufficient", detail + " → 区间跨阈值，不能确定")


# ---------------------------------------------------------------------------
# 候选证据 LLM 抽取（仅用于确定性解析不了的候选行）
# ---------------------------------------------------------------------------

def build_criteria_block(units: list, terminology=None,
                         candidates_by_cid: Optional[dict[str, list]] = None) -> str:
    lines: list[str] = []
    for p in units:
        c = p.criterion
        cid = c.criterion_id
        lines.append(f"- {cid} [{c.kind}/{c.category}] {c.text}")
        lines.append(f"  解析提示: predicate={getattr(p.intent, 'predicate', None) or c.predicate}; "
                     f"time_window={c.time_window or getattr(p.intent, 'time_window', None)}")
        if terminology is not None:
            hints: list[str] = []
            if getattr(p.intent, "search_terms", None):
                hints.append(" / ".join(p.intent.search_terms))
            for code, sys_ in getattr(p.concept, "codes", []) or []:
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


def build_extract_prompt(units: list, docs: list[NoteDoc], as_of: str,
                         terminology=None, candidates_by_cid: Optional[dict[str, list]] = None) -> str:
    n_lines = sum(len(d.text.splitlines()) for d in docs)
    return _TEMPLATE.format(
        mark=TASK_MARK, as_of=as_of, n_docs=len(docs), n_lines=n_lines,
        criteria_block=build_criteria_block(units, terminology, candidates_by_cid),
    )


def extract_notes_evidence(units: list, docs: list[NoteDoc], llm: LLMClient,
                           as_of: str, terminology=None,
                           candidates_by_cid: Optional[dict[str, list]] = None) -> dict[str, list[dict]]:
    if candidates_by_cid is None:
        candidates_by_cid = shown_map(retrieve_candidates(units, docs, as_of, terminology)[0])
    prompt = build_extract_prompt(units, docs, as_of, terminology, candidates_by_cid)
    messages = [{"role": "system", "content": _SYSTEM}, {"role": "user", "content": prompt}]
    data: Any = None
    for _ in range(2):
        try:
            data = llm.chat_json(messages, temperature=0.0, max_tokens=4000)
            if isinstance(data, dict) and isinstance(data.get("criteria"), dict):
                break
        except (ValueError, KeyError):
            pass
        messages.append({"role": "user",
                         "content": '只输出 JSON：{"criteria": {"<criterion_id>": {"evidence": [...]}, ...}}'})
    out: dict[str, list[dict]] = {}
    if isinstance(data, dict) and isinstance(data.get("criteria"), dict):
        for cid, item in data["criteria"].items():
            if isinstance(item, dict) and isinstance(item.get("evidence"), list):
                out[str(cid)] = [e for e in item["evidence"] if isinstance(e, dict)]
    return out


# ---------------------------------------------------------------------------
# 文本覆盖账本 / 逻辑树输出
# ---------------------------------------------------------------------------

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


def _text_coverage(unit, docs: list[NoteDoc], retr: CriterionRetrieval, *,
                   exhaustive: bool, supplemented: list[str], gap_note: str = "") -> Coverage:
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
        "search_terms": retr.search_terms,
    }
    return Coverage(
        criterion_id=unit.criterion.criterion_id,
        exhaustive=exhaustive,
        codes_searched=set(getattr(unit.concept, "codes", []) or []),
        tables_queried=tables,
        gap_note=gap_note,
        search_scope=scope,
    )


def _leaves_of(plan: CriterionPlan) -> list[LeafPlan]:
    if plan.leaves:
        return plan.leaves
    from .loop import build_leaf_plans  # pragma: no cover - only for legacy cached plans
    _, leaves = build_leaf_plans(plan.criterion, plan.intent, plan.concept, _DUMMY_TERM)
    return leaves


class _DummyTerm:
    def search(self, *a, **k):
        return []


_DUMMY_TERM = _DummyTerm()


# ---------------------------------------------------------------------------
# 状态：初始化 / 补查 / 输出
# ---------------------------------------------------------------------------

def _initial_state(plans: list[CriterionPlan], docs: list[NoteDoc], llm: LLMClient,
                   as_of: str, terminology) -> dict[str, Any]:
    leaf_plans: list[LeafPlan] = []
    leaf_by_id: dict[str, LeafPlan] = {}
    plan_leaves: dict[str, list[str]] = {}
    for p in plans:
        leaves = _leaves_of(p)
        plan_leaves[p.criterion.criterion_id] = [lf.leaf_id for lf in leaves]
        for lf in leaves:
            if lf.leaf_id not in leaf_by_id:
                leaf_by_id[lf.leaf_id] = lf
                leaf_plans.append(lf)
    retr_map, retr_stats = retrieve_candidates(leaf_plans, docs, as_of, terminology)
    evidence_map: dict[str, list[Evidence]] = {}
    supplements_log: dict[str, list[str]] = {lf.leaf_id: [] for lf in leaf_plans}
    age_adj: dict[str, Adjudication] = {}
    llm_used = False
    pending: list[LeafPlan] = []
    for lf in leaf_plans:
        lid = lf.leaf_id
        pred = lf.criterion.predicate or {}
        if pred.get("field") == "age":
            ev, adj = age_evidence_and_status(lf.criterion, lf, docs, as_of)
            evidence_map[lid] = ev
            age_adj[lid] = adj
            continue
        det = parse_structured_candidates(lf, retr_map[lid].shown, as_of, terminology)
        if det:
            evidence_map[lid] = det
        elif retr_map[lid].shown:
            pending.append(lf)
        else:
            evidence_map[lid] = []

    def _llm_extract(subset: list[LeafPlan], cand_map: dict[str, list]) -> dict[str, list[Evidence]]:
        nonlocal llm_used
        if not subset:
            return {}
        llm_used = True
        raw = extract_notes_evidence(subset, docs, llm, as_of, terminology=terminology,
                                     candidates_by_cid=cand_map)
        return {lf.leaf_id: verify_evidence(lf, raw.get(lf.leaf_id, []), docs, terminology, as_of)
                for lf in subset}

    if pending:
        cand = {lf.leaf_id: retr_map[lf.leaf_id].shown for lf in pending}
        evs = _llm_extract(pending, cand)
        for lf in pending:
            evidence_map[lf.leaf_id] = evs.get(lf.leaf_id, [])
    still = [lf for lf in leaf_plans
             if not evidence_map.get(lf.leaf_id)
             and retr_map[lf.leaf_id].shown
             and (lf.criterion.predicate or {}).get("field") != "age"]
    if still:
        cand = {lf.leaf_id: retr_map[lf.leaf_id].shown for lf in still}
        evs = _llm_extract(still, cand)
        for lf in still:
            if evs.get(lf.leaf_id):
                evidence_map[lf.leaf_id] = evs[lf.leaf_id]

    coverage_map: dict[str, Coverage] = {}
    adjud_map: dict[str, Adjudication] = {}
    for lf in leaf_plans:
        lid = lf.leaf_id
        retr = retr_map[lid]
        if (lf.criterion.predicate or {}).get("field") == "age":
            cov = _text_coverage(lf, docs, retr, exhaustive=True,
                                 supplemented=supplements_log[lid])
            adj = age_adj[lid]
        else:
            gaps = []
            if retr.truncated:
                gaps.append(f"候选行截断：matched={len(retr.matched)} > shown={len(retr.shown)}")
            if not retr.searchable:
                gaps.append("未落地任何检索概念（无编码且无检索词），不能声明检索覆盖穷尽")
            cov = _text_coverage(lf, docs, retr,
                                 exhaustive=(not retr.truncated and retr.searchable),
                                 supplemented=supplements_log[lid],
                                 gap_note="；".join(gaps))
            adj = adjudicate_leaf(lf, evidence_map.get(lid, []), cov, as_of)
        coverage_map[lid] = cov
        adjud_map[lid] = adj
    return {
        "plans": plans, "docs": docs, "leaf_plans": leaf_plans,
        "leaf_by_id": leaf_by_id, "plan_leaves": plan_leaves,
        "retr_map": retr_map, "retr_stats": retr_stats,
        "evidence_map": evidence_map, "coverage_map": coverage_map,
        "adjud_map": adjud_map, "supplements_log": supplements_log,
        "supplement_diff": {},
        "llm_used": llm_used, "llm": llm, "as_of": as_of, "terminology": terminology,
    }


def _supplement_state(state: dict[str, Any]) -> None:
    """D 臂覆盖门补查：对候选截断的叶节点展开到全部命中行并重新解析/抽取。"""
    docs = state["docs"]
    as_of = state["as_of"]
    terminology = state["terminology"]
    leaf_by_id = state["leaf_by_id"]
    retr_map = state["retr_map"]
    evidence_map = state["evidence_map"]
    supplements_log = state["supplements_log"]
    llm = state["llm"]
    to_supp = [lf for lf in state["leaf_plans"] if retr_map[lf.leaf_id].truncated]
    if to_supp:
        for lf in to_supp:
            lid = lf.leaf_id
            state["supplement_diff"][lid] = {
                "before": {
                    "status": state["adjud_map"][lid].status,
                    "reason": state["adjud_map"][lid].reason,
                    "exhaustive": state["coverage_map"][lid].exhaustive,
                    "matched_lines": len(retr_map[lid].matched),
                    "candidate_lines": len(retr_map[lid].shown),
                    "evidence": [e.row_ref for e in evidence_map.get(lid, [])],
                }
            }
        need_llm: list[LeafPlan] = []
        for lf in to_supp:
            lid = lf.leaf_id
            retr = retr_map[lid]
            det = parse_structured_candidates(lf, retr.matched, as_of, terminology)
            if det:
                evidence_map[lid] = det
                supplements_log[lid].append(
                    f"expand_candidates {len(retr.shown)}→{len(retr.matched)} (deterministic re-parse)")
            else:
                need_llm.append(lf)
        if need_llm:
            state["llm_used"] = True
            cand = {lf.leaf_id: retr_map[lf.leaf_id].matched for lf in need_llm}
            raw = extract_notes_evidence(need_llm, docs, llm, as_of, terminology=terminology,
                                         candidates_by_cid=cand)
            for lf in need_llm:
                lid = lf.leaf_id
                retr = retr_map[lid]
                evidence_map[lid] = verify_evidence(lf, raw.get(lid, []), docs, terminology, as_of)
                supplements_log[lid].append(
                    f"expand_candidates {len(retr.shown)}→{len(retr.matched)} (LLM re-extract)")
        for lf in to_supp:
            lid = lf.leaf_id
            retr = retr_map[lid]
            cov = _text_coverage(lf, docs, retr, exhaustive=retr.searchable,
                                 supplemented=supplements_log[lid],
                                 gap_note=("" if retr.searchable else
                                           "未落地任何检索概念（无编码且无检索词），不能声明检索覆盖穷尽"))
            state["coverage_map"][lid] = cov
            state["adjud_map"][lid] = adjudicate_leaf(lf, evidence_map.get(lid, []), cov, as_of)
            if lid in state["supplement_diff"]:
                state["supplement_diff"][lid]["after"] = {
                    "status": state["adjud_map"][lid].status,
                    "reason": state["adjud_map"][lid].reason,
                    "exhaustive": cov.exhaustive,
                    "matched_lines": len(retr.matched),
                    "candidate_lines": len(retr.shown),
                    "evidence": [e.row_ref for e in evidence_map.get(lid, [])],
                    "supplements": supplements_log[lid],
                }

    # 仍未穷尽且为负向结论的叶节点 → 转待复核
    for lf in state["leaf_plans"]:
        lid = lf.leaf_id
        cov = state["coverage_map"][lid]
        adj = state["adjud_map"][lid]
        if not cov.exhaustive and adj.status in ("not_met", "expired", "insufficient"):
            cov.gap_note = (cov.gap_note + "；" if cov.gap_note else "") + "覆盖未充分完成，转待复核"
            state["adjud_map"][lid] = Adjudication(
                lid, "insufficient", "覆盖未充分完成，转待复核：" + adj.reason)


def _finalize(state: dict[str, Any], patient_id: str, protocol_id: str,
              arm: str, use_gate: bool, *,
              scenario_results: Optional[dict[str, Adjudication]] = None) -> dict[str, Any]:
    plans = state["plans"]
    docs = state["docs"]
    leaf_by_id = state["leaf_by_id"]
    coverage_map = state["coverage_map"]
    adjud_map = state["adjud_map"]
    evidence_map = state["evidence_map"]
    supplements_log = state["supplements_log"]
    as_of = state["as_of"]

    def logic_out(node: dict) -> dict:
        if node.get("op") in ("AND", "OR"):
            return {"op": node["op"], "children": [logic_out(ch) for ch in node.get("children", [])]}
        lid = node.get("leaf_id")
        lf = leaf_by_id[lid]
        adj = adjud_map[lid]
        cov = coverage_map[lid]
        return {
            "type": "leaf", "leaf_id": lid, "label": lf.criterion.text,
            "predicate": lf.criterion.predicate,
            "time_window": lf.criterion.time_window or lf.intent.time_window,
            "status": adj.status, "reason": adj.reason,
            "evidence": [e.to_output() for e in evidence_map.get(lid, [])],
            "coverage": cov.to_output(),
        }

    criteria_out = []
    adj_for_decision: list[Adjudication] = []
    criteria_objs: list[Criterion] = []
    n_leaves_total = 0
    for p in plans:
        cid = p.criterion.criterion_id
        leaves = _leaves_of(p)
        lids = state["plan_leaves"].get(cid) or [lf.leaf_id for lf in leaves]
        leaf_adjs = {lid: adjud_map[lid] for lid in lids}
        if p.logic is not None:
            status, reason = combine_logic(p.logic, leaf_adjs)
            logic_obj = logic_out(p.logic)
        else:
            lid = lids[0]
            adj = leaf_adjs[lid]
            status, reason = adj.status, adj.reason
            lf = leaf_by_id[lid]
            logic_obj = logic_out({"type": "leaf", "leaf_id": lid})
        # 同一测量可能同时影响多个叶子。仅实验分支传入按整棵树重算的结果。
        if scenario_results and cid in scenario_results:
            resolved = scenario_results[cid]
            status, reason = resolved.status, resolved.reason
        # 聚合覆盖账本（叶节点粒度）
        leaf_covs = [coverage_map[lid] for lid in lids]
        exhaust = all(c.exhaustive for c in leaf_covs)
        codes = sorted({x for c in leaf_covs for x in c.codes_searched})
        tables = sorted({t for c in leaf_covs for t in c.tables_queried})
        gaps = "；".join(dict.fromkeys(c.gap_note for c in leaf_covs if c.gap_note))
        windows = [coverage_map[lid].search_scope.get("window") for lid in lids]
        common_window = windows[0] if windows and all(w == windows[0] for w in windows) else None
        scans = [coverage_map[lid].search_scope for lid in lids]
        scope = {
            "scope_note": "覆盖穷尽指对已提供文书的检索；不代表患者病历本身完整",
            "documents_total": max((s.get("documents_total", len(docs)) for s in scans), default=len(docs)),
            "documents_searched": max((s.get("documents_searched", len(docs)) for s in scans), default=len(docs)),
            "lines_scanned": max((s.get("lines_scanned", 0) for s in scans), default=0),
            "window": common_window,
            "matched_lines": sum(s.get("matched_lines", 0) for s in scans),
            "candidate_lines": sum(s.get("candidate_lines", 0) for s in scans),
            "truncated": any(s.get("truncated") for s in scans),
            "supplements": list(dict.fromkeys(x for s in scans for x in s.get("supplements", []))),
            "search_terms": sorted({x for s in scans for x in (s.get("search_terms") or [])}),
            "leaves": [
                {
                    "leaf_id": lid,
                    "label": leaf_by_id[lid].criterion.text,
                    "predicate": leaf_by_id[lid].criterion.predicate,
                    "time_window": leaf_by_id[lid].criterion.time_window or leaf_by_id[lid].intent.time_window,
                    "status": adjud_map[lid].status,
                    "reason": adjud_map[lid].reason,
                    "matched_lines": coverage_map[lid].search_scope.get("matched_lines", 0),
                    "candidate_lines": coverage_map[lid].search_scope.get("candidate_lines", 0),
                    "truncated": coverage_map[lid].search_scope.get("truncated"),
                    "supplements": coverage_map[lid].search_scope.get("supplements", []),
                    "exhaustive": coverage_map[lid].exhaustive,
                    "codes_searched": sorted({c for c, _ in coverage_map[lid].codes_searched}),
                    "gap_note": coverage_map[lid].gap_note,
                    "evidence_row_refs": [e.row_ref for e in evidence_map.get(lid, [])],
                }
                for lid in lids
            ],
        }
        cov_out = {"codes_searched": codes, "tables_queried": tables,
                   "exhaustive": exhaust, "gap_note": gaps, "search_scope": scope}
        # 展平证据（去重，保留叶序）
        ev_flat: list[dict] = []
        seen_ev = set()
        for lid in lids:
            for e in evidence_map.get(lid, []):
                d = e.to_output()
                key = (d.get("table"), d.get("row_ref"), d.get("date"),
                       d.get("value"), d.get("value_numeric"))
                if key in seen_ev:
                    continue
                seen_ev.add(key)
                ev_flat.append(d)
        criteria_out.append({
            "criterion_id": cid, "status": status, "reason": reason[:800],
            "evidence": ev_flat, "coverage": cov_out, "logic": logic_obj,
        })
        criteria_objs.append(p.criterion)
        adj_for_decision.append(Adjudication(cid, status, reason))
        n_leaves_total += len(lids)

    decision = compute_decision(criteria_objs, adj_for_decision)
    miss = missing_docs(criteria_objs, adj_for_decision)
    n_trunc = sum(1 for r in state["retr_map"].values() if r.truncated)
    n_supp = sum(1 for v in supplements_log.values() if v)
    n_nonexh = sum(1 for c in criteria_out if not c["coverage"]["exhaustive"])
    n_ev = sum(len(c["evidence"]) for c in criteria_out)
    retr_stats = dict(state["retr_stats"])
    steps = [
        {"step": 1, "name": "decompose", "summary": f"拆解 {len(plans)} 条条款（{n_leaves_total} 个逻辑叶节点）"},
        {"step": 2, "name": "ground", "summary": "; ".join(
            f"{lf.leaf_id}->{[c for c, _ in lf.concept.codes]}" for lf in state["leaf_plans"])},
        {"step": 3, "name": "retrieve_notes",
         "summary": (f"逐行扫描 {len(docs)} 份文书 / {retr_stats.get('lines_scanned', 0)} 行；"
                     f"命中 {retr_stats.get('matched_lines', 0)} 行、候选 {retr_stats.get('candidate_lines', 0)} 行、"
                     f"截断叶节点 {n_trunc}；最终证据 {n_ev} 条"
                     f"（LLM 兜底={'是' if state['llm_used'] else '否'}）")},
        {"step": 5, "name": "adjudicate", "summary": "; ".join(
            f"{c['criterion_id']}={c['status']}" for c in criteria_out)},
        {"step": 6, "name": "coverage",
         "summary": (f"覆盖门={'开' if use_gate else '关'}；补查叶节点 {n_supp}；"
                     f"未穷尽条款 {n_nonexh}；覆盖穷尽仅指已提供文书")},
    ]
    return {
        "patient_id": patient_id,
        "protocol_id": protocol_id,
        "arm": arm,
        "mode": "notes",
        "model": state["llm"].model,
        "decision": decision,
        "criteria": criteria_out,
        "missing_docs": miss,
        "trace": {
            "steps": steps,
            "documents_count": len(docs),
            "retrieval": retr_stats,
            "gate": use_gate,
            "supplements": {cid: v for cid, v in supplements_log.items() if v},
            "supplement_diff": state.get("supplement_diff") or {},
            "llm_extraction": state["llm_used"],
            "token_usage": {"prompt": state["llm"].usage.get("prompt", 0),
                            "completion": state["llm"].usage.get("completion", 0)},
            "logic_leaves": n_leaves_total,
        },
    }


def run_text_patient(patient_id: str, protocol_id: str, plan_res: PlanResult,
                     notes_dir: str | Path, llm: LLMClient, as_of: str = "2026-12-15",
                     arm: str = "D", terminology=None,
                     use_gate: Optional[bool] = None) -> dict[str, Any]:
    """自由文本 Agent 流程。arm="D" 启用覆盖门；arm="C" 同流程无覆盖门。"""
    if use_gate is None:
        use_gate = (arm == "D")
    docs = load_patient_docs(notes_dir, patient_id)
    if not docs:
        raise ValueError(f"no note documents for patient {patient_id} under {notes_dir}")
    state = _initial_state(plan_res.plans, docs, llm, as_of, terminology)
    if use_gate:
        _supplement_state(state)
    return _finalize(state, patient_id, protocol_id, arm, use_gate)


def run_text_paired(patient_id: str, protocol_id: str, plan_res: PlanResult,
                    notes_dir: str | Path, llm: LLMClient, as_of: str = "2026-12-15",
                    terminology=None) -> tuple[dict[str, Any], dict[str, Any]]:
    """严格配对 C/D：共享首次检索/解析/抽取结果，仅 D 执行补查。"""
    docs = load_patient_docs(notes_dir, patient_id)
    if not docs:
        raise ValueError(f"no note documents for patient {patient_id} under {notes_dir}")
    initial = _initial_state(plan_res.plans, docs, llm, as_of, terminology)
    c_state = copy.deepcopy(initial)
    d_state = copy.deepcopy(initial)
    _supplement_state(d_state)
    out_c = _finalize(c_state, patient_id, protocol_id, "C", use_gate=False)
    out_d = _finalize(d_state, patient_id, protocol_id, "D", use_gate=True)
    out_c["trace"]["paired_shared_initial"] = True
    out_d["trace"]["paired_shared_initial"] = True
    return out_c, out_d
