-- PatientFilterAgent 可见病历库 schema（权威 DDL，v0.1）
-- 由 Synthea CSV 转出；数据侧 ETL 必须逐列对齐，不得自行增删列名。
-- 编码体系：conditions/procedures/encounters = SNOMED-CT；medications = RxNorm；
--           observations = LOINC；immunizations = CVX。
-- 日期约定：纯日期 'YYYY-MM-DD'；日期时间 'YYYY-MM-DDTHH:MM:SSZ'（统一零时区）。
--          固定格式下字符串比较 == 时间比较，SQL 可直接 date >= '...'。

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS patients (
    patient_id     TEXT PRIMARY KEY,          -- Synthea "Id"（UUID）
    birthdate      TEXT NOT NULL,             -- 'YYYY-MM-DD'
    deathdate      TEXT,                      -- 可空
    gender         TEXT,
    race           TEXT,
    ethnicity      TEXT,
    marital_status TEXT
);

CREATE TABLE IF NOT EXISTS encounters (
    encounter_id       TEXT PRIMARY KEY,      -- Synthea "Id"
    patient_id         TEXT NOT NULL REFERENCES patients(patient_id),
    start              TEXT NOT NULL,         -- 'YYYY-MM-DDTHH:MM:SSZ'
    stop               TEXT,
    encounter_class    TEXT,                  -- ambulatory / emergency / inpatient / ...
    code               TEXT,                  -- SNOMED-CT
    description        TEXT,
    reason_code        TEXT,
    reason_description TEXT
);
CREATE INDEX IF NOT EXISTS idx_encounters_patient ON encounters(patient_id);
CREATE INDEX IF NOT EXISTS idx_encounters_start   ON encounters(start);

CREATE TABLE IF NOT EXISTS conditions (
    condition_id   INTEGER PRIMARY KEY,       -- 行号（Synthea conditions 无独立 Id）
    patient_id     TEXT NOT NULL REFERENCES patients(patient_id),
    encounter_id   TEXT REFERENCES encounters(encounter_id),
    start          TEXT NOT NULL,             -- 发病 onset
    stop           TEXT,                      -- 缓解（NULL=ongoing）
    code           TEXT NOT NULL,             -- SNOMED-CT
    description    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_conditions_patient ON conditions(patient_id);
CREATE INDEX IF NOT EXISTS idx_conditions_code    ON conditions(code);

CREATE TABLE IF NOT EXISTS medications (
    medication_id     INTEGER PRIMARY KEY,
    patient_id        TEXT NOT NULL REFERENCES patients(patient_id),
    encounter_id      TEXT REFERENCES encounters(encounter_id),
    start             TEXT NOT NULL,
    stop              TEXT,
    code              TEXT NOT NULL,          -- RxNorm
    description       TEXT NOT NULL,
    reason_code       TEXT,
    reason_description TEXT
);
CREATE INDEX IF NOT EXISTS idx_medications_patient ON medications(patient_id);
CREATE INDEX IF NOT EXISTS idx_medications_code    ON medications(code);

CREATE TABLE IF NOT EXISTS procedures (
    procedure_id  INTEGER PRIMARY KEY,
    patient_id    TEXT NOT NULL REFERENCES patients(patient_id),
    encounter_id  TEXT REFERENCES encounters(encounter_id),
    start         TEXT NOT NULL,
    stop          TEXT,
    code          TEXT NOT NULL,              -- SNOMED-CT
    description   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_procedures_patient ON procedures(patient_id);
CREATE INDEX IF NOT EXISTS idx_procedures_code    ON procedures(code);

CREATE TABLE IF NOT EXISTS observations (
    observation_id INTEGER PRIMARY KEY,
    patient_id     TEXT NOT NULL REFERENCES patients(patient_id),
    encounter_id   TEXT REFERENCES encounters(encounter_id),
    date           TEXT NOT NULL,             -- 'YYYY-MM-DD'
    category       TEXT,                      -- laboratory / vital-signs / ...
    code           TEXT NOT NULL,             -- LOINC
    description    TEXT NOT NULL,
    value          TEXT,                      -- 原始字符串值（保留精度）
    value_numeric  REAL,                      -- value_type='numeric' 时解析；否则 NULL
    units          TEXT,
    value_type     TEXT                       -- 'numeric' | 'text'
);
CREATE INDEX IF NOT EXISTS idx_observations_patient ON observations(patient_id);
CREATE INDEX IF NOT EXISTS idx_observations_code    ON observations(code);

CREATE TABLE IF NOT EXISTS immunizations (
    immunization_id INTEGER PRIMARY KEY,
    patient_id      TEXT NOT NULL REFERENCES patients(patient_id),
    encounter_id    TEXT REFERENCES encounters(encounter_id),
    date            TEXT NOT NULL,
    code            TEXT,                     -- CVX
    description     TEXT
);
CREATE INDEX IF NOT EXISTS idx_immunizations_patient ON immunizations(patient_id);

-- 术语查找表（数据侧从 Synthea 数据 distinct 提取；同义词表另行提供）
CREATE TABLE IF NOT EXISTS terminology (
    code        TEXT NOT NULL,
    description TEXT NOT NULL,
    code_system TEXT NOT NULL,                -- SNOMED-CT | RxNorm | LOINC | CVX
    PRIMARY KEY (code, code_system)
);
CREATE INDEX IF NOT EXISTS idx_terminology_desc ON terminology(description);
