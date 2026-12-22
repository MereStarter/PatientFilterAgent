"""Opt-in consistency checks on already retrieved narrative evidence.

No access to labels, intervention metadata or other arms' evidence. A signed
correction and a patient report remain auditable even when not counted as
a diagnosis or an order. Ambiguous measurements are evaluated jointly.
"""
from __future__ import annotations

import copy
import re
from collections import defaultdict
from itertools import product
from math import prod

from .logic_eval import adjudicate_leaf, combine_logic
from .notes import _finalize, _initial_state, _supplement_state, load_patient_docs
from .state import Adjudication
from .units import normalize_unit

_REF = re.compile(r"\b(?:entry|record)\s+(?:reference|ref|id)\s*[:#]?\s*([\w-]+)", re.I)
_SIGNED = re.compile(r"\bsigned\s+(?:chart\s+)?(?:correction|amendment|retraction)\b", re.I)
_TARGET = re.compile(r"\b(?:diagnosis|entry|record|dx)\s+(?:ref(?:erence)?\s+|id\s+)?#?([\w-]+)", re.I)
_VOID = re.compile(r"\b(?:is void|was voided|is retracted|entered in error|entered on the wrong chart)\b", re.I)
_DENIAL = re.compile(r"\b(?:never (?:been prescribed|taken)|reports no prior|denies (?:ever |prior )?(?:taking|use))\b", re.I)
_REPORT = re.compile(r"\b(?:patient (?:reports|statement|denies|medication history)|self[- ]report)\b", re.I)
_ORDER = re.compile(r"\b(?:rx|prescription|order)\b[^.]*\b(?:started|issued|renewed|placed)\b", re.I)
_SAME = re.compile(r"\bsame (?:cuff |device |blood pressure )?(?:acquisition|measurement|reading|sample)\b", re.I)
_NEGATED = re.compile(r"\b(?:not|never)\s+(?:the\s+)?(?:same|signed|void|retracted|entered)\b", re.I)
_MAX_WORLDS = 32


def _quote(e):
    return (e.extra or {}).get("quote", "")


def _sources(rows):
    """Return excluded row references and why. Never suppress unrelated diagnoses."""
    skip = {}
    corrections = defaultdict(list)
    for e in rows:
        text = _quote(e)
        if (e.table == "medications" and _REPORT.search(text) and _DENIAL.search(text)
                and not _ORDER.search(text)):
            skip[e.row_ref] = "patient_report_only"
        if e.table != "conditions" or not _SIGNED.search(text):
            continue
        skip[e.row_ref] = "correction_notice"
        target = _TARGET.search(text)
        if target and _VOID.search(text) and not _NEGATED.search(text):
            corrections[target[1].casefold()].append(e)
    for e in rows:
        ref = _REF.search(_quote(e))
        if not ref or e.table != "conditions" or e.row_ref in skip:
            continue
        for notice in corrections[ref[1].casefold()]:
            if e.date and notice.date and e.date <= notice.date and e.code == notice.code:
                skip[e.row_ref] = "voided_by:" + notice.row_ref
                break
    return skip


def _alternatives(rows):
    """Do not infer contradiction from same-day readings alone."""
    buckets = defaultdict(dict)
    for e in rows:
        path = (e.extra or {}).get("file")
        if e.table == "observations" and path and e.date and e.value_numeric is not None:
            key = (path, e.date[:10], e.code, normalize_unit(e.units))
            buckets[key][e.row_ref] = e
    for group in buckets.values():
        if len({e.value_numeric for e in group.values()}) < 2:
            continue
        # Avoid conflating unrelated repeat measurements when linkage is ambiguous.
        if (not any(_NEGATED.search(_quote(e)) for e in group.values())
                and sum(not _SAME.search(_quote(e)) for e in group.values()) == 1):
            yield tuple(sorted(group))


def _consensus(cid, results):
    states = sorted({a.status for a in results})
    if len(states) == 1:
        return Adjudication(cid, states[0], f"同次测量的各取值均得出 {states[0]}")
    return Adjudication(cid, "insufficient", "同次测量异值改变判定，需核对原始记录 " + "/".join(states))


def apply_consistency(state, *, use_gate):
    """Mutate a private state. Enumerate possible readings per criterion, never per leaf."""
    resolved, audit = {}, {}
    for plan in state["plans"]:
        cid = plan.criterion.criterion_id
        lids = state["plan_leaves"][cid]
        visible = {}
        groups = set()
        exclusions = {}
        for lid in lids:
            rows = state["evidence_map"][lid]
            skip = _sources(rows)
            visible[lid] = [e for e in rows if e.row_ref not in skip]
            groups.update(_alternatives(visible[lid]))
            if skip:
                exclusions[lid] = skip
        if not groups and not exclusions:
            continue
        groups = sorted(groups)
        event = audit[cid] = {"excluded": exclusions, "alternatives": groups, "worlds": []}
        if prod(map(len, groups)) > _MAX_WORLDS:
            resolved[cid] = Adjudication(cid, "insufficient", "候选测量组合过多，需人工核对")
            event["limit_exceeded"] = True
            continue
        affected = {ref for group in groups for ref in group}
        outcomes = defaultdict(list)
        tree_results = []
        for choices in product(*groups):
            drop = affected.difference(choices)
            branch = {}
            for lid in lids:
                rows = visible[lid]
                adj = state["adjud_map"][lid]
                if lid in exclusions or any(e.row_ref in affected for e in rows):
                    cov = state["coverage_map"][lid]
                    adj = adjudicate_leaf(state["leaf_by_id"][lid],
                                          [e for e in rows if e.row_ref not in drop],
                                          cov, state["as_of"])
                    if use_gate and not cov.exhaustive and adj.status != "met":
                        adj = Adjudication(lid, "insufficient", "覆盖未完成，需复核")
                outcomes[lid].append(adj)
                branch[lid] = adj
            status, reason = combine_logic(plan.logic, branch)
            tree_results.append(Adjudication(cid, status, reason))
            event["worlds"].append({"chosen": choices, "status": status,
                                    "leaves": {k: a.status for k, a in branch.items()}})
        for lid, results in outcomes.items():
            if any(e.row_ref in affected for e in visible[lid]):
                state["adjud_map"][lid] = _consensus(lid, results)
            elif lid in exclusions:
                a = results[0]
                state["adjud_map"][lid] = Adjudication(
                    lid, a.status, f"来源核验排除 {len(exclusions[lid])} 条记录，" + a.reason)
        if groups:
            resolved[cid] = _consensus(cid, tree_results)
    return resolved, audit


def run_variants(patient_id, protocol_id, plan_res, notes_dir, llm, terminology, as_of="2026-12-15"):
    """2×2 paired experiment. All variants share initial retrieval and extraction."""
    docs = load_patient_docs(notes_dir, patient_id)
    if not docs:
        raise ValueError(f"No documents for {patient_id}")
    initial = _initial_state(plan_res.plans, docs, llm, as_of, terminology)
    expanded = copy.deepcopy(initial)
    _supplement_state(expanded)
    for base, state in (("C", initial), ("D", expanded)):
        gate = base == "D"
        for check in (False, True):
            arm = base + ("+" if check else "")
            variant = copy.deepcopy(state) if check else state
            resolved, audit = apply_consistency(variant, use_gate=gate) if check else ({}, {})
            out = _finalize(variant, patient_id, protocol_id, arm, gate, scenario_results=resolved)
            out["trace"].update(paired_shared_initial=True, consistency_check=check,
                                consistency_audit=audit)
            yield out
