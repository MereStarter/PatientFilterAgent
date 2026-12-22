"""自由文本 S 臂：固定规则基线（确定性、无 LLM、不进 Agent 循环）。

与 `fixed_sql.py` / `scripts/run_p1_fixed_sql.py` / `scripts/run_p1_hard_fixed_sql.py`
同一实验定位：读取同一批自由文本病历（仅 `notes/` 与 `registration/` 下的 `.txt`，
不读 SQLite 患者表 / manifest / provenance / 真值），按协议预注册规则给出三态输出。

解析对象是完整转写文本中的结构化行（Observation / Diagnosis / Medication / Encounter entry），
所有阈值、编码集合、时间窗硬编码在本模块（fixed rule），不依赖 LLM 拆条。
支持 4 份 P1 协议 + 3 份 P1-hard 协议。
"""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any, Optional

from .notes import load_patient_docs
from .units import normalize_unit

AS_OF = "2026-12-15"
START = "2023-12-15"
LISINOPRIL = ("197884", "197886", "311354", "314076", "314077")

SUPPORTED = {
    "PROTO-TRIAL-HEALTHY-001", "PROTO-TRIAL-OBESITY-001",
    "PROTO-TRIAL-HTN-001", "PROTO-MEDICARE-IBT-001",
    "PROTO-HARD-BP-TREND-001", "PROTO-HARD-METABOLIC-001",
    "PROTO-HARD-INSURANCE-001",
}

# (protocol_id, criterion_id) -> (op, threshold)
AGE_RULES = {
    ("PROTO-TRIAL-HEALTHY-001", "INC-01"): (">=", 18),
    ("PROTO-TRIAL-OBESITY-001", "INC-01"): (">=", 18),
    ("PROTO-TRIAL-HTN-001", "INC-01"): (">=", 18),
    ("PROTO-MEDICARE-IBT-001", "INC-01"): (">=", 18),
    ("PROTO-TRIAL-HEALTHY-001", "EXC-02"): (">", 75),
    ("PROTO-TRIAL-OBESITY-001", "EXC-02"): (">", 70),
    ("PROTO-HARD-BP-TREND-001", "INC-01"): (">=", 40),
    ("PROTO-HARD-METABOLIC-001", "INC-01"): (">=", 18),
}

# (protocol_id, criterion_id) -> (code, unit, op, threshold)
LATEST_OBS_RULES = {
    ("PROTO-TRIAL-HEALTHY-001", "INC-02"): ("8480-6", "mm[Hg]", ">=", 90),
    ("PROTO-TRIAL-HEALTHY-001", "INC-03"): ("8480-6", "mm[Hg]", "<=", 140),
    ("PROTO-TRIAL-HEALTHY-001", "INC-04"): ("39156-5", "kg/m2", ">=", 18),
    ("PROTO-TRIAL-HEALTHY-001", "INC-05"): ("39156-5", "kg/m2", "<=", 35),
    ("PROTO-TRIAL-OBESITY-001", "INC-02"): ("39156-5", "kg/m2", ">=", 30),
    ("PROTO-TRIAL-OBESITY-001", "EXC-01"): ("8480-6", "mm[Hg]", ">=", 160),
    ("PROTO-TRIAL-HTN-001", "INC-04"): ("8480-6", "mm[Hg]", ">=", 130),
    ("PROTO-TRIAL-HTN-001", "EXC-01"): ("8480-6", "mm[Hg]", ">=", 180),
    ("PROTO-MEDICARE-IBT-001", "INC-03"): ("39156-5", "kg/m2", ">=", 30),
    ("PROTO-HARD-BP-TREND-001", "EXC-01"): ("8480-6", "mm[Hg]", ">=", 180),
    ("PROTO-HARD-METABOLIC-001", "INC-02"): ("39156-5", "kg/m2", ">=", 27),
    ("PROTO-HARD-METABOLIC-001", "INC-03"): ("8480-6", "mm[Hg]", "<", 150),
    ("PROTO-HARD-INSURANCE-001", "INC-02"): ("39156-5", "kg/m2", ">=", 30),
}

CONDITION_RULES = {
    ("PROTO-TRIAL-HEALTHY-001", "EXC-01"): "59621000",
    ("PROTO-TRIAL-HTN-001", "INC-02"): "59621000",
    ("PROTO-HARD-METABOLIC-001", "EXC-01"): "59621000",
}

MED_RULES = {
    ("PROTO-TRIAL-HTN-001", "INC-03"): "2024-01-01",
    ("PROTO-HARD-METABOLIC-001", "EXC-02"): "2024-01-01",
}

INSURANCE_RULES = {
    ("PROTO-MEDICARE-IBT-001", "INC-02"),
    ("PROTO-HARD-INSURANCE-001", "INC-01"),
}

ENCOUNTER_RULES = {
    ("PROTO-HARD-BP-TREND-001", "EXC-02"): ("emergency", "2024-12-15"),
    ("PROTO-HARD-INSURANCE-001", "EXC-01"): ("inpatient", "2024-12-15"),
}

_OBS_RE = re.compile(
    r"^Observation entry (\d+) on (\d{4}-\d{2}-\d{2}):\s*(.*?)\s*"
    r"\(LOINC ([A-Za-z0-9.-]+)\)\s*=\s*(.*?);\s*type\s+(numeric|text)")
_COND_RE = re.compile(
    r"^Diagnosis entry (\d+):\s*(.*?)\s*\(SNOMED ([A-Za-z0-9.-]+)\)"
    r"(?:;\s*onset\s+(\d{4}-\d{2}-\d{2}))?")
_MED_RE = re.compile(
    r"^Medication order (\d+):\s*(.*?)\s*\(RxNorm ([A-Za-z0-9.-]+)\);\s*"
    r"started\s+(\d{4}-\d{2}-\d{2})")
_ENC_RE = re.compile(
    r"^Encounter \S+ began\s+(\d{4}-\d{2}-\d{2})[^;]*;\s*class:\s*([A-Za-z0-9_-]+)")
_DOB_RE = re.compile(r"Date of birth:\s*(\d{4}-\d{2}-\d{2})")

_OPS = {">=": lambda a, b: a >= b, ">": lambda a, b: a > b,
        "<=": lambda a, b: a <= b, "<": lambda a, b: a < b, "=": lambda a, b: a == b}


def _years(birth: str, as_of: str) -> int:
    a = date.fromisoformat(as_of[:10])
    b = date.fromisoformat(birth[:10])
    return a.year - b.year - ((a.month, a.day) < (b.month, b.day))


def _parse(notes_dir: str | Path, patient_id: str) -> dict[str, Any]:
    docs = load_patient_docs(notes_dir, patient_id)
    if not docs:
        raise ValueError(f"no note documents for patient {patient_id} under {notes_dir}")
    data: dict[str, Any] = {
        "docs": docs, "lines": 0, "dob": None,
        "dob_evidence": None, "obs": {}, "cond": [], "meds": [], "enc": [],
    }
    for doc in docs:
        lines = doc.text.splitlines()
        data["lines"] += len(lines)
        for i, line in enumerate(lines, 1):
            s = line.strip()
            if not s:
                continue
            if data["dob"] is None:
                m = _DOB_RE.search(s)
                if m:
                    data["dob"] = m.group(1)
                    data["dob_evidence"] = {
                        "table": "patients", "description": "Date of birth",
                        "query": f"notes:{doc.path}",
                        "row_ref": f"{doc.path}:L{i}",
                        "code": None, "code_system": None,
                        "value": m.group(1), "value_numeric": None,
                        "units": None, "date": doc.date,
                        "extra": {"file": doc.path, "line": i, "quote": s,
                                  "date": doc.date, "birthdate": m.group(1),
                                  "record_type": "demographic"},
                    }
            m = _OBS_RE.search(s)
            if m:
                oid, d, desc, code, rest, vtype = m.groups()
                rec: dict[str, Any] = {
                    "date": d, "obs_id": int(oid), "code": code, "desc": desc,
                    "file": doc.path, "line": i, "text": s,
                    "value": None, "numeric": None, "units": None,
                }
                if vtype == "numeric":
                    mm = re.match(r"^\s*(-?\d+(?:\.\d+)?)\s*([^;]*)$", rest)
                    if not mm:
                        continue
                    rec["numeric"] = float(mm.group(1))
                    rec["value"] = mm.group(1)
                    rec["units"] = normalize_unit(mm.group(2))
                else:
                    rec["value"] = rest.strip()
                data["obs"].setdefault(code, []).append(rec)
                continue
            m = _COND_RE.search(s)
            if m:
                eid, desc, code, onset = m.groups()
                data["cond"].append({
                    "date": onset or doc.date, "entry_id": int(eid), "code": code,
                    "desc": desc, "file": doc.path, "line": i, "text": s,
                })
                continue
            m = _MED_RE.search(s)
            if m:
                eid, desc, code, start = m.groups()
                data["meds"].append({
                    "date": start, "entry_id": int(eid), "code": code,
                    "desc": desc, "file": doc.path, "line": i, "text": s,
                })
                continue
            m = _ENC_RE.search(s)
            if m:
                start, klass = m.groups()
                data["enc"].append({
                    "date": start, "klass": klass, "file": doc.path,
                    "line": i, "text": s,
                })
                continue
            # Development-set adaptation for varied text: match clinical
            # descriptions and dates without requiring export row markers.
            dates = re.findall(r"\d{4}-\d{2}-\d{2}", s)
            if not dates:
                continue
            obs_terms = (
                ("Body mass index (BMI) [Percentile] Per age and sex", "59576-9", True),
                ("Body mass index (BMI) [Ratio]", "39156-5", True),
                ("Systolic Blood Pressure", "8480-6", True),
                ("Primary insurance", "76437-3", False),
            )
            matched_obs = False
            for label, code, numeric in obs_terms:
                if label.lower() not in s.lower():
                    continue
                label_pos = s.lower().find(label.lower())
                tail = s[label_pos + len(label):]
                # Results use ':', '|', or 'was recorded as' across personas.
                value_part = re.split(r"\s*:\s*|\s*\|\s*|\bwas recorded as\b", tail, maxsplit=1)[-1].strip().rstrip(".")
                if numeric:
                    val_match = re.search(r"(-?\d+(?:\.\d+)?)\s*(mm\[Hg\]|kg/m2|%)", value_part, re.I)
                    if not val_match:
                        break
                    val, unit = val_match.groups()
                    rec = {"date": dates[0], "obs_id": data["lines"] + i,
                           "code": code, "desc": label, "file": doc.path,
                           "line": i, "text": s, "value": val,
                           "numeric": float(val), "units": normalize_unit(unit)}
                else:
                    val = value_part.strip()
                    if not val:
                        break
                    rec = {"date": dates[0], "obs_id": data["lines"] + i,
                           "code": code, "desc": label, "file": doc.path,
                           "line": i, "text": s, "value": val,
                           "numeric": None, "units": None}
                data["obs"].setdefault(code, []).append(rec)
                matched_obs = True
                break
            if matched_obs:
                continue
            if "essential hypertension (disorder)" in s.lower() and any(
                    token in s.lower() for token in ("diagnosis", "problem:", "dx ")):
                data["cond"].append({"date": dates[0], "entry_id": data["lines"] + i,
                                     "code": "59621000", "desc": "Essential hypertension (disorder)",
                                     "file": doc.path, "line": i, "text": s})
                continue
            if "lisinopril" in s.lower() and any(
                    token in s.lower() for token in ("prescription", "order", "medication:", "rx ")):
                data["meds"].append({"date": dates[0], "entry_id": data["lines"] + i,
                                     "code": "197884", "desc": s,
                                     "file": doc.path, "line": i, "text": s})
                continue
            for klass in ("emergency", "inpatient"):
                if klass in s.lower() and any(token in s.lower() for token in ("encounter", "visit", "setting:")):
                    data["enc"].append({"date": dates[0], "klass": klass,
                                        "file": doc.path, "line": i, "text": s})
                    break
    return data


def _in_window(rows: list[dict], start: str, end: str = AS_OF, unit: Optional[str] = None) -> list[dict]:
    out = []
    for r in rows:
        if r["date"] < start or r["date"] > end:
            continue
        if unit is not None and normalize_unit(r.get("units")) != unit:
            continue
        out.append(r)
    out.sort(key=lambda r: (r["date"], r.get("obs_id", r.get("entry_id", 0))), reverse=True)
    return out


def _ev_obs(r: dict) -> dict:
    return {
        "table": "observations", "description": r.get("desc", ""),
        "query": f"notes:{r['file']}", "row_ref": f"{r['file']}:L{r['line']}",
        "code": r["code"], "code_system": "LOINC",
        "value": r.get("value"), "value_numeric": r.get("numeric"),
        "units": r.get("units"), "date": r["date"],
        "extra": {"file": r["file"], "line": r["line"], "quote": r["text"],
                  "date": r["date"], "value": r.get("value"),
                  "value_numeric": r.get("numeric"), "units": r.get("units"),
                  "record_type": "observation", "observation_id": r.get("obs_id")},
    }


def _ev_cond(r: dict) -> dict:
    return {
        "table": "conditions", "description": r.get("desc", ""),
        "query": f"notes:{r['file']}", "row_ref": f"{r['file']}:L{r['line']}",
        "code": r["code"], "code_system": "SNOMED-CT",
        "value": None, "value_numeric": None, "units": None, "date": r["date"],
        "extra": {"file": r["file"], "line": r["line"], "quote": r["text"],
                  "date": r["date"], "record_type": "condition",
                  "observation_id": r.get("entry_id")},
    }


def _ev_med(r: dict) -> dict:
    return {
        "table": "medications", "description": r.get("desc", ""),
        "query": f"notes:{r['file']}", "row_ref": f"{r['file']}:L{r['line']}",
        "code": r["code"], "code_system": "RxNorm",
        "value": None, "value_numeric": None, "units": None, "date": r["date"],
        "extra": {"file": r["file"], "line": r["line"], "quote": r["text"],
                  "date": r["date"], "record_type": "medication",
                  "observation_id": r.get("entry_id")},
    }


def _ev_enc(r: dict) -> dict:
    return {
        "table": "encounters", "description": f"Encounter class {r['klass']}",
        "query": f"notes:{r['file']}", "row_ref": f"{r['file']}:L{r['line']}",
        "code": None, "code_system": None,
        "value": r["klass"], "value_numeric": None, "units": None, "date": r["date"],
        "extra": {"file": r["file"], "line": r["line"], "quote": r["text"],
                  "date": r["date"], "encounter_class": r["klass"],
                  "record_type": "encounter"},
    }


def _cov(data: dict, codes: tuple[str, ...] = (), tables: tuple[str, ...] = ("notes", "registration")) -> dict:
    return {
        "codes_searched": list(codes),
        "tables_queried": list(tables),
        "exhaustive": True,
        "gap_note": "",
        "search_scope": {
            "scope_note": "固定规则基线：确定性扫描全部已提供文书；不代表患者病历本身完整",
            "documents_total": len(data["docs"]),
            "documents_searched": len(data["docs"]),
            "lines_scanned": data["lines"],
            "truncated": False,
            "supplements": [],
        },
    }


def _rule(pid: str, cid: str, data: dict, as_of: str) -> tuple[str, str, list[dict], dict]:
    """返回 (status, reason, evidence, coverage)。"""
    key = (pid, cid)
    if key in AGE_RULES:
        if data["dob"] is None:
            return "insufficient", "文书中无出生日期记录", [], _cov(data)
        age = _years(data["dob"], as_of)
        op, thr = AGE_RULES[key]
        ok = _OPS[op](age, thr)
        ev = [data["dob_evidence"]] if data["dob_evidence"] else []
        return ("met" if ok else "not_met"), f"出生日期 {data['dob']}，{as_of} 年龄 {age} 岁，{op}{thr}", ev, _cov(data)
    if key in LATEST_OBS_RULES:
        code, unit, op, thr = LATEST_OBS_RULES[key]
        rows = _in_window(data["obs"].get(code, []), START, as_of, unit)
        if not rows:
            return "insufficient", f"时间窗内无可用 {code} 数值记录", [], _cov(data, (code,))
        v = rows[0]["numeric"]
        ok = _OPS[op](v, thr)
        return ("met" if ok else "not_met"), f"最新 {code}={v} {unit}（{rows[0]['date']}），{op}{thr}", [_ev_obs(rows[0])], _cov(data, (code,))
    if key == ("PROTO-HARD-BP-TREND-001", "INC-02"):
        rows = _in_window(data["obs"].get("8480-6", []), START, as_of, "mm[Hg]")
        if not rows:
            return "insufficient", "时间窗内无可用 8480-6 数值记录", [], _cov(data, ("8480-6",))
        if len(rows) < 2:
            return "not_met", "时间窗内仅 1 次收缩压，不满足至少两次", [_ev_obs(rows[0])], _cov(data, ("8480-6",))
        mean = (rows[0]["numeric"] + rows[1]["numeric"]) / 2
        ok = mean >= 130
        return ("met" if ok else "not_met"), f"最近两次 SBP {rows[0]['numeric']}/{rows[1]['numeric']}，均值 {mean}", [_ev_obs(r) for r in rows[:2]], _cov(data, ("8480-6",))
    if key == ("PROTO-HARD-INSURANCE-001", "INC-03"):
        rows = _in_window(data["obs"].get("39156-5", []), START, as_of, "kg/m2")
        if not rows:
            return "insufficient", "时间窗内无可用 39156-5 数值记录", [], _cov(data, ("39156-5",))
        if len(rows) < 2:
            return "not_met", "时间窗内仅 1 次 BMI，不满足至少两次", [_ev_obs(rows[0])], _cov(data, ("39156-5",))
        ok = rows[0]["numeric"] >= rows[1]["numeric"]
        return ("met" if ok else "not_met"), f"最近两次 BMI {rows[0]['numeric']}/{rows[1]['numeric']}", [_ev_obs(r) for r in rows[:2]], _cov(data, ("39156-5",))
    if key in CONDITION_RULES:
        code = CONDITION_RULES[key]
        rows = [c for c in data["cond"] if c["code"] == code and c["date"] <= as_of]
        rows.sort(key=lambda c: (c["date"], c["entry_id"]), reverse=True)
        if rows:
            return "met", f"诊断 {code}（{rows[0]['date']}）", [_ev_cond(r) for r in rows[:3]], _cov(data, (code,))
        return "not_met", f"已扫描全部文书，未见诊断 {code}", [], _cov(data, (code,))
    if key in MED_RULES:
        start = MED_RULES[key]
        lisin = [m for m in data["meds"] if m["code"] in LISINOPRIL and m["date"] <= as_of]
        inw = sorted([m for m in lisin if m["date"] >= start], key=lambda m: (m["date"], m["entry_id"]), reverse=True)
        if inw:
            return "met", f"时间窗内找到 lisinopril 处方（{inw[0]['date']}）", [_ev_med(inw[0])], _cov(data, LISINOPRIL)
        old = sorted([m for m in lisin if m["date"] < start], key=lambda m: (m["date"], m["entry_id"]), reverse=True)
        if old:
            return "expired", f"仅找到窗口前 lisinopril 处方（{old[0]['date']}）", [_ev_med(old[0])], _cov(data, LISINOPRIL)
        return "not_met", "已扫描全部文书，无 lisinopril 处方记录", [], _cov(data, LISINOPRIL)
    if key in INSURANCE_RULES:
        rows = _in_window(data["obs"].get("76437-3", []), START, as_of)
        if not rows:
            return "insufficient", "时间窗内无主要保险调查记录", [], _cov(data, ("76437-3",))
        v = rows[0]["value"]
        return ("met" if v == "Medicare" else "not_met"), f"最新主要保险回答为 {v!r}（{rows[0]['date']}）", [_ev_obs(rows[0])], _cov(data, ("76437-3",))
    if key in ENCOUNTER_RULES:
        klass, start = ENCOUNTER_RULES[key]
        rows = [e for e in data["enc"] if e["klass"] == klass and start <= e["date"] <= as_of]
        rows.sort(key=lambda e: e["date"], reverse=True)
        if rows:
            return "met", f"时间窗内找到 {klass} 就诊（{rows[0]['date']}）", [_ev_enc(rows[0])], _cov(data, (), ("notes", "registration"))
        return "not_met", f"已扫描全部文书，未见时间窗内 {klass} 就诊", [], _cov(data, (), ("notes", "registration"))
    raise KeyError(f"no fixed-text rule for {key}")


def run_fixed_text_patient(patient_id: str, protocol: dict, notes_dir: str | Path,
                           as_of: str = AS_OF) -> dict[str, Any]:
    pid = protocol["protocol_id"]
    if pid not in SUPPORTED:
        raise KeyError(f"no fixed-text baseline for protocol {pid}")
    data = _parse(notes_dir, patient_id)
    criteria_out = []
    for c in protocol["criteria"]:
        cid = c["criterion_id"]
        st, reason, ev, cov = _rule(pid, cid, data, as_of)
        criteria_out.append({"criterion_id": cid, "status": st, "reason": reason,
                             "evidence": ev, "coverage": cov})
    statuses = {c["criterion_id"]: c["status"] for c in criteria_out}
    if any(s == "insufficient" for s in statuses.values()):
        decision = "pending_review"
    elif any((c["kind"] == "inclusion" and statuses[c["criterion_id"]] in ("not_met", "expired"))
             or (c["kind"] == "exclusion" and statuses[c["criterion_id"]] == "met")
             for c in protocol["criteria"]):
        decision = "ineligible"
    else:
        decision = "eligible"
    missing = [f"需补件以判定 {c['criterion_id']}" for c in criteria_out
               if c["status"] == "insufficient"]
    return {
        "patient_id": patient_id,
        "protocol_id": pid,
        "arm": "S",
        "mode": "notes",
        "model": "fixed-text",
        "decision": decision,
        "criteria": criteria_out,
        "missing_docs": missing,
        "trace": {
            "steps": [{"step": 0, "name": "fixed_text",
                       "summary": f"固定规则基线（无 LLM）：扫描 {len(data['docs'])} 份文书 / {data['lines']} 行"}],
            "documents_count": len(data["docs"]),
            "gate": False,
            "llm_extraction": False,
            "token_usage": {"prompt": 0, "completion": 0},
        },
    }
