# 通道 B 覆盖率门槛与降级标注方案（四审 #7，待用户确认）

> **状态：`IMPLEMENTED`（2026-12-30 已按用户拍板完成编码、单测与模板落地）**  
> **对应：四审整改清单 A 组 #7「消除通道 B 静默降级」**  
> **已落盘实现**：`verification.py`、`extract_pins.py`、`ingest/__init__.py`、`cross_check.py`、`cli.py`、`audit_report.html.j2`、`benchmarks/run_matrix.py` 及对应单测均已实现并通过离线门禁。

---

## 一、现状（问题定位）

| 位置 | 现状 |
|---|---|
| `src/pinseal/ingest/extract_pins.py:427-433` | 未配置 `--truth` / `channel_b_client` / `vlm_client` 时，通道 B 退化为 `extract_pins_deterministic()`（零 LLM 的 PyMuPDF 表格 + 文本行解析） |
| `PinExtractionResult.channel_b_mode` | 只要落到确定性解析就统一标 `"deterministic_table"`，**不区分解析是否成功**；确定性解析返回空表（`det_truth or None`）时 `truth_table=None` |
| `src/pinseal/verifier/cross_check.py:_check_v3` | `truth is None` 直接 `return`（`:106-107`）——**0 覆盖时完全跳过 V3 校验，仍 Exit 0 报 `PASSED`** |
| `src/pinseal/report/html_builder.py:199` / 模板 `:147` | 仅展示 `channel_b_mode` 字符串徽章，无覆盖率数值、无降级警示 |
| `VerificationReport` | 无 `channel_b_coverage` 字段；CLI JSON 与 `audit_report.html` 均无覆盖度记录 |

**净效果**：用户不配任何通道 B 资源跑真实 PDF 时，确定性解析失败（0 覆盖）或只解析到少数几脚（部分覆盖）都会被静默标 `PASSED`，与「异构双通道零容错」的对外宣称不符。

---

## 二、建议改法（5 个改动点）

### 2.1 显式记录覆盖率（`PinExtractionResult` / `IngestResult` / `VerificationReport` / CLI JSON / HTML）
- `PinExtractionResult` 新增显式覆盖率字段：
  - `channel_b_total_pins: int`（通道 A `pin_table.pins` 总数，去重后编号数）
  - `channel_b_verified_pins: int`（通道 B 给出的编号与通道 A 引脚编号交集数；仅统计编号命中，**名称是否一致另由 V3 判定**）
  - `channel_b_coverage: float = verified / total`（`total == 0` 时记 `0.0`）
- `VerificationReport` 新增同样字段（`subject` 旁）：`channel_b_mode: str`、`channel_b_verified_pins: int`、`channel_b_total_pins: int`、`channel_b_coverage: float`、`channel_b_degraded: bool`；`cross_check()` 增加关键字参数 `channel_b_mode: str = "none"`（或由 `IngestResult` 透传，非侵入旧调用）。
- CLI JSON payload 与 `audit_report.html` 顶部新增覆盖率告警横幅（数值 + 百分比 + 降级原因）。

### 2.2 降级模式命名
| 情况 | 命名（建议） |
|---|---|
| 通道 B 正常且覆盖率 ≥ 门槛 | 保留现名（`ground_truth` / `cross_model` / `vlm_coarse` / `deterministic_table`） |
| 确定性解析命中率 低于门槛（含 0 覆盖） | `"deterministic_table_degraded"` |
| 通道 B 完全未产出（空表 / 解析异常） | `"single_channel_unverified"` |
| 用户显式 `--resolve` 或显式 `--allow-degraded`（若采纳）人工放行 | 仍标注降级原因，只放行退出码 |

> 本方案**不自行确定门槛数值**（见第三节问题 1）。推导逻辑做成可配置常量 `CHANNEL_B_COVERAGE_MIN` 由用户拍板。

### 2.3 覆盖不足时的熔断与退出码
**建议默认**（待确认，见第三节问题 2）：
- `channel_b_coverage < CHANNEL_B_COVERAGE_MIN` → `cross_check()` 追加一条 `severity="REVIEW_REQUIRED"`、`code="V3_CHANNEL_B_DEGRADED"` 的 `CheckIssue`
  - 记录 `subject=part_number`，`detail` 写明 `verified/total` 与门槛
  - 因 `VerificationReport.needs_review` 派生关系，**自动 Exit Code 3**（L2 软熔断），导出 `pending_review.json` 含人类可读项 `"pin_or_field": "CHANNEL_B_COVERAGE"`、`"chosen_value": ""`、`allow_custom=false`
  - 用户人工签字 `--resolve` 时沿用四审 #8 白名单机制：`chosen_value` 需为显式确认串（如 `"ACK_DEGRADED"`）或在 `instructions` 里说明，经过既有 `apply_adjudications()` 后再复验；批准放行后 Exit 0，报告仍保留 `channel_b_degraded=true` 与覆盖率数值，**永不把覆盖率不足伪装成 `PASSED`**
- 写出 `audit_report.html` 顶部红/黄牌警示（沿用现有模板 badge 与 KPI tile）
- 离线 IR 模式（`channel_b_mode="offline_ir"` / `"ground_truth"` 直接由用户传入的 IR + truth）是否也纳入本门槛？见第三节问题 3。

### 2.4 与现有测试/案例的兼容
| 现有行为 | 影响（需确认） |
|---|---|
| `cases/case01~03` `run.ps1` 均传 `--truth`（`ground_truth` 模式），覆盖率按 truth ∩ pin_table 计算 | Case 1 = 48/48 = 100%，不受影响 |
| `cases/case04_fault_injection` 的 L1 用例走 `--truth` | 不受影响（但其中 Fault 1 缺第 48 脚会同时有 V1 + 覆盖率 47/48=97.9% < 门槛？需确认门槛/规则：L1 本身 Exit 2 优先，L2 项仅作补充，不改变 Exit 2 优先级） |
| `tests/test_pdf_locator.py::test_channel_b_modes_and_independence` 断言 `res_det.channel_b_mode == "deterministic_table"` | 若 0 覆盖改名为 `single_channel_unverified`，需同步改断言或给测试限定自造页覆盖 100% |
| `tests/test_cli_pipeline.py::test_build_end_to_end_with_mocked_llm_pass_and_halt` 模拟 PDF 无 truth 走 deterministic | 会被 L2 影响（若覆盖率不足）→ 需确认该测试的合成 PDF 确定性解析覆盖率，必要时补/放行 |
| `benchmarks/run_matrix.py` 离线基线 case01 `100%`（true）与 case02/03 `null` | 离线基线走“无 LLM 直喂 IR”，不受 `channel_b` 门槛影响（待第三节问题 3 确认） |
| `src/pinseal/ingest/__init__.py:97 metrics_summary()` | 新增通道 B 字段同步进 `ingest` JSON |

### 2.5 报告与文档同步
- `README.md` 第八节/「诚实已知局限性」补一句：通道 B 覆盖率低于门槛时触发 L2 软熔断、不静默通过；
- `ACCEPTANCE.md` 第二节 O-1~O-3 与回归门禁同步；
- `skill/SKILL.md` SOP 补充降级处置建议。

---

## 三、用户已拍板决策与最终实现（2026-12-30 已落地）

1. **`CHANNEL_B_COVERAGE_MIN = 1.0`**（逐脚 100% 覆盖才算双通道达标）：
   - `ground_truth` / `cross_model` / `deterministic_table` / `single_channel_unverified` 统一纳入 `CHANNEL_B_GATED_MODES`；
   - `vlm_coarse` 豁免逐脚覆盖率门禁，但报告与 HTML 顶部必须显式标注“结构粗检（仅核总脚数/分布/Pin1/电源地，未逐脚核对引脚名）”。
2. **覆盖不足默认结果**：默认 L2 `REVIEW_REQUIRED`（`code="V3_CHANNEL_B_DEGRADED"`，Exit Code `3`），绝不静默 Exit `0`。
3. **`--resolve` 签字串形态**：固定字符串 **`ACK_CHANNEL_B_DEGRADED`**（`exact_match_only` 严格逐字匹配，禁止 `allow_custom` 自定义第三值）；签字放行后退出码为 `0`，但 `VerificationReport.channel_b_degraded` 与覆盖率数值**永久保留**，HTML 顶部明确提示“已人工签字放行，降级标注保留”。
4. **离线 `build-from-ir`（`offline_ir`）**：豁免逐脚覆盖率门禁（纳入 `CHANNEL_B_EXEMPT_MODES`），但 HTML 看板显式标注“离线 build-from-ir · 未经真实 PDF 提取验证”。
5. **进入在线横测指标**：`benchmarks/run_matrix.py` 已将 `channel_b_coverage_pct` 纳入冻结指标表（取各案例最低覆盖率），逐案例落盘 `channel_b_mode` 与 `channel_b_coverage`。

---

## 四、拟新增/修改文件（确认后才动手）

- `src/pinseal/models/verification.py`：`VerificationReport` 增加 `channel_b_*` 字段与派生 `channel_b_degraded`（`extra="forbid"` 兼容既有序列化；注意 `_DERIVED_KEYS` 是否需把新派生键纳入剥除，与 `verification.py:19` 同策略）
- `src/pinseal/ingest/extract_pins.py`：`PinExtractionResult` 增加 `channel_b_total_pins/verified_pins/coverage` 计算与降级模式常量；`extract_pins_dual_channel()` 透传
- `src/pinseal/ingest/__init__.py`：`IngestResult` 汇总字段 + `metrics_summary()`
- `src/pinseal/verifier/cross_check.py`：新增 `_check_channel_b_coverage()`（`V3_CHANNEL_B_DEGRADED` 或按确认档位）+ `cross_check(..., channel_b_mode=..., channel_b_coverage=...)`
- `src/pinseal/cli.py`：`_run_verified_build()` 透传覆盖率参数，JSON payload 增 `channel_b_coverage`/`channel_b_degraded`，`_write_pending_review` 处理签字项
- `src/pinseal/report/html_builder.py` + `templates/audit_report.html.j2`：顶部覆盖率告警横幅
- 测试：`tests/test_pdf_locator.py`（更新 `channel_b_mode` 断言 + 新增 0 覆盖 / 部分覆盖 / 达标三用例）、`tests/test_cli_pipeline.py`（新增 `<门槛 → Exit 3`、`--resolve → Exit 0` 仍标降级用例）、`tests/test_verifier.py`（`V3_CHANNEL_B_DEGRADED` 用例）
- 文档：`README.md`、`ACCEPTANCE.md`、`skill/SKILL.md`

---

**已按上述 5 项决策完成编码与回归测试（2026-12-30）。**
