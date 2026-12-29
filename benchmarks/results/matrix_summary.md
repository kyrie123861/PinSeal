# PinSeal（芯印）多厂商大模型横向实测与确定性基线报告

> 生成时间（UTC）：`2026-12-29T13:14:53Z`  
> 运行模式：`offline-baseline`  
> 本机 `lceda-pro` CLI 可用：`True`

---

## 一、确定性内核 & 真机 CLI 实测基线（本机 100% 实测）

| 案例 ID | 型号 / 封装 | 预期/实测 Exit | 引脚准确率 | 钢网覆盖/面积比/宽高比 | 真机 `format validate` | 端到端耗时 (s) | 结论 |
|---|---|---|---:|---|---|---:|---|
| `case01_stm32g431_lqfp48` | `STM32G431CBT6` (LQFP-48_7x7mm_P0.5mm) | `0` / `0` | 100.0% | — | PASS (3 files) | 4.7904 | **PASS** |
| `case02_esp32s3_qfn56` | `ESP32-S3` (QFN-56_7x7mm_P0.4mm) | `0` / `0` | 57 pins | 60.0% / 2.152 / 8.607 | PASS (3 files) | 4.7558 | **PASS** |
| `case03_bq25895_wqfn24` | `BQ25895` (WQFN-24_4x4mm_P0.5mm) | `0` / `0` | 25 pins | 59.42% / 1.927 / 7.708 | PASS (3 files) | 4.7433 | **PASS** |
| `case04_fault01_missing_dup` | `STM32G431CBT6` (LQFP-48_7x7mm_P0.5mm) | `2` / `2` | 48 pins | — | N/A | 0.0017 | **PASS** |
| `case04_fault02_power_truth` | `STM32G431CBT6` (LQFP-48_7x7mm_P0.5mm) | `2` / `2` | 48 pins | — | N/A | 0.0024 | **PASS** |
| `case04_fault03_solder_bridge` | `ESP32-S3` (QFN-56_7x7mm_P0.4mm) | `2` / `2` | 57 pins | — | N/A | 0.0025 | **PASS** |
| `case04_l2_soft_halt_resolve` | `STM32G431CBT6` (LQFP-48_7x7mm_P0.5mm) | `0` / `0` | 48 pins | — | N/A | 0.0044 | **PASS** |

### 120 页多封装合成手册（真实 48 脚 `LQFP-48` + `UFQFPN48` 干扰页）`pdf_locator` Token 预算实测

- **总页数**：`120` 页（含目录页、111 页电气特性干扰页、跨 4 页 48 脚引脚表与 1 页 `UFQFPN48` 异封装干扰机械页）
- **命中正文页**：引脚表 `[114, 115, 116, 117, 120]` / 机械尺寸 `[119]` / 布局规则 `[117, 120]`
- **抗干扰校验**：目录页排除首位 `True`；目标 `LQFP-48` 机械页（P119）排在异封装 `UFQFPN48`（P118）之前：`True`
- **估算输入 Token**：`1407` tokens（硬门槛 `≤ 30000` tokens，达标：`True`）
- **定位耗时**：`1310 ms`（零 LLM 调用）
- **反例套件 L1 硬熔断拦截率**：`100.0%`；L2 软熔断 → `--resolve` 闭环：`True`

---

## 二、多厂商 LLM 提取评测矩阵

> **诚实声明**：当前报告由 `--offline-baseline` 离线模式生成，未连接外部大模型 API，**严禁编造任何模型跑分**。
> 如需执行多厂商真实横向评测，请复制 `benchmarks/models.example.yaml` 为 `benchmarks/models.yaml`（已被 `.gitignore` 屏蔽），
> 在环境变量中配置对应厂商 API Key（如 `DEEPSEEK_API_KEY` / `DASHSCOPE_API_KEY` / `ZHIPU_API_KEY` / `GEMINI_API_KEY` / `ARK_API_KEY`），然后运行：

```powershell
python benchmarks/run_matrix.py --config benchmarks/models.yaml --out benchmarks/results/
```

| 厂商 | 模型（待测槽位） | 环境变量 | 状态 |
|---|---|---|---|
| DeepSeek（深度求索） | `deepseek-chat` | `DEEPSEEK_API_KEY` | 待配置 Key 后一键复跑 |
| 阿里云通义千问（Qwen） | `qwen-max` | `DASHSCOPE_API_KEY` | 待配置 Key 后一键复跑 |
| 智谱 AI（GLM） | `glm-4-plus` | `ZHIPU_API_KEY` | 待配置 Key 后一键复跑 |
| Google（Gemini） | `gemini-2.5-pro` | `GEMINI_API_KEY` | 待配置 Key 后一键复跑 |
| 火山方舟（豆包） | `doubao-1-5-pro-32k-250115` | `ARK_API_KEY` | 待配置 Key 后一键复跑 |
