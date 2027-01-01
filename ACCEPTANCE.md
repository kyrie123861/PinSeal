# PinSeal（芯印）量化目标验收表（ACCEPTANCE.md）

> **对应方案**：[`PinSeal-全流程开发与分阶段验收方案.md`](./PinSeal-全流程开发与分阶段验收方案.md) §6.1 硬性量化验收门槛表  
> **官方立项名称**：`PinSeal 芯印：芯片手册零容错建库与规则Agent`  
> **验证环境**：Windows 11 · Python `3.14.3` · 嘉立创 EDA 专业版 `JLCEDA Pro 4.1.140 / 4.1.148.7025a4ca`（`D:/Develop/Lceda-pro/lceda-pro.exe`，已双向兼容）  
> **实测时间**：`2026-12-30`（第一节全部数值均为本机真实命令跑出，绝无编造或估算充数）  
> **诚实口径（四审 #4）**：本表拆分为「一、确定性离线内核与真机容器验收（已实测 PASS）」与「二、真实原厂 PDF + 四厂商 LLM 在线/订阅验收（4/4 厂商已全部实测归档，未达标项如实标 `PARTIAL`/`FAIL`，严禁虚标 `PASS`）」。
>
> **真值勘误说明（第二轮优化，v1 原始结果保留不动）**：`benchmarks/results/` 下首轮四厂商历史档案保持只读原样未改动。第二轮核校发现：`cases/case01_stm32g431_lqfp48/spec_ir.json` 原先 `span_x/y=8.4/8.6/8.8 mm`、`body_x/y=6.9/7.0/7.1 mm`、`evidence_page=176` 与 ST 官方 `DS12589 Rev 6` P171 `Table 92 (LQFP48 - Mechanical data)` 存在偏差，已勘误为 `span_x/y=8.8/9.0/9.2 mm`、`body_x/y=6.8/7.0/7.2 mm`、`evidence_page=171`；Case 2 机械图 `evidence_page` 由 `65` 勘误为 `78`（`Figure 7-2`）；Case 3 机械图 `evidence_page` 由 `54` 勘误为 `62`（TI 纯矢量机械图起始页，紧随 P61 `GENERIC PACKAGE VIEW`）。第二节表内数字仍为 v1 原始归档口径，只读离线复算对比见 `PROJECT_STATE.md`。

---

## 一、确定性离线内核与真机容器验收（已实测 PASS）

| # | 验收维度 | 量化 Pass 门槛 | 一键复现命令 | 本机实测结果 | 状态 | 仓库证据路径 |
|---|---|---|---|---|---|---|
| **1** | **离线 IR 对账引脚准确率**（Case 1 `STM32G431CBT6` 机读真值对账；**非真实 PDF LLM 提取准确率**） | **`100%`**（48/48 编号与主名零差错） | `python benchmarks/run_matrix.py --offline-baseline --out benchmarks/results/` | **`100.0%`**（48/48 全匹配，Exit Code `0`）。**口径说明**：该指标为离线 `spec_ir.json` 与机读真值表（ST CubeMX 导出）的确定性对账，全程不涉及 LLM；**Case 2 / Case 3 离线基线仍不自对标**（`matrix_results.json` 中二者 `pin_accuracy_pct` 如实为 `null`，避免拿同一份人工核准表给离线 IR 自评满分），其逐脚核准的 `ground_truth_pins.json` 已用于第二节**真实原厂 PDF 四厂商实测**自动对标 | **PASS**（离线 IR 对账） | [spec_ir.json](./cases/case01_stm32g431_lqfp48/spec_ir.json)、[ground_truth_pins.json](./cases/case01_stm32g431_lqfp48/ground_truth_pins.json)、[matrix_summary.md](./benchmarks/results/matrix_summary.md) |
| **2** | **IPC-7351B 焊盘尺寸与中心距误差** | **`≤ 0.02 mm`**（对比手工标准计算值） | `python -m pytest tests/test_ipc7351.py -v` | 独立手算回归用例已全量覆盖 **`LQFP-48` / `QFN-56(WQFN)` / `SOIC-16` / `HTSSOP-16` / `DFN-10`** 五大封装族；未圆整 RSS 公式手算断言收紧至 **`≤ 0.0001 mm`**（abs=1e-4），0.01 mm 网格圆整后焊盘偏差 **`≤ 0.005 mm`**（网格理论最大值），远优于 `≤ 0.02 mm` 门槛（另在 `test_symbol_partition.py` 补齐 100/144 脚符号多 Unit 拆分回归） | **PASS** | [ipc7351.py](./src/pinseal/solvers/ipc7351.py)、[test_ipc7351.py](./tests/test_ipc7351.py)、[test_symbol_partition.py](./tests/test_symbol_partition.py) |
| **3** | **IPC-7525 分块钢网工艺达标** | 覆盖率 **`50%–75%`**，面积比 **`≥ 0.66`**，宽高比 **`≥ 1.50`**，筋宽 **`≥ 0.25 mm`** | `python -m pytest tests/test_stencil_thermal.py -v` | 覆盖率验收窗口 `[0.50, 0.75]` 与本门槛逐字一致（`COVERAGE_MAX=0.75`）。Case 2 (`ESP32-S3` 4×4 mm EPAD, 3×3)：覆盖率 **`60.0%`**、面积比 **`2.152`**、宽高比 **`8.607`**；Case 3 (`BQ25895` 2.4×2.4 mm EPAD, 2×2)：覆盖率 **`59.42%`**、面积比 **`1.927`**、宽高比 **`7.708`** | **PASS** | [stencil_thermal.py](./src/pinseal/solvers/stencil_thermal.py)、[test_stencil_thermal.py](./tests/test_stencil_thermal.py)、[matrix_summary.md](./benchmarks/results/matrix_summary.md) |
| **4** | **反例套件（Case 4）L1 硬熔断拦截率** | **`100%`**（3/3 返回 Exit Code `2` 且不生成 `.eprj3`） | `.\cases\case04_fault_injection\run.ps1`（或 `bash cases/case04_fault_injection/run.sh`） | **`100.0%`**（Fault 1/2/3 均返回 Exit `2`，目标目录 `0` 个 `.eprj3`/`.esch2`/`.epcb2`/`.ecfg` 脏文件，同时产出红牌 `audit_report.html`） | **PASS** | [case04_fault_injection](./cases/case04_fault_injection/README.md)、[test_end_to_end_cases.py](./tests/test_end_to_end_cases.py) |
| **5** | **L2 软熔断与人工裁决闭环（含通道 B 覆盖率门禁）** | 注入单脚 IO 拼写差异或通道 B 覆盖率 `< 100%` 返回 Exit Code `3`；合法 `--resolve` 后返回 `0` 并落盘 | `python -m pytest tests/test_verifier.py tests/test_cli_pipeline.py tests/test_end_to_end_cases.py -v` | ① 注入 `PA0_WKUP1` 差异返回 **`Exit 3`** 并导出 `pending_review.json`（含双通道 `candidates` 白名单）；空签字/白名单外值/`allow_custom` 无备注均被拒；合法签字后改名并重跑一轮 `cross_check` 复验，返回 **`Exit 0`**；② 四审 #7 通道 B 覆盖率 `< 100%`（`CHANNEL_B_COVERAGE_MIN=1.0`）触发 **`V3_CHANNEL_B_DEGRADED` Exit `3`**，仅精确签字 **`ACK_CHANNEL_B_DEGRADED`** 可放行 Exit `0` 且永久保留 `channel_b_degraded=true` 与覆盖率标注（`vlm_coarse`/`offline_ir` 豁免并显式标明口径） | **PASS** | [cross_check.py](./src/pinseal/verifier/cross_check.py)、[verification.py](./src/pinseal/models/verification.py)、[l2_adjudications.json](./cases/case04_fault_injection/l2_adjudications.json)、[test_verifier.py](./tests/test_verifier.py)、[test_cli_pipeline.py](./tests/test_cli_pipeline.py) |
| **6** | **`lceda-pro format validate` 一次通过率（正例）** | **`100%`**（`.esch2` / `.epcb2` / `.ecfg` 均为 `ok && value.ok == true`、`0 Error`） | `python -m pytest tests/test_lceda_cli_validate.py tests/test_end_to_end_cases.py -v` | **`100.0%`**（Case 1/2/3 共 **9/9** 份容器文件全部 `ok_top=True && ok_value=True`、`0 ERROR`） | **PASS** | [lceda_cli.py](./src/pinseal/eda/lceda_cli.py)、[test_lceda_cli_validate.py](./tests/test_lceda_cli_validate.py)、[matrix_summary.md](./benchmarks/results/matrix_summary.md) |
| **7** | **规则落地诚实覆盖** | Tier 1（差分/线宽/Keepout）在真机规则面板与 DRC 实测生效；Tier 3 在 `verify` 报告明确标为扩展审计 | `python scripts/spike_eprj3_probe.py --out tmp/spike_probe --verify-cli` & `python -m pytest tests/test_lceda_cli_validate.py -v` | Tier 1（`TRACK` 1-mil 实测、`DIFFER_ENTAIL`、`REGION PROHIBIT`）经 `getCurrentRuleConfiguration()` 与 `eda.pcb_Drc.check()` 真机读回验证；Tier 2（Layer 7 钢网 `FILL` + 散热 `VIA`）直写；Tier 3 写入双端元属性并由 `pinseal verify` 坐标审计 | **PASS** | [lceda_4.1.140_spike_findings.md](./docs/lceda_4.1.140_spike_findings.md)、[rule_injector.py](./src/pinseal/eda/rule_injector.py)、[cli.py](./src/pinseal/cli.py) |
| **8** | **单芯片端到端耗时（离线 IR 模式）** | 离线 IR 模式 **`≤ 5 s`** | `python benchmarks/run_matrix.py --offline-baseline --out benchmarks/results/` | 纯离线 IR 求解与容器生成耗时 **`< 0.1 s`**（故障拦截 `0.0012–0.0013 s`）；叠加 3 次本机 `lceda-pro.exe format validate` 子进程校验后，`2026-12-30T03:07:24Z` 基线实测 Case 1 **`3.0432 s`**、Case 2 **`3.0946 s`**、Case 3 **`2.7206 s`**，全部优于 `≤ 5 s` 门槛。**真实 PDF + LLM 在线模式实测见第二节** | **PASS**（离线 `2.72–3.09 s`；在线见第二节） | [run_matrix.py](./benchmarks/run_matrix.py)、[matrix_results.json](./benchmarks/results/matrix_results.json) |
| **9** | **单芯片 PDF 输入 Token 预算（120 页合成手册基线）** | 经 `pdf_locator` 定向裁剪后 **`≤ 30,000` input tokens / 芯片** | `python -m pytest tests/test_pdf_locator.py tests/test_benchmark_matrix.py -v` | **当前 `1407 tokens` 仅为 120 页自洽合成手册基线**（复用 Case 1 真实 48 脚 `STM32G431CBT6`：目录页 + 111 页干扰页 + 跨 4 页 48 脚 `LQFP-48` 带框线引脚表 + `UFQFPN48` 异封装干扰机械页 + `LQFP-48` 目标机械页 + 规则页）：命中引脚表 `[114]~[117]` 与 `[120]`、目标机械页 `[119]`、规则页 `[117]`/`[120]`；目录页排除 `True` 且目标 `LQFP-48` 机械页（P119）排在异封装 `UFQFPN48`（P118）之前 `True`（耗时 **`548 ms`**，零 LLM 调用）。**真实 65–198 页原厂 PDF 的实测 Token 见第二节 O-3** | **PASS**（合成基线；真实 PDF 见第二节） | [pdf_locator.py](./src/pinseal/ingest/pdf_locator.py)、[test_pdf_locator.py](./tests/test_pdf_locator.py)、[matrix_summary.md](./benchmarks/results/matrix_summary.md) |

---

## 二、真实原厂 PDF + 四厂商 LLM 实测验收（4/4 厂商已全部完成同口径实测；未达标项如实分级，严禁标 PASS）

> **前置与轮次溯源（`2026-12-30` 四厂商完整归档）**：
> - 3 份真实原厂 Datasheet PDF（`STM32G431` 198 页 / `ESP32-S3` 87 页 / `BQ25895` 65 页）、Case 1–3 真值对标文件与冻结协议 [`benchmarks/results/frozen_protocol.json`](./benchmarks/results/frozen_protocol.json) 全部冻结；API 中转两家前置探针 [`probe_results.json`](./benchmarks/results/probe_results.json) 全匹配 ✅；
> - **四厂商同口径覆盖（全部每家每芯片严格 1 次，零提示词改写、零刷分）**：
>   - **中转 API 两家**：`gpt-6.3-astra`、`deepseek-v4.1-flash-1214-cheap`（第 1/2 轮原始备份留档 `attempt1_timeout120` 与 `attempt2_before_rf_fix`，第 3 轮仅修 `llm_client.py` 400 三级降级与 `security.py` 中转域名脱敏）；
>   - **账号订阅两家**：`glm-5.3-flash`、`gemini-neon`（经独立盲测题包 `D:\Projects\HardwareAgent-text` 逐字冻结提示词与 18 个输入 SHA-256 校验通过后完成 3 芯片独立会话作答，原始输出原样归档于 `benchmarks/results/subscription_raw_outputs/` 并以与 API 完全相同的 `PinTableIR`/`PackageDimsIR`/`DesignRulesIR`/`cross_check`/指标函数评分入库；**Token 如实标注“订阅端不可计量”，严禁估算**）。

| # | 验收维度 | 量化 Pass 门槛 | 复现命令 | 实测状态（四厂商完整汇总 `2026-12-30`） |
|---|---|---|---|---|
| **O-1** | **真实原厂 PDF 引脚提取准确率与零假绿**（四厂商真跑 vs 真值） | 按主方案 §6.1 对应门槛 + `false_pass_count == 0` | `python benchmarks/run_matrix.py --config benchmarks/models.yaml --out benchmarks/results/` + 订阅同口径回填 | **PARTIAL / FAIL（四厂商一次精确提取均未达 100%，但 PinSeal 零容错熔断 100% 拦截、0 假绿）**：<br>- **`gemini-neon`**（**账号订阅**，3/3 跑完）：综合引脚 **`81.49%`**（STM32 `87.5%` / ESP32-S3 `92.98%` / BQ25895 `64.0%`，差值全为同名电源/复用脚 `_1/_2` 后缀与 `EP`/`25` 差异）；封装最大误差 **`0.4 mm`**（ESP32 仅 `0.05 mm`）；**唯一实现非零规则召回 `11.11%`**（ESP32 `16.67%` + BQ25895 `16.67%`）；通道 B 最低 `0.96`；**L1 拦截率 `100.0%`、`false_pass_count = 0`**；<br>- **`deepseek-v4.1-flash-1214-cheap`**（**中转**，3/3 跑完）：综合引脚 **`81.49%`**（STM32 `87.5%` / ESP32-S3 `92.98%` / BQ25895 `64.0%`）；封装最大误差 `1.0 mm`（`0.2–1.0 mm`）；规则召回 `0.0%`；通道 B 最低 `0.96`；**L1 拦截率 `100.0%`、`false_pass_count = 0`**；<br>- **`glm-5.3-flash`**（**账号订阅**，1/3 通过 Schema、2/3 校验失败）：STM32 **`87.5%`** / 误差 `0.4 mm` / 规则 `0.0%` / 通道 B `1.0` / L1 `100.0%` / `0` 假绿；ESP32-S3 与 BQ25895 因 Stage 2 返回 `has_exposed_pad=True` 而 `epad_x/epad_y=None` 在 `PackageDimsIR.model_validate()` 被拦截记 `EXTRACTION_ERROR`（Exit `2`）；<br>- **`gpt-6.3-astra`**（**中转**，1/3 跑完、2/3 网关超时）：BQ25895 **`60.0%`** / 误差 `0.3 mm` / 规则 `0.0%` / 通道 B `0.96` / L1 `100.0%` / `0` 假绿；STM32 / ESP32-S3 触发中转站 Cloudflare `HTTP 524`（120s 上游硬断） |
| **O-2** | **在线 / 订阅端到端耗时**（真实 PDF + LLM，单芯片） | **`≤ 120 s`** | 同上 | **PARTIAL（12 组合中 2/12 达标）**：<br>- `gpt-6.3-astra`（中转）：BQ25895 **`74.13 s`** ✅，STM32/ESP32 撞 120s 网关超时（均值 `195.39 s`）；<br>- `deepseek-v4.1-flash-1214-cheap`（中转）：STM32 **`104.29 s`** ✅、ESP32 `125.07 s`、BQ25895 `151.63 s`（均值 `127.00 s`）；<br>- `gemini-neon`（账号订阅）：STM32 `387.3 s` / ESP32 `411.2 s` / BQ25895 `370.1 s`（均值 **`389.53 s`**）；<br>- `glm-5.3-flash`（账号订阅）：墙钟均值 **`1175.33 s`**（STM32 `1011.0 s` / ESP32 `1461.0 s` / BQ25895 `1054.0 s`；三阶段纯推理均值 `1009.93 s`） |
| **O-3** | **真实原厂 PDF Token 预算**（65–198 页） | **`≤ 30,000` input tokens / 芯片** | 同上 | **PARTIAL**：<br>- **Stage 1 `pdf_locator` 裁剪估算**（3 份真 PDF 均达标）：STM32 198p **`13,690`** / ESP32 87p **`13,863`** / BQ25895 65p **`13,766`** tokens；<br>- **中转 API 实计 `prompt_tokens`**（含 3 阶段拆分 + Schema + 重试）：DeepSeek BQ25895 **`26,142`** ✅、ESP32 `32,872`、STM32 `33,078`；`gpt-6.3-astra` BQ25895 `41,357`；<br>- **账号订阅两家（`glm-5.3-flash` / `gemini-neon`）**：**`订阅端不可计量`**（严禁估算或填假数） |

---

## 三、全仓自动化回归门禁实测记录

| 门禁命令 | 实测结果 | 说明 |
|---|---|---|
| `python -m ruff check src tests scripts benchmarks` | **`All checks passed!`**（`0 error`，`2026-12-30` 实测） | 覆盖全部源码、测试、探针与评测脚本 |
| `LCEDA_PRO_EXE=<不存在路径> python -m pytest -q -rs`（无客户端仿真） | **`276 passed, 9 skipped, 0 failed`**（Exit Code `0`，`2026-12-30` 实测） | 总计 **285** 项测试：**离线单测 276 项** + `@requires_lceda` 真机用例 **9 项**（含第二轮优化 1–4 新增 10 项回归） |
| `python -m pytest -q`（本机完整环境，含 `lceda-pro.exe` `4.1.148`） | **`285 passed, 0 failed, 0 skipped`**（`2026-12-30 15:02` 实测，`69.76s`） | 包含全部 9 项 `@requires_lceda` 真机 CLI/无头 DRC 用例（已兼容 `4.1.148` `SCHEMA_TYPE` 与 `--mode offline`） |
| `benchmarks/results/matrix_results.json` & `matrix_summary.md` | **离线基线 `7/7 passed` + 4/4 厂商真 PDF 全量归档**（`lceda_available=true`，`2026-12-30` 实测） | 含中转 API 两家与账号订阅两家（`subscription_raw_outputs/` 与 `raw_runs/` 完整原样留档，零泄露扫描 `0` 命中） |
| `.\cases\case04_fault_injection\run.ps1` | **`All Case 04 assertions PASSED!`**（`2026-12-30` 实测） | 完整覆盖 Fault 1~3 Exit `2`（含清历史脏文件）、L2 Exit `3`、`--resolve` Exit `0` |
| `lceda-pro session list --json` | **`non_closed=0`**（`2026-12-30` 实测，100% `closed`） | 门禁收尾终态复核，零僵尸会话 |
| GitHub Actions CI（`.github/workflows/ci.yml`） | 已配置 | Ubuntu + Python `3.12` 自动跑 `ruff` + 离线 `pytest` + `bash cases/case04_fault_injection/run.sh` |

---

## 四、安全与真实性自查清单

- **零密钥与中转域名泄露**：全仓不含任何真实 API Key；真实横测密钥与中转地址仅经进程环境变量注入、未写入任何 Git 跟踪文件；第 3 轮已在 `src/pinseal/security.py` 实现 `collect_env_relay_hosts()` 中转域名与二级根域自动脱敏（Cloudflare 524 错误体自动替换为 `[REDACTED_RELAY_DOMAIN]`），`benchmarks/results/` 全目录定向扫描 **0 命中**；
- **零数据造假**：四厂商（GPT/DeepSeek 中转 + GLM/Gemini 账号订阅）全部原始输出原样归档于 `benchmarks/results/raw_runs/` 与 `benchmarks/results/subscription_raw_outputs/`（含第 1/2 轮备份及 GLM `attempt1_failed` 失败留档），未改提示词/案例/指标刷分；未达标项（O-1/O-2/O-3）如实标 `PARTIAL`/`FAIL`，四家均 `false_pass_count = 0`（零幻觉假绿）；订阅端两家 Token 一律标 **`订阅端不可计量`**，绝不估算；
- **零僵尸会话**：所有 `lceda-pro open --headless` 调用均在 `finally` 中强制执行 `session close --destroy`（`non_closed=0`）；
- **L2 续跑完整性校验与威胁模型收敛**：`chip_spec_ir.json` 内嵌 `audit_context` 审计锚点，与 `pending_review.json` 及 `.meta.json` / `.truth.json` 共同纳入 `ir_sha256` + `context_sha256`（含 `ingest_metrics` 与 `manual_epad_fill` 摘要）三方校验，用于防范**误改、跨文件漂移与单文件篡改**（删旁车、仅改 `pending_review.json` 重算哈希、仅改 `.meta.json` 伪造模型名/签字人、篡改 IR 本体/规则/引脚）；本机制**不承诺对抗拥有本机全盘写权限的本地全套伪造**（本地 CLI 场景下不采用同机可读的本地密钥/HMAC），最终可信审计锚点为 **Git 提交历史**。

`#嘉立创EDA AI生态热身赛`
