"""CLI：对一批患者运行预筛 Agent，输出 CONTRACT §4 的 AgentOutput JSONL。

用法：
    python -m src.agent.run --protocol protocols/PROTO-BP-001.json --arm D \
        --truth data/ground_truth.json --out results/p0_D.jsonl
    python -m src.agent.run --protocol protocols/PROTO-BP-001.json --arm D \
        --patient <uuid> --out /tmp/one.jsonl
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .event_gate import run_event_patient
from .fixed_sql import FIXED_HANDLERS
from .fixed_text import SUPPORTED as FIXED_TEXT_PROTOCOLS, run_fixed_text_patient
from .llm import LLMClient
from .loop import ArmConfig, build_plan, build_semantic_plan, run_patient
from .note_cache import OfflineClient, OfflineExtractionRequired, frozen_inputs
from .notes import list_note_patients, run_text_patient
from .protocol import load_protocol
from ..tools.db import Database
from ..tools.terminology import Terminology, load_synonyms


ARM_CONFIGS = {
    "D": ArmConfig(arm="D", use_gate=True),    # 全套 + 覆盖门（本系统）
    "C": ArmConfig(arm="C", use_gate=False),   # 同流水线，无覆盖门（H2 对照）
}
ARM_CHOICES = sorted([*ARM_CONFIGS, "S", "T"])


def _patients_from_truth(path: Path, protocol_id: str) -> list[str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    out = [r["patient_id"] for r in data["records"] if r["protocol_id"] == protocol_id]
    return out


def _run_text_mode(args, protocol: dict, pid: str) -> int:
    """自由文本病历模式（S/C/D 三臂，同一批文书 + 同一份自然语言协议）。

    - S：固定规则基线（fixed_text.py，无 LLM）
    - C/D 默认启用事件关联与去重，D 先执行覆盖门补查。--legacy 恢复原版 C/D。
    患者数据只来自 --notes-dir 下 .txt 文书；--db 仅用于读取术语表（S 臂无需）。
    """
    arm = "D" if args.arm == "T" else args.arm
    if arm not in ("S", "C", "D"):
        print(f"notes mode expects arm in S/C/D (got {args.arm})", file=sys.stderr)
        return 2
    patients = list(args.patient) or list_note_patients(args.notes_dir)
    if not patients:
        print(f"no patient notes found under {args.notes_dir}", file=sys.stderr)
        return 2
    if args.limit:
        patients = patients[:args.limit]
    as_of = str(protocol.get("as_of") or "2026-12-15")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}

    if arm == "S":
        if pid not in FIXED_TEXT_PROTOCOLS:
            print(f"no fixed-text baseline for protocol {pid}", file=sys.stderr)
            return 2
        print(f"[run] protocol={pid} arm=S mode=notes model=fixed-text "
              f"patients={len(patients)} notes={args.notes_dir}")
        with args.out.open("w", encoding="utf-8") as f:
            for i, patient_id in enumerate(patients, 1):
                out = run_fixed_text_patient(patient_id, protocol, args.notes_dir, as_of=as_of)
                f.write(json.dumps(out, ensure_ascii=False) + "\n")
                f.flush()
                counts[out["decision"]] = counts.get(out["decision"], 0) + 1
                print(f"[{i}/{len(patients)}] {patient_id[:8]} -> {out['decision']}")
        print("[done] decisions:", counts)
        return 0

    def new_client():
        if args.offline:
            return OfflineClient()
        return LLMClient(model=args.model) if args.model else LLMClient()

    planner = new_client()
    if args.offline:
        try:
            plan, terminology = frozen_inputs(protocol)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 2
    else:
        db = Database(str(args.db))
        synonyms = Path("data/synonyms.json")
        terminology = Terminology(db, synonyms=load_synonyms(str(synonyms)) if synonyms.is_file() else None)
        plan = build_semantic_plan(protocol, terminology, planner)
    screen = run_text_patient if args.legacy else run_event_patient
    output_arm = arm if args.legacy else arm + "++"
    print(f"[run] protocol={pid} arm={output_arm} mode=notes model={planner.model} "
          f"patients={len(patients)} notes={args.notes_dir}")
    print("[plan] " + "; ".join(
        f"{p.criterion.criterion_id}: pred={p.intent.predicate} "
        f"codes={[c for c, _ in p.concept.codes]}" for p in plan.plans))
    with args.out.open("w", encoding="utf-8") as f:
        for i, patient_id in enumerate(patients, 1):
            client = new_client()
            try:
                out = screen(patient_id, pid, plan, args.notes_dir, client,
                             as_of=as_of, arm=arm, terminology=terminology)
            except OfflineExtractionRequired as exc:
                print(f"{patient_id}: {exc}", file=sys.stderr)
                return 2
            out["trace"]["offline"] = args.offline
            out["trace"]["model_calls"] = client.calls
            f.write(json.dumps(out, ensure_ascii=False) + "\n")
            f.flush()
            counts[out["decision"]] = counts.get(out["decision"], 0) + 1
            print(f"[{i}/{len(patients)}] {patient_id[:8]} -> {out['decision']}")
    print("[done] decisions:", counts)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--protocol", required=True, type=Path)
    ap.add_argument("--db", type=Path, default=Path("data/ehr.sqlite"))
    ap.add_argument("--truth", type=Path, default=Path("data/ground_truth.json"))
    ap.add_argument("--arm", choices=ARM_CHOICES, default="D",
                    help="默认 D。文书模式 C/D 默认输出 C++/D++，仅 D 补查，T 是 D 的别名")
    ap.add_argument("--legacy", action="store_true",
                    help="仅文书 C/D/T：关闭新版事件核验，保留原版 C/D 用于消融")
    ap.add_argument("--offline", action="store_true",
                    help="仅文书 C/D/T：使用内置 R1 协议计划及术语表，无需数据库和 API")
    ap.add_argument("--notes-dir", type=Path, default=None,
                    help="自由文本病历目录（含 notes/ 与 registration/）；给定时进入文本模式（arm S/C/D，T=D）")
    ap.add_argument("--patient", action="append", default=[], help="可重复指定患者 id")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 例（0=全部）")
    ap.add_argument("--out", type=Path, default=Path("results/out.jsonl"))
    ap.add_argument("--model", default=None, help="覆盖 .env 的模型名")
    args = ap.parse_args(argv)
    if args.notes_dir is None and args.arm == "T":
        ap.error("--arm T 仅适用于 --notes-dir")
    if (args.legacy or args.offline) and (args.notes_dir is None or args.arm == "S"):
        ap.error("--legacy 和 --offline 仅适用于 --notes-dir 的 C/D/T 臂")
    if args.offline and args.model:
        ap.error("--offline 使用冻结计划，不能同时指定 --model")

    protocol = load_protocol(args.protocol)
    pid = protocol["protocol_id"]
    if args.notes_dir is not None:
        return _run_text_mode(args, protocol, pid)

    db = Database(str(args.db))
    patients = list(args.patient)
    if not patients and args.truth.is_file():
        patients = _patients_from_truth(args.truth, pid)
    if not patients:
        print("no patients to run (give --patient or --truth)", file=sys.stderr)
        return 2
    if args.limit:
        patients = patients[:args.limit]

    args.out.parent.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}

    if args.arm == "S":
        handler = FIXED_HANDLERS.get(pid)
        if handler is None:
            print(f"no fixed-SQL handler for protocol {pid}", file=sys.stderr)
            return 2
        print(f"[run] protocol={pid} arm=S model=fixed-sql patients={len(patients)} db={args.db}")
        with args.out.open("w", encoding="utf-8") as f:
            for i, patient_id in enumerate(patients, 1):
                out = handler(patient_id, db)
                f.write(json.dumps(out, ensure_ascii=False) + "\n")
                counts[out["decision"]] = counts.get(out["decision"], 0) + 1
                print(f"[{i}/{len(patients)}] {patient_id[:8]} -> {out['decision']}")
        print("[done] decisions:", counts)
        return 0

    terminology = Terminology(db, synonyms=load_synonyms(str(Path("data/synonyms.json")))) \
        if Path("data/synonyms.json").is_file() else Terminology(db)
    llm = LLMClient(model=args.model) if args.model else LLMClient()
    arm = ARM_CONFIGS[args.arm]

    print(f"[run] protocol={pid} arm={arm.arm} model={llm.model} patients={len(patients)} db={args.db}")
    plan = build_plan(protocol, db, terminology, llm)
    print("[plan] " + "; ".join(
        f"{p.criterion.criterion_id}: table={p.intent.table} codes={[c for c, _ in p.concept.codes]}"
        for p in plan.plans))

    with args.out.open("w", encoding="utf-8") as f:
        for i, patient_id in enumerate(patients, 1):
            out = run_patient(patient_id, pid, plan, db, llm, arm)
            f.write(json.dumps(out, ensure_ascii=False) + "\n")
            f.flush()
            counts[out["decision"]] = counts.get(out["decision"], 0) + 1
            print(f"[{i}/{len(patients)}] {patient_id[:8]} -> {out['decision']}")
    print("[done] decisions:", counts, "| llm calls:", llm.calls)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
