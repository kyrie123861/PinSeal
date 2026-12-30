# 第二轮工程优化实施规范书（Optimization Round 2 Spec）

> **交接来源**：StrongModel（2026-12-30 14:46）  
> **前置基线**：`0e545f4`（四厂商首轮真实原厂 PDF 完整盲测归档已推送至 `origin/main`）  
> **执行锁位置**：[`PROJECT_STATE.md`](../PROJECT_STATE.md)（已解锁为 `status = READY_FOR_WEAK_MODEL`）  
> **唯一工作区**：`D:\Projects\HardwareAgent`

---

## 一、硬性红线（违背任一条直接回炉）

1. **绝不削弱零容错安全底线**：
   - 真正的电源/地/信号错误（如 `VDD`↔`GND`、`VDDA`↔`VDD`、`VBAT`↔`PA0`、`PA0`↔`PB0`、缺脚/重脚、阻焊桥 `< 0.10 mm`、2/4L 误配 `resin_plugged_6l`、EPAD 缺失尺寸）**必须继续 100% 触发 L1 硬熔断（Exit `2`，0 脏文件）**；
   - 优化 2 的同名电源后缀归一**仅允许**在「去除末尾 `_数字` 后基根完全一致」的极窄安全子集内生效，严禁模糊匹配！
2. **绝不篡改首轮四厂商历史档案**：
   - **严禁修改或覆盖** `benchmarks/results/matrix_results.json`、`benchmarks/results/matrix_summary.md`、`benchmarks/results/raw_runs/`、`benchmarks/results/subscription_raw_outputs/`、`benchmarks/results/frozen_protocol.json` 及任何 `attempt*` / `backup*` 文件！
   - 本轮优化效果通过**单元测试 + 只读离线复算脚本（不写覆盖主矩阵）**验证并回报，等强模型审查通过后再决定是否另开 `v2` 评测。
3. **绝不破坏既有手工计算单测夹具**：
   - `tests/conftest.py` 中的 `make_lqfp48()`（`span=8.4/8.6/8.8`）被 `tests/test_ipc7351.py` 手算 RSS 公式断言依赖，**保持 `conftest.py` 夹具不动**，只修正真实芯片案例文件 `cases/case01_stm32g431_lqfp48/spec_ir.json`（及同步检查 `case04` 依赖）！
4. **严禁越权提交与封版**：
   - 本轮完成后 **严禁 `git commit` / `git push`**，**严禁标 `ALL_DONE`**；
   - 全部门禁跑绿后，回报写入 `PROJECT_STATE.md` 并将顶部 `status` 改回 **`WAITING_STRONG_REVIEW`**。

---

## 二、4 项优化任务详细设计

### 优化 1 · 核校正例基准 `spec_ir.json` 封装尺寸对齐真实原厂手册

- **问题根因**：核对 ST 官方 `tmp/datasheets/stm32g431cb.pdf` P171 `Table 92 (LQFP48 - Mechanical data)` 实证：
  - `D / E`（`span_x / span_y`）官方原值为 **`8.80 / 9.00 / 9.20 mm`**（原 `cases/case01_stm32g431_lqfp48/spec_ir.json` 误写为 `8.4 / 8.6 / 8.8 mm`，导致 3 家大模型精确读对表反而被扣 `0.4 mm` 误差）；
  - `D1 / E1`（`body_x / body_y`）官方原值为 **`6.80 / 7.00 / 7.20 mm`**（原写 `6.9 / 7.0 / 7.1 mm`）；
  - `evidence_page` 在 `DS12589 Rev 6` 中为 **`171`**（原写 `176`）。
- **改动要求**：
  1. 更新 `cases/case01_stm32g431_lqfp48/spec_ir.json` 的 `body_x/y`、`span_x/y`、`evidence_page` 对齐 ST `DS12589 Rev 6` Table 92（`lead_width=0.17/0.22/0.27`、`lead_length=0.45/0.60/0.75` 已与官方一致）；
  2. 同步检查 `cases/case04_fault_injection/fault_01_missing_dup_pin.json`、`fault_02_power_truth_conflict.json`（若沿用 Case 1 封装尺寸则一并同步，确保 Case 4 断言与 L1 拦截不变）；
  3. 核查 `cases/case02_esp32s3_qfn56/spec_ir.json`（`7×7 mm, P0.4 mm, EPAD 4.0×4.0 mm`）与 `cases/case03_bq25895_wqfn24/spec_ir.json`（`4×4 mm, P0.5 mm, EPAD 2.4×2.4 mm`）的标称封装参数与 `evidence_page`（仅在确认 PDF 有明确更准确页码/数值时微调，不可猜测）；
  4. 检查 `tests/test_end_to_end_cases.py`、`tests/test_benchmark_matrix.py` 与 `benchmarks/run_matrix.py` 中合成 PDF（`generate_synthetic_benchmark_pdf` 机械页 D/E/D1/E1 文本与 `case01/spec_ir.json` 同步），确保全部测试通过且 Case 1 仍 0 ERROR 过真机 `format validate`。

---

### 优化 2 · 校验器同名电源脚序号后缀、EPAD 编号别名与破折号安全归一

- **问题根因**（四厂商 12 组真实 PDF 实测直接暴露）：
  1. STM32 / ESP32 / BQ25895 原厂 PDF 引脚表对多个同名电源/复用脚均只写基名（如 `VDD`、`VSS`、`VDD3P3`、`VDDA`、`BAT`、`SYS`、`PGND`、`SW`），而真值表习惯加序号后缀（`VDD_1`、`VSS_2`、`VDD3P3_1`、`BAT_1`）；此前 `_check_v3` 将 `VDD` vs `VDD_1` 判为 L1 `ERROR V3_POWER_OR_TRUTH_CONFLICT`，误杀了 100% 读对引脚的模型；
  2. BQ25895 原厂把 24+1 脚散热焊盘标为 `"EP"`，而 `PackageDimsIR.epad_pin_number` / 真值表常用 `"25"`（即 `str(pin_count + 1)`），导致 `V2` 缺脚与通道 B 覆盖率从 `1.0` 掉到 `0.96`；
  3. 原厂 PDF 偶现 Unicode 短破折号 `D–`（U+2013）或 `D—`（U+2014），与真值 ASCII `D-` 不匹配。
- **改动要求（严格安全边界）**：
  1. **Unicode 破折号/空白归一**（`src/pinseal/verifier/cross_check.py` 与 `benchmarks/run_matrix.py` 的 `_compute_pin_accuracy` 共用同一纯函数，建议放 `src/pinseal/verifier/cross_check.py` 并导出）：
     - 新增 `normalize_pin_name(name: str) -> str`：去首尾空白，将 Unicode 破折号（`\u2010`–`\u2015`、`\u2212`）统一为 ASCII `-`；
     - 新增 `is_indexed_rail_alias(extracted: str, truth: str) -> bool`：
       - 两者先经 `normalize_pin_name(...).upper()`；
       - 仅当**一侧为 `BASE`、另一侧为 `BASE_<正整数>`**（正则 `^([A-Z0-9][A-Z0-9_/\+\-]*?)_(\d+)$`，且 `BASE` 长度 `>= 2`），且两者 `BASE` **逐字符完全相等**时返回 `True`；
       - **反例验证必须为 `False`**：`VDD` vs `VDDA`（`False`）、`VDD` vs `VSS`（`False`）、`VDD_1` vs `VDD_2`（若两边都带不同数字后缀须判 `False`，绝不混淆编号）、`PA0` vs `PA1`（`False`）、`PA0` vs `PA0_WKUP1`（非纯数字后缀，仍走 L2 `V3_IO_NAME_DIFF`，**绝不破坏 Case 4 L2 软熔断测试！**）。
  2. **EPAD 脚号唯一别名归一**（`src/pinseal/ingest/__init__.py`、`src/pinseal/ingest/extract_pins.py`、`src/pinseal/verifier/cross_check.py`）：
     - 当 `chip.package.has_exposed_pad` 为 `True` 且存在唯一期望 EPAD 脚号 `epad_num = chip.package.epad_pin_number or str(chip.package.pin_count + 1)`：
       - 若 `chip.pin_table.pins` 中存在恰好 1 个编号属于 `{"EP", "EPAD", "PAD", "TH", "THERMAL_PAD"}`（大小写不敏感）且 `epad_num` 尚未被占用，在 `normalize_rule_pin_refs`（或新增 `normalize_chip_pin_conventions(chip)`）中将其安全归一为 `epad_num`（并在 `cross_check` / `_channel_b_coverage` 中保持同一口径，同时若真值表用 `"EP"` 而引脚表用 `"25"` 也能单向互认且不产生重复脚）；
       - 若同时存在 `"EP"` 和 `"25"`（说明真的重脚了），**严禁合并，照常触发 L1 `V2_PIN_MISSING_OR_DUPLICATE`**！
  3. **`_check_v3` 命中 `is_indexed_rail_alias` 时的行为**：
     - 不再发 `ERROR V3_POWER_OR_TRUTH_CONFLICT` 或 `REVIEW_REQUIRED V3_IO_NAME_DIFF`；改为记一条 **`INFO`（`code="V3_INDEXED_RAIL_NORMALIZED"`）** 留痕（写明脚号、提取名与真值名），不阻断落盘；
     - 同样在 `benchmarks/run_matrix.py::_compute_pin_accuracy` 中，默认精确匹配口径与归一匹配口径保持一致（建议在 `_compute_pin_accuracy` 中使用 `normalize_pin_name` + `is_indexed_rail_alias` 并更新对应单测与注释，确保校验器与准确率指标口径统一，不出现“校验 PASS 但准确率扣分”的割裂）。
  4. **单测回归（`tests/test_verifier.py`）至少新增 6 项**：
     - `VDD` ↔ `VDD_1` / `VSS` ↔ `VSS_3` / `VDD3P3` ↔ `VDD3P3_2` / `BAT` ↔ `BAT_1` → `INFO V3_INDEXED_RAIL_NORMALIZED`（Exit `0`）；
     - `VDD` vs `VDDA`、`VDD` vs `VSS`、`VDD_1` vs `VDD_2`、`PA0` vs `VBAT` → 仍 100% L1 `ERROR`（Exit `2`）；
     - `PA0` vs `PA0_WKUP1` → 仍走 L2 `REVIEW_REQUIRED`（Exit `3`，Case 4 L2 闭环不受影响）；
     - `D–`（U+2013）vs `D-` → 归一通过；
     - QFN-24 + EPAD 脚写 `"EP"` 对齐 `"25"` → 归一通过且通道 B 覆盖率 `1.0`；同时存在 `"EP"` 与 `"25"` → L1 `ERROR` 拦截。

---

### 优化 3 · 无文字层矢量机械图页自动感知与召回（`src/pinseal/ingest/pdf_locator.py`）

- **问题根因**：实查发现 `bq25895.pdf` 机械图页 **P62–P64** `get_text()` 为 `0` 字符（纯矢量图形，紧跟 P61 `GENERIC PACKAGE VIEW`），`esp32-s3_datasheet_en.pdf` **P77–P78** 也是内嵌矢量图/乱码字体图；现有纯文本打分完全漏掉 P62–P64。
- **改动要求**：
  1. 在 `LocatedPage` 新增只读/布尔标记 `is_vector_or_image_only: bool = False`（默认 `False`，100% 向后兼容）；在 `LocatedDatasheet.summary()` 新增 `"vector_only_package_pages": [p.page_number for p in self.package_pages if p.is_vector_or_image_only]`；
  2. 在 `locate_datasheet_pages()` 扫描 PDF 时，对每个页额外低成本记录 `drawing_count = len(page.get_drawings())` 与 `image_count = len(page.get_images())`；
  3. 识别**机械图锚点页**（含 `GENERIC PACKAGE VIEW` / `PACKAGE OUTLINE` / `MECHANICAL DATA` / `PACKAGING INFORMATION` / `7 Packaging` 等短标题，非目录页）：
     - 若锚点页紧随的连续页（最多向后看 4 页）满足 `len(text.strip()) < 120` 且 `(drawing_count >= 20 or image_count >= 1)`，将其召回为 `package_pages` 候选并标记 `is_vector_or_image_only = True`（分数可设为锚点延续分如 `8.0`，并在存在此类页时确保不被普通正文页挤出 `max_package_pages`）；
     - 若调用方传入 `image_dir`，优先渲染这些 `is_vector_or_image_only` 机械页为 PNG；
     - 在 `extract_package_dims()`（`src/pinseal/ingest/extract_package.py`）中，若 `pages` 中存在 `is_vector_or_image_only=True` 页但 `use_images=False`（未启用 VLM），在返回或日志中不崩溃，并在 `LocatedDatasheet.summary()` 明确暴露该告警字段供 CLI / HTML 报告提示“检测到无文字层矢量机械图页，建议启用 `--use-vlm` 视觉读图”。
  4. **单测回归（`tests/test_pdf_locator.py`）**：
     - 构造含 `GENERIC PACKAGE VIEW` 锚点页 + 紧随的 2 页纯矢量绘制页（`page.draw_rect(...)` × 25，0 文字）的合成 PDF，断言 `locate_datasheet_pages()` 召回这两页进入 `package_pages` 且 `is_vector_or_image_only is True`；
     - （若本机 `tmp/datasheets/bq25895.pdf` 存在，可用 `@pytest.mark.skipif(not Path("tmp/datasheets/bq25895.pdf").is_file(), ...)` 跑真实校验断言 P62–P64 被召回进 `package_pages` 且标为 `vector_only_package_pages`）。

---

### 优化 4 · 真实 PDF Token 预算收窄（目标 `≤ 30k`）+ Headless DRC 就绪防抖

- **Part A · 真实 PDF Prompt Token 收窄**：
  - **现状**：`bq25895` / `esp32` / `stm32` 在 3 阶段 API 累计实计 `prompt_tokens` 为 `26.1k–41.4k`（超 `30k` 主因有两个：① `max_pinout_pages = 16` 把无关章节页也塞进了 Stage 1；② 三个阶段都用 `json.dumps(model_json_schema())` 把包含长中文 `description` 的完整 JSON Schema 重复塞进 user prompt，而 OpenAI-compatible 的 `response_format=json_schema` 还会再发一份 Schema！）。
  - **改动要求**：
    1. 新增轻量辅助函数 `_compact_json_schema(schema: dict) -> dict`（放 `src/pinseal/ingest/llm_client.py` 或公共模块）：递归剔除 JSON Schema 中仅给人类看的冗余 `title` 字段与过长中文 `description`（仅保留字段类型、`enum`、`required`、`minimum`/`maximum`、`additionalProperties` 与简短核心结构），在 `extract_pins.py` / `extract_package.py` / `extract_rules.py` 拼进 `user_prompt` 时使用精简 Schema（**绝不改变 Pydantic 校验模型本身的任何约束**）；
    2. 在 `src/pinseal/ingest/pdf_locator.py` 中，将 `locate_datasheet_pages()` 默认 `max_pinout_pages` 调整为 `12`（仍完整覆盖 STM32 10+ 页跨页引脚表，确保 `test_120_page_multi_package_pdf_continuation_and_target_pkg` 10 页续表全部命中）并提高 `pinout` 续表召回的噪音过滤（避免将纯电气特性表误抓进引脚页），使 `format_pages_for_prompt` 默认 `Stage 1 max_chars` 从 `50_000` 收敛至 `36_000`、`Stage 2/3` 从 `25_000` 收敛至 `18_000`；
    3. 实测验证：对本机 3 份真实原厂 PDF（`stm32g431cb.pdf` 198p / `esp32-s3_datasheet_en.pdf` 87p / `bq25895.pdf` 65p）统计 3 阶段完整 user_prompt + system_prompt 字符总长 `/ 4`，确认 3 颗芯片均**显著低于 `25,000` tokens**（留足校验重试余量也在 `30,000` 以内），且 ST 48 脚 / ESP32 57 脚 / BQ25895 25 脚引脚表页 **0 漏页**！
- **Part B · 真机 Headless DRC 启动时序防抖（`src/pinseal/eda/lceda_cli.py`）**：
  - **现状**：弱模型此前实测全量 `pytest` 时，`test_headless_drc_case2_rules_readback` 偶发 2 次就绪超时（隔离必过、`session list` 零残留）。
  - **改动要求**：
    - 检查 `src/pinseal/eda/lceda_cli.py` 中的 `_OPEN_DOC_CODE_TEMPLATE` 与 `run_headless_drc()`：将 JS 轮询次数由当前值适当加宽（例如最多 `20` 次 × `1.5s`，总上限 `30s`），并在 `open_doc_wait_seconds` 默认值微调为 `1.5`；若 `invoke_js` 打开文档偶发返回 `ready: false`，保留 `finally` 中 `session close --destroy` 不变。

---

## 三、提审前必跑门禁（全部实跑并回填 `PROJECT_STATE.md`）

1. `python -m ruff check src tests scripts benchmarks` → **`All checks passed!`**
2. 无客户端仿真：`LCEDA_PRO_EXE=C:\nonexistent\lceda.exe python -m pytest -q -rs` → **`0 failed`**（记录最新 `passed / skipped` 精确数）
3. 本机完整环境（含全部 9 项 `@requires_lceda`）：`python -m pytest -q` → **`0 failed, 0 skipped`**（连续至少跑 1 次全量；并单独连跑 `test_headless_drc_case2_rules_readback` 2 次验证无抖动）
4. `.\cases\case04_fault_injection\run.ps1` → **`All Case 04 assertions PASSED!`**
5. `lceda-pro session list --json`（经 Python subprocess 解析）→ **`non_closed = 0`**
6. **只读离线复算对比验证（不覆盖主矩阵文件！）**：用临时单行/内存脚本，读取已归档的 `benchmarks/results/subscription_raw_outputs/{gemini-neon,glm-5.3-flash}/` 与 `benchmarks/results/raw_runs/deepseek-v4.1-flash-1214-cheap/` 中的 `extracted_chip_ir`，用优化 1 + 优化 2 后的新 `cross_check` / `_compute_pin_accuracy` / `_compute_pkg_max_error_mm` 复算并打印「优化前 vs 优化后」对比表（重点观察 STM32 / ESP32 是否从 `L1_HARD_HALT` 转为 `PASSED` 且通过真机 `format validate`，同时验证真正故障用例 0 漏检），将实测数字写入 `PROJECT_STATE.md` 回报区；
7. **确认未篡改 `benchmarks/results/` 下任何已归档文件**（`git diff -- benchmarks/results/` 为空），**未执行 `git commit` / `push`**，将 `PROJECT_STATE.md` 顶部 `status` 改回 **`WAITING_STRONG_REVIEW`**、`last_updated_by = WeakModel`。

---

## 四、给用户的简短交接话术（直接复制给弱模型）

> 请严格阅读 `PROJECT_STATE.md` 顶部执行锁与 `docs/optimization_round2_spec.md` 全文，按规范逐项实施优化 1–4（Case 1 基准尺寸对齐原厂 Table 92、同名电源后缀/EPAD 别名/破折号安全归一、无文字层矢量机械图页召回、Prompt Schema 精简压进 30k Token + Headless DRC 防抖），补齐全部回归单测并跑完第三节全部门禁及只读离线复算对比。严禁修改 `benchmarks/results/` 已归档文件、严禁削弱真正故障的 L1 拦截、严禁 `git commit` 或标 `ALL_DONE`。完成后将完整回报写入 `PROJECT_STATE.md` 并将 `status` 改回 `WAITING_STRONG_REVIEW`。
