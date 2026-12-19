"""构造 toy SQLite 库（工具层自测用，不依赖真实 Synthea 数据）。

严格按 ``data/schema.sql`` 建表，插入 4 名患者覆盖四种典型裁决：
  P1 合格(met) / P2 不满足(not_met) / P3 缺证据(insufficient) / P4 排除(exclusion 命中)。
``AS_OF = 2026-12-18`` 作为「近 6 个月」时间窗的参照日。
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_SQL = REPO_ROOT / "data" / "schema.sql"

AS_OF = "2026-12-18"

# 同义词表（自测用；正式版由数据侧提供 data/synonyms.csv）
SYNONYMS: dict[str, list[tuple[str, str]]] = {
    "type 2 diabetes": [("44054006", "SNOMED-CT")],
    "t2dm": [("44054006", "SNOMED-CT")],
    "type 1 diabetes": [("46635009", "SNOMED-CT")],
    "hba1c": [("4548-4", "LOINC")],
    "a1c": [("4548-4", "LOINC")],
    "egfr": [("33914-3", "LOINC")],
}


def build_toy_db(path: str) -> str:
    path = str(path)
    if os.path.exists(path):
        os.remove(path)
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA_SQL.read_text(encoding="utf-8"))

    conn.executemany(
        "INSERT INTO patients(patient_id,birthdate,deathdate,gender,race,ethnicity,marital_status) "
        "VALUES (?,?,?,?,?,?,?)",
        [
            ("P1", "1969-03-11", None, "F", "white", "nonhispanic", "M"),
            ("P2", "1980-05-20", None, "M", "white", "nonhispanic", "S"),
            ("P3", "1975-02-01", None, "F", "black", "nonhispanic", "M"),
            ("P4", "1990-06-15", None, "M", "asian", "nonhispanic", "S"),
        ],
    )

    conn.executemany(
        "INSERT INTO encounters(encounter_id,patient_id,start,stop,encounter_class,code,description,reason_code,reason_description) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        [
            ("E1", "P1", "2026-10-15T09:00:00Z", "2026-10-15T09:30:00Z", "ambulatory", "185349003", "Encounter for check up", None, None),
            ("E2", "P2", "2026-11-01T10:00:00Z", None, "ambulatory", "185349003", "Encounter for check up", None, None),
            ("E3", "P3", "2026-05-01T10:00:00Z", None, "ambulatory", "185349003", "Encounter for check up", None, None),
        ],
    )

    conn.executemany(
        "INSERT INTO conditions(condition_id,patient_id,encounter_id,start,stop,code,description) "
        "VALUES (?,?,?,?,?,?,?)",
        [
            (1, "P1", "E1", "2020-01-10", None, "44054006", "Diabetes mellitus type 2"),
            (2, "P2", "E2", "2019-03-01", None, "44054006", "Diabetes mellitus type 2"),
            (3, "P3", "E3", "2018-07-20", None, "44054006", "Diabetes mellitus type 2"),
            (4, "P4", None, "2015-05-05", None, "46635009", "Diabetes mellitus type 1"),
        ],
    )

    conn.executemany(
        "INSERT INTO observations(observation_id,patient_id,encounter_id,date,category,code,description,value,value_numeric,units,value_type) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        [
            (1, "P1", "E1", "2026-10-15", "laboratory", "4548-4", "Hemoglobin A1c/Hemoglobin.total", "7.2", 7.2, "%", "numeric"),
            (2, "P1", "E1", "2026-10-15", "laboratory", "33914-3", "Glomerular filtration rate/1.73 sq M.predicted", "70", 70.0, "mL/min/1.73m2", "numeric"),
            (3, "P2", "E2", "2026-11-01", "laboratory", "4548-4", "Hemoglobin A1c/Hemoglobin.total", "8.0", 8.0, "%", "numeric"),
            (4, "P2", "E2", "2026-11-01", "laboratory", "33914-3", "Glomerular filtration rate/1.73 sq M.predicted", "55", 55.0, "mL/min/1.73m2", "numeric"),
            # P3：有 T2DM 但近 6 个月无 HbA1c —— 制造 insufficient
            (5, "P4", None, "2026-01-05", "laboratory", "4548-4", "Hemoglobin A1c/Hemoglobin.total", "7.0", 7.0, "%", "numeric"),
        ],
    )

    conn.executemany(
        "INSERT INTO medications(medication_id,patient_id,encounter_id,start,stop,code,description,reason_code,reason_description) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        [
            (1, "P1", "E1", "2020-01-10", None, "6809", "metformin", "44054006", "Diabetes mellitus type 2"),
            (2, "P2", "E2", "2019-03-01", None, "6809", "metformin", "44054006", "Diabetes mellitus type 2"),
        ],
    )

    conn.executemany(
        "INSERT INTO terminology(code,description,code_system) VALUES (?,?,?)",
        [
            ("44054006", "Diabetes mellitus type 2", "SNOMED-CT"),
            ("46635009", "Diabetes mellitus type 1", "SNOMED-CT"),
            ("73211009", "Diabetes mellitus", "SNOMED-CT"),
            ("4548-4", "Hemoglobin A1c/Hemoglobin.total", "LOINC"),
            ("59261-8", "Hemoglobin A1c/Hemoglobin.total in Blood", "LOINC"),
            ("33914-3", "Glomerular filtration rate/1.73 sq M.predicted", "LOINC"),
            ("6809", "metformin", "RxNorm"),
            ("185349003", "Encounter for check up", "SNOMED-CT"),
        ],
    )

    conn.commit()
    conn.close()
    return path
