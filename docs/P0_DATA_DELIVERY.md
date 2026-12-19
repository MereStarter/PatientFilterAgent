# P0 Synthea 数据交接

## 获取与版本

- 两份 SQLite 已直接提交至仓库的 `data/`；拉取 `main` 后即可使用。也可从 [P0 Release 备份下载两份 SQLite 的压缩包](https://github.com/MereStarter/PatientFilterAgent/releases/download/p0-synthea-0857400/P0_Synthea_0857400_databases.zip)（2,392,986 字节；SHA-256 `b8fa4a558eea6da4790d9be2eae3a66d1eaafaa3da575eb47d65ecac1afd19e0`）。此压缩包是额外的 GitHub Release 备份；两份 SQLite 本体已按数据侧要求纳入 Git。
- **本项目 P0 所用的 Synthea 版本是源码提交 [`0857400eacbbecc5a67c7d05740efa227d22db39`](https://github.com/synthetichealth/synthea/commit/0857400eacbbecc5a67c7d05740efa227d22db39)**（提交日期 2026-11-25）。`master-branch-latest` 是滚动版名称，不能替代这个固定提交；队友用滚动版 jar 重跑得到的 57 人库不对应本项目 53 人真值。
- 生成参数：seed `20261215`；参考日期 `2026-12-15`；目标 50 位存活患者；配置文件 [`scripts/pilot.properties`](../scripts/pilot.properties) 只开启 CSV、关闭 FHIR。本次 CSV 共 53 位患者（50 存活、3 死亡）。本机生成使用 JDK 21。

## 安装与核对

通过 Git 拉取时两份库已在 `data/`；使用 Release 备份时，解压后将 `data/ehr.sqlite` 和 `data/ehr_full.sqlite` 放在本仓库的 `data/`。两份文件各 7,917,568 字节；压缩包内 `MANIFEST.json` 记录了逐文件 SHA-256：

| 文件 | SHA-256 | 用途 |
|---|---|---|
| `data/ehr.sqlite` | `662bbfe928e7ebec742cba69f2c230c4599151f0b3c553f5b0178af5c70989d0` | Agent 唯一可读的可见病历 |
| `data/ehr_full.sqlite` | `f31b8c9cfe8ae80caa63bea0a9aff688f145f860c8f5e74e1252980c1ace6dc8` | 只供 oracle 和真值复核 |

Windows 可用 `Get-FileHash data/ehr.sqlite -Algorithm SHA256` 和 `Get-FileHash data/ehr_full.sqlite -Algorithm SHA256` 核对。协议是 `protocols/PROTO-BP-001.json`，28 例真值是 `data/ground_truth.json`；其中 25 例完整库合格、3 例排除，2 例在可见库中故意缺证据。删除的原始行见 `data/p0_removed.json`。

## 从源码重新生成

在 Synthea 源码仓库检出上述完整提交，再从其根目录运行（Windows 用 `run_synthea.bat`，其他平台用 `./run_synthea`）：

```text
run_synthea -s 20261215 -p 50 -r 20261215 -c <PatientFilterAgent绝对路径>/scripts/pilot.properties
```

然后从本仓库根目录依次运行：

```text
python scripts/build_synthea_db.py --csv-dir <Synthea源码目录>/output/csv --schema data/schema.sql --output data/ehr_full.sqlite --report data/p0_import_report.json
python scripts/build_bp_pilot.py --full data/ehr_full.sqlite --visible data/ehr.sqlite --truth data/ground_truth.json --manifest data/p0_removed.json
```

脚本拒绝覆盖已有产物；复跑前先移走旧文件或指定新的输出路径。导入规则会过滤源 CSV 中 1,511 条非 LOINC 观察行，保留 19,062 条 LOINC 观察。重跑结果应与本包的行数及真值计数一致。P0 是工具联调集，不是正式 ≥100 人实验数据。
