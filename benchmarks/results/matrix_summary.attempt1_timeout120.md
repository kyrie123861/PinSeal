# PinSeal（芯印）多厂商大模型横向实测与确定性基线报告

> 生成时间（UTC）：`2026-12-30T02:15:40Z`  
> 运行模式：`multi-model-matrix`  
> 本机 `lceda-pro` CLI 可用：`True`

## 〇、评测协议（开跑前冻结，不可事后改）

- 代码版本：`7f50cf2`
- 每家每案例运行次数：**`1` 次（定死）**
- 冻结指标：`pin_accuracy_pct, pkg_max_dim_error_mm, rule_recall_pct, l1_fault_interception_pct, channel_b_coverage_pct, lceda_validate_pass_pct, avg_elapsed_s, prompt_tokens, completion_tokens, total_tokens`
- 通道 B 覆盖率门槛：`1.0`（逐脚全覆盖才算双通道达标）
- 公平性规则：案例与指标开跑前冻结；失败原始记录全部保留于 raw_runs/；禁止改提示词、挑案例或重跑刷分；如需重跑，旧记录保留并注明原因

---

## 探针核对（开跑前模型标识一致性）

| 模型 | 请求模型名 | 服务端返回 | 一致 | 接入方式 |
|---|---|---|---|---|
| `gpt-6.3-astra` | `gpt-6.3-astra` | `gpt-6.3-astra` | ✅ | relay |
| `deepseek-v4.1-flash-1214-cheap` | `deepseek-v4.1-flash-1214-cheap` | `deepseek-v4.1-flash-1214-cheap` | ✅ | relay |

---

## 一、确定性内核 & 真机 CLI 实测基线（本机 100% 实测）

| 案例 ID | 型号 / 封装 | 预期/实测 Exit | 引脚准确率 | 钢网覆盖/面积比/宽高比 | 真机 `format validate` | 端到端耗时 (s) | 结论 |
|---|---|---|---:|---|---|---:|---|
| `case01_stm32g431_lqfp48` | `STM32G431CBT6` (LQFP-48_7x7mm_P0.5mm) | `0` / `0` | 100.0% | — | PASS (3 files) | 2.2264 | **PASS** |
| `case02_esp32s3_qfn56` | `ESP32-S3` (QFN-56_7x7mm_P0.4mm) | `0` / `0` | 57 pins | 60.0% / 2.152 / 8.607 | PASS (3 files) | 2.3506 | **PASS** |
| `case03_bq25895_wqfn24` | `BQ25895` (WQFN-24_4x4mm_P0.5mm) | `0` / `0` | 25 pins | 59.42% / 1.927 / 7.708 | PASS (3 files) | 2.2196 | **PASS** |
| `case04_fault01_missing_dup` | `STM32G431CBT6` (LQFP-48_7x7mm_P0.5mm) | `2` / `2` | 48 pins | — | N/A | 0.0009 | **PASS** |
| `case04_fault02_power_truth` | `STM32G431CBT6` (LQFP-48_7x7mm_P0.5mm) | `2` / `2` | 48 pins | — | N/A | 0.0010 | **PASS** |
| `case04_fault03_solder_bridge` | `ESP32-S3` (QFN-56_7x7mm_P0.4mm) | `2` / `2` | 57 pins | — | N/A | 0.0010 | **PASS** |
| `case04_l2_soft_halt_resolve` | `STM32G431CBT6` (LQFP-48_7x7mm_P0.5mm) | `0` / `0` | 48 pins | — | N/A | 0.0014 | **PASS** |

### 120 页多封装合成手册（真实 48 脚 `LQFP-48` + `UFQFPN48` 干扰页）`pdf_locator` Token 预算实测

- **总页数**：`120` 页（含目录页、111 页电气特性干扰页、跨 4 页 48 脚引脚表与 1 页 `UFQFPN48` 异封装干扰机械页）
- **命中正文页**：引脚表 `[114, 115, 116, 117, 120]` / 机械尺寸 `[119]` / 布局规则 `[117, 120]`
- **抗干扰校验**：目录页排除首位 `True`；目标 `LQFP-48` 机械页（P119）排在异封装 `UFQFPN48`（P118）之前：`True`
- **估算输入 Token**：`1407` tokens（硬门槛 `≤ 30000` tokens，达标：`True`）
- **定位耗时**：`469 ms`（零 LLM 调用）
- **反例套件 L1 硬熔断拦截率**：`100.0%`；L2 软熔断 → `--resolve` 闭环：`True`

---

## 二、多厂商 LLM 提取评测矩阵

| 评测名 | 厂商 | 模型 | 接入方式 | 状态 | 引脚准确率 | 尺寸最大误差 (mm) | 规则召回率 | L1 熔断拦截率 | 通道B覆盖率(最低) | 幻觉漏检(假绿) | CLI 校验通过率 | 平均耗时 (s) | Prompt / Completion Tokens |
|---|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `gpt-6.3-astra` | OpenAI（GPT，中转） | `gpt-6.3-astra` | 中转 | `EVALUATED` | 60.0% | 0.3 | 0.0% | 100.0% | 0.96 | 0 | — | 192.7218 | 55074 / 4327 |
| `deepseek-v4.1-flash-1214-cheap` | DeepSeek（深度求索，中转） | `deepseek-v4.1-flash-1214-cheap` | 中转 | `EVALUATED` | — | — | — | — | — | 0 | — | 4.1071 | 0 / 0 |
| `glm-4-plus` | 智谱 AI（GLM） | `glm-4-plus` | 官方直连 | `订阅单独验证，待补（账号订阅单独验证，待补）` | — | — | — | — | — | — | — | — | — |
| `gemini-2.5-pro` | Google（Gemini） | `gemini-2.5-pro` | 官方直连 | `订阅单独验证，待补（账号订阅单独验证，待补）` | — | — | — | — | — | — | — | — | — |

> 注：`引脚准确率` 为对照基准 IR 的实测值；`通道B覆盖率(最低)` 为该模型全部案例中
> 通道 B 逐脚编号覆盖率的最低值（门槛 1.0 逐脚全覆盖；覆盖率不足会触发 L2 软熔断，
> 详见 `error_codes` 中 `V3_CHANNEL_B_DEGRADED` 与各案例 `channel_b_coverage`）。

### 失败 / 熔断案例真实根因记录

- **`gpt-6.3-astra`**（OpenAI（GPT，中转））：stm32g431_real_pdf: EXTRACTION_ERROR - RuntimeError: LLM 调用失败（model=gpt-6.3-astra, attempts=2）: Request timed out.
- **`gpt-6.3-astra`**（OpenAI（GPT，中转））：esp32s3_real_pdf: EXTRACTION_ERROR - RuntimeError: LLM 调用失败（model=gpt-6.3-astra, attempts=2）: Request timed out.
- **`gpt-6.3-astra`**（OpenAI（GPT，中转））：bq25895_real_pdf: L1_HARD_HALT (PIN_MISSING_OR_POWER_CONFLICT_L1) - [ERROR/V2_PIN_MISSING_OR_DUPLICATE] 原厂真值表存在而引脚表缺失的脚号：['25']; [REVIEW_REQUIRED/V3_IO_NAME_DIFF] 普通 IO 引脚名拼写差异：脚 3 提取名 "D–" vs 真值 "D-"; [REVIEW_REQUIRED/V3_IO_NAME_DIFF] 普通 IO 引脚名拼写差异：脚 13 提取名 "BAT" vs 真值 "BAT_1"; [REVIEW_REQUIRED/V3_IO_NAME_DIFF] 普通 IO 引脚名拼写差异：脚 14 提取名 "BAT" vs 真值 "BAT_2"; [ERROR/V3_POWER_OR_TRUTH_CONFLICT] 电源/地或原厂真值冲突：脚 15 提取名 "SYS" vs 真值 "SYS_1"; [ERROR/V3_POWER_OR_TRUTH_CONFLICT] 电源/地或原厂真值冲突：脚 16 提取名 "SYS" vs 真值 "SYS_2"; [ERROR/V3_POWER_OR_TRUTH_CONFLICT] 电源/地或原厂真值冲突：脚 17 提取名 "PGND" vs 真值 "PGND_1"; [ERROR/V3_POWER_OR_TRUTH_CONFLICT] 电源/地或原厂真值冲突：脚 18 提取名 "PGND" vs 真值 "PGND_2"; [ERROR/V3_POWER_OR_TRUTH_CONFLICT] 电源/地或原厂真值冲突：脚 19 提取名 "SW" vs 真值 "SW_1"; [ERROR/V3_POWER_OR_TRUTH_CONFLICT] 电源/地或原厂真值冲突：脚 20 提取名 "SW" vs 真值 "SW_2"; [REVIEW_REQUIRED/V3_CHANNEL_B_DEGRADED] 通道 B 覆盖率 96.0%（24/25 脚）低于逐脚全覆盖门槛 100%，双通道零容错未达标（L2 人工签字放行）; [ERROR/V2_PIN_MISSING_OR_DUPLICATE] 封装焊盘编号集合与引脚表不一致：缺 ['EP']，多 ['25']; [ERROR/V4_PACKAGE_DIM_INCONSISTENT] EPAD 与外围焊盘间隙 0.090mm < 0.2mm（短路/桥连高风险）
- **`deepseek-v4.1-flash-1214-cheap`**（DeepSeek（深度求索，中转））：stm32g431_real_pdf: EXTRACTION_ERROR - RuntimeError: LLM 调用失败（不可重试错误，model=deepseek-v4.1-flash-1214-cheap）: Error code: 400 - {'error': {'message': 'response_format type json_schema is unavailable for this model on Chat Completions; use /v1/responses', 'type': 'invalid_request_error'}}
- **`deepseek-v4.1-flash-1214-cheap`**（DeepSeek（深度求索，中转））：esp32s3_real_pdf: EXTRACTION_ERROR - RuntimeError: LLM 调用失败（不可重试错误，model=deepseek-v4.1-flash-1214-cheap）: Error code: 400 - {'error': {'message': 'response_format type json_schema is unavailable for this model on Chat Completions; use /v1/responses', 'type': 'invalid_request_error'}}
- **`deepseek-v4.1-flash-1214-cheap`**（DeepSeek（深度求索，中转））：bq25895_real_pdf: EXTRACTION_ERROR - RuntimeError: LLM 调用失败（不可重试错误，model=deepseek-v4.1-flash-1214-cheap）: Error code: 400 - {'error': {'message': 'response_format type json_schema is unavailable for this model on Chat Completions; use /v1/responses', 'type': 'invalid_request_error'}}
- **`glm-4-plus`**（智谱 AI（GLM））：账号订阅单独验证，待补
- **`gemini-2.5-pro`**（Google（Gemini））：账号订阅单独验证，待补
