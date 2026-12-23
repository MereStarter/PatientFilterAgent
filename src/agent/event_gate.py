"""Event-level checks for the notes CLI and paired experiments.

A patient is the scope of an index. Only retrieved quotes and the headers
of their own documents are used. Source pointers never load another file.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from itertools import product
from math import prod
from pathlib import PurePosixPath
import re

from .conflict_gate import (_MAX_WORLDS, _SAME, _NEGATED, _SIGNED, _REPORT,
                            _quote, _sources, _consensus, apply_consistency)
from .logic_eval import adjudicate_leaf, combine_logic
from .notes import _initial_state, _supplement_state, _finalize, load_patient_docs
from .state import Adjudication
from .units import normalize_unit

_COPY = re.compile(r"\b(?:archived extract|carried forward from|copied from prior|"
                   r"copied patient history|copy\s+#?\d+|historical material only)\b", re.I)
_POINTER = re.compile(r"\b(?:acquisition|measurement|reading|sample)\s+(?:in|from|recorded in)\s+"
                      r"([\w.-]+\.txt)\b", re.I)
_ID = re.compile(r"\b(?:acquisition|measurement|sample|observation)\s+(?:id|ref(?:erence)?)"
                 r"\s*[:#=]?\s*([\w.-]+)", re.I)
_REPEAT = re.compile(r"\b(?:new acquisition|independent reading|separate measurement|"
                     r"repeat measurement|repeat reading|measured again)\b", re.I)


def _file(row):
    return (row.extra or {}).get("file", "")


def _meta(row, headers):
    quote = _quote(row)
    header = headers.get(_file(row), "")
    copied = bool(_COPY.search(header) or _COPY.search(quote))
    pointer = _POINTER.search(header) or _POINTER.search(quote)
    eid = None if _NEGATED.search(quote) or _REPEAT.search(quote) else _ID.search(quote)
    kind = ("copy" if copied else "correction" if _SIGNED.search(quote)
            else "patient_report" if _REPORT.search(quote)
            else "linked_report" if pointer else "record")
    return {"source": kind, "pointer": pointer[1] if pointer else None,
            "acquisition": eid[1].rstrip(".") if eid else None}


def _fingerprint(row, meta):
    # Keep clinical qualifiers, event ids, times and negation. Strip copy indices only.
    text = " ".join(_quote(row).split())
    if meta["source"] == "copy":
        text = re.sub(r"\bcopy\s+#?\d+\b", "copy", text, flags=re.I)
    return (row.table, row.code, row.date, normalize_unit(row.units),
            row.value_numeric, row.value, text)


def link_sources(rows, headers):
    """Return retained evidence, mutually exclusive alternatives and provenance.

    Input is one leaf (one clinical concept) within a single patient.
    """
    index = {r.row_ref:r for r in rows}
    meta = {ref:_meta(r, headers) for ref,r in index.items()}
    buckets = defaultdict(list)
    for ref, r in index.items():
        if _quote(r):
            buckets[_fingerprint(r, meta[ref])].append(ref)
    duplicates = {}
    for refs in buckets.values():
        primary = [ref for ref in refs if meta[ref]["source"] != "copy"]
        if len(primary) > 1:
            continue  # two independent originals could have identical text
        if len({meta[ref]["pointer"] for ref in refs if meta[ref]["pointer"]}) > 1:
            continue
        keeper = primary[0] if primary else min(refs)
        for ref in refs:
            if ref != keeper and meta[ref]["source"] == "copy":
                duplicates[ref] = keeper
    skip = _sources([r for r in rows if r.row_ref not in duplicates])
    numeric = defaultdict(list)
    for ref,r in index.items():
        if ref in skip or ref in duplicates or r.table != "observations":
            continue
        if r.date and r.value_numeric is not None and _file(r):
            numeric[r.date[:10], r.code, normalize_unit(r.units)].append(ref)
    events, unresolved = [], []
    for refs in numeric.values():
        linked = defaultdict(list)
        def same(ref):
            q = _quote(index[ref])
            return bool(_SAME.search(q) and not _NEGATED.search(q) and not _REPEAT.search(q))

        for ref in refs:
            m = meta[ref]
            if m["acquisition"]:
                linked[("acquisition_id",m["acquisition"])].append(ref)
            elif same(ref) and m["source"] != "copy":
                target = m["pointer"]
                candidates = [s for s in refs if s != ref and not same(s)
                              and not _REPEAT.search(_quote(index[s]))
                              and not _NEGATED.search(_quote(index[s]))
                              and meta[s]["source"] != "copy"
                              and (PurePosixPath(_file(index[s])).name == target if target
                                   else _file(index[s]) == _file(index[ref]))]
                if len(candidates) == 1:
                    anchor = candidates[0]
                    eid = meta[anchor]["acquisition"]
                    key = ("acquisition_id",eid) if eid else ("document_reference",anchor)
                    linked[key].extend([anchor,ref])
                elif target or len(candidates) > 1:
                    unresolved.append(ref)
        for (basis, key), members in linked.items():
            unique = list(dict.fromkeys(members))
            if len(unique) < 2:
                continue
            choices = {}
            for ref in unique:
                val = index[ref].value_numeric
                if val in choices:
                    duplicates[ref] = choices[val]
                else:
                    choices[val] = ref
            events.append({"basis":basis, "key":key, "members":unique,
                           "alternatives":list(choices.values()),
                           "cross_file":len({_file(index[x]) for x in unique}) > 1})
    kept = [r for r in rows if r.row_ref not in skip and r.row_ref not in duplicates]
    for ref, parent in list(duplicates.items()):
        while parent in duplicates:
            parent = duplicates[parent]
        duplicates[ref] = parent
    trace = {"sources":meta, "duplicate_of":duplicates, "excluded":skip,
             "events":events, "unresolved":unresolved, "used":[r.row_ref for r in kept]}
    groups = [tuple(sorted(e["alternatives"])) for e in events if len(e["alternatives"])>1]
    return kept, groups, trace


def apply_event_gate(state, *, use_gate):
    headers = {d.path:"\n".join(d.text.split("\n",4)[:4]) for d in state["docs"]}
    decisions, trace = {}, {}
    for p in state["plans"]:
        cid = p.criterion.criterion_id
        lids = state["plan_leaves"][cid]
        leaves, visible, groups = {}, {}, set()
        for lid in lids:
            rows = state["evidence_map"][lid]
            visible[lid], alternatives, leaves[lid] = link_sources(rows, headers)
            groups.update(alternatives)
        detail = trace[cid] = {"leaves":leaves, "worlds":[]}
        groups = sorted(groups)
        affected = {ref for g in groups for ref in g}
        if prod(map(len,groups)) > _MAX_WORLDS or len(affected) != sum(map(len,groups)):
            detail["ambiguous_or_over_limit"] = True
            decisions[cid] = Adjudication(cid, "insufficient", "事件关联不唯一或组合过多，需复核")
            continue
        values = defaultdict(list)
        results = []
        for chosen in product(*groups):
            drop = affected.difference(chosen)
            branch = {}
            for lid in lids:
                info = leaves[lid]
                adj = state["adjud_map"][lid]
                if info["unresolved"]:
                    adj = Adjudication(lid, "insufficient", "原始采集记录无法唯一定位，需复核")
                elif (info["duplicate_of"] or info["excluded"] or info["events"]):
                    cov = state["coverage_map"][lid]
                    rows = [r for r in visible[lid] if r.row_ref not in drop]
                    adj = adjudicate_leaf(state["leaf_by_id"][lid], rows, cov, state["as_of"])
                    if use_gate and not cov.exhaustive and adj.status != "met":
                        adj = Adjudication(lid, "insufficient", "覆盖未完成，需复核")
                    elif info["duplicate_of"] or info["excluded"]:
                        adj = replace(adj, reason=f"合并 {len(info['duplicate_of'])} 条重复引用，"
                                      f"排除 {len(info['excluded'])} 条非有效证据，" + adj.reason)
                branch[lid] = adj
                values[lid].append(adj)
            status, reason = combine_logic(p.logic,branch)
            results.append(Adjudication(cid,status,reason))
            if groups:
                detail["worlds"].append({"chosen":chosen, "status":status,
                                         "leaves":{k:a.status for k,a in branch.items()}})
        for lid, answers in values.items():
            state["adjud_map"][lid] = (_consensus(lid,answers)
                    if any(ref in affected for ref in leaves[lid]["used"]) else answers[0])
        if groups:
            decisions[cid] = _consensus(cid,results)
    return decisions, trace


def _checked_output(state, patient_id, protocol_id, arm, gate, check):
    # Each checker replaces adjudications only. Raw evidence is immutable.
    variant = dict(state, adjud_map=state["adjud_map"].copy())
    decisions, audit = check(variant, use_gate=gate)
    out = _finalize(variant, patient_id, protocol_id, arm, gate, scenario_results=decisions)
    out["trace"]["consistency_check"] = True
    out["trace"]["event_audit" if check is apply_event_gate else "consistency_audit"] = audit
    return out


def run_event_patient(patient_id, protocol_id, plan, notes_dir, llm, *,
                      arm="D", terminology=None, as_of="2026-12-15"):
    """Run one requested arm. C++ never expands the initial candidates."""
    if arm not in ("C", "D"):
        raise ValueError("Expected C or D for event screening")
    docs = load_patient_docs(notes_dir, patient_id)
    if not docs:
        raise ValueError(f"no note documents for patient {patient_id} under {notes_dir}")
    state = _initial_state(plan.plans, docs, llm, as_of, terminology)
    gate = arm == "D"
    if gate:
        _supplement_state(state)
    return _checked_output(state, patient_id, protocol_id, arm + "++", gate, apply_event_gate)


def run_event_paired(patient_id, protocol_id, plan, docs, llm, terminology, as_of="2026-12-15"):
    """Compare previous and new checks on identical pre- and post-supplement evidence."""
    if not docs:
        raise ValueError("Missing patient documents")
    state = _initial_state(plan.plans, docs, llm, as_of, terminology)
    for gate in (False,True):
        if gate:
            _supplement_state(state)
        for suffix, check in (("+",apply_consistency),("++",apply_event_gate)):
            arm = ("D" if gate else "C") + suffix
            out = _checked_output(state, patient_id, protocol_id, arm, gate, check)
            out["trace"]["paired_shared_initial"] = True
            yield out
