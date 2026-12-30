# PinSeal（芯印）量化目标验收表（ACCEPTANCE.md）

> **对应方案**：[`PinSeal-全流程开发与分阶段验收方案.md`](./PinSeal-全流程开发与分阶段验收方案.md) §6.1 硬性量化验收门槛表  
> **官方立项名称**：`PinSeal 芯印：芯片手册零容错建库与规则Agent`  
> **验证环境**：Windows 11 · Python `3.14.3` · 嘉立创 EDA 专业版 `JLCEDA Pro 4.1.140.8cc86230`（`D:/Develop/Lceda-pro/lceda-pro.exe`）  
> **实测时间**：`2026-12-30`（第一节全部数值均为本机真实命令跑出，绝无编造或估算充数）  
> **诚实口径（四审 #4）**：本表拆分为「一、确定性离线内核与真机容器验收（已实测 PASS）」与「二、真实原厂 PDF + 四厂商 LLM 在线验收（未实跑项一律标 `PENDING`，严禁标 `PASS`）」。

---

## 一、确定性离线内核与真机容器验收（已实测 PASS）

| # | 验收维度 | 量化 Pass 门槛 | 一键复现命令 | 本机实测结果 | 状态 | 仓库证据路径 |
|---|---|---|---|---|---|---|
| **1** | **离线 IR 对账引脚准确率**（Case 1 `STM32G431CBT6` 机读真值对账；**非真实 PDF LLM 提取准确率**） | **`100%`**（48/48 编号与主名零差错） | `python benchmarks/run_matrix.py --offline-baseline --out benchmarks/results/` | **`100.0%`**（48/48 全匹配，Exit Code `0`）。**口径说明**：该指标为离线 `spec_ir.json` 与机读真值表（ST CubeMX 导出）的确定性对账，全程不涉及 LLM；**Case 2 / Case 3 离线基线仍不自对标**（`matrix_results.json` 中二者 `pin_accuracy_pct` 如实为 `null`，避免拿同一份人工核准表给离线 IR 自评满分），其逐脚核准的 `ground_truth_pins.json` 已备妥用于第二节**真实原厂 PDF 在线 LLM 提取**自动对标（`PENDING`） | **PASS**（离线 IR 对账） | [spec_ir.json](./cases/case01_stm32g431_lqfp48/spec_ir.json)、[ground_truth_pins.json](./cases/case01_stm32g431_lqfp48/ground_truth_pins.json)、[matrix_summary.md](./benchmarks/results/matrix_summary.md) |
| **2** | **IPC-7351B 焊盘尺寸与中心距误差** | **`≤ 0.02 mm`**（对比手工标准计算值） | `python -m pytest tests/test_ipc7351.py -v` | 独立手算回归用例已全量覆盖 **`LQFP-48` / `QFN-56(WQFN)` / `SOIC-16` / `HTSSOP-16` / `DFN-10`** 五大封装族；未圆整 RSS 公式手算断言收紧至 **`≤ 0.0001 mm`**（abs=1e-4），0.01 mm 网格圆整后焊盘偏差 **`≤ 0.005 mm`**（网格理论最大值），远优于 `≤ 0.02 mm` 门槛（另在 `test_symbol_partition.py` 补齐 100/144 脚符号多 Unit 拆分回归） | **PASS** | [ipc7351.py](./src/pinseal/solvers/ipc7351.py)、[test_ipc7351.py](./tests/test_ipc7351.py)、[test_symbol_partition.py](./tests/test_symbol_partition.py) |
| **3** | **IPC-7525 分块钢网工艺达标** | 覆盖率 **`50%–75%`**，面积比 **`≥ 0.66`**，宽高比 **`≥ 1.50`**，筋宽 **`≥ 0.25 mm`** | `python -m pytest tests/test_stencil_thermal.py -v` | 覆盖率验收窗口 `[0.50, 0.75]` 与本门槛逐字一致（`COVERAGE_MAX=0.75`）。Case 2 (`ESP32-S3` 4×4 mm EPAD, 3×3)：覆盖率 **`60.0%`**、面积比 **`2.152`**、宽高比 **`8.607`**；Case 3 (`BQ25895` 2.4×2.4 mm EPAD, 2×2)：覆盖率 **`59.42%`**、面积比 **`1.927`**、宽高比 **`7.708`** | **PASS** | [stencil_thermal.py](./src/pinseal/solvers/stencil_thermal.py)、[test_stencil_thermal.py](./tests/test_stencil_thermal.py)、[matrix_summary.md](./benchmarks/results/matrix_summary.md) |
| **4** | **反例套件（Case 4）L1 硬熔断拦截率** | **`100%`**（3/3 返回 Exit Code `2` 且不生成 `.eprj3`） | `.\cases\case04_fault_injection\run.ps1`（或 `bash cases/case04_fault_injection/run.sh`） | **`100.0%`**（Fault 1/2/3 均返回 Exit `2`，目标目录 `0` 个 `.eprj3`/`.esch2`/`.epcb2`/`.ecfg` 脏文件，同时产出红牌 `audit_report.html`） | **PASS** | [case04_fault_injection](./cases/case04_fault_injection/README.md)、[test_end_to_end_cases.py](./tests/test_end_to_end_cases.py) |
| **5** | **L2 软熔断与人工裁决闭环（含通道 B 覆盖率门禁）** | 注入单脚 IO 拼写差异或通道 B 覆盖率 `< 100%` 返回 Exit Code `3`；合法 `--resolve` 后返回 `0` 并落盘 | `python -m pytest tests/test_verifier.py tests/test_cli_pipeline.py tests/test_end_to_end_cases.py -v` | ① 注入 `PA0_WKUP1` 差异返回 **`Exit 3`** 并导出 `pending_review.json`（含双通道 `candidates` 白名单）；空签字/白名单外值/`allow_custom` 无备注均被拒；合法签字后改名并重跑一轮 `cross_check` 复验，返回 **`Exit 0`**；② 四审 #7 通道 B 覆盖率 `< 100%`（`CHANNEL_B_COVERAGE_MIN=1.0`）触发 **`V3_CHANNEL_B_DEGRADED` Exit `3`**，仅精确签字 **`ACK_CHANNEL_B_DEGRADED`** 可放行 Exit `0` 且永久保留 `channel_b_degraded=true` 与覆盖率标注（`vlm_coarse`/`offline_ir` 豁免并显式标明口径） | **PASS** | [cross_check.py](./src/pinseal/verifier/cross_check.py)、[verification.py](./src/pinseal/models/verification.py)、[l2_adjudications.json](./cases/case04_fault_injection/l2_adjudications.json)、[test_verifier.py](./tests/test_verifier.py)、[test_cli_pipeline.py](./tests/test_cli_pipeline.py) |
| **6** | **`lceda-pro format validate` 一次通过率（正例）** | **`100%`**（`.esch2` / `.epcb2` / `.ecfg` 均为 `ok && value.ok == true`、`0 Error`） | `python -m pytest tests/test_lceda_cli_validate.py tests/test_end_to_end_cases.py -v` | **`100.0%`**（Case 1/2/3 共 **9/9** 份容器文件全部 `ok_top=True && ok_value=True`、`0 ERROR`） | **PASS** | [lceda_cli.py](./src/pinseal/eda/lceda_cli.py)、[test_lceda_cli_validate.py](./tests/test_lceda_cli_validate.py)、[matrix_summary.md](./benchmarks/results/matrix_summary.md) |
| **7** | **规则落地诚实覆盖** | Tier 1（差分/线宽/Keepout）在真机规则面板与 DRC 实测生效；Tier 3 在 `verify` 报告明确标为扩展审计 | `python scripts/spike_eprj3_probe.py --out tmp/spike_probe --verify-cli` & `python -m pytest tests/test_lceda_cli_validate.py -v` | Tier 1（`TRACK` 1-mil 实测、`DIFFER_ENTAIL`、`REGION PROHIBIT`）经 `getCurrentRuleConfiguration()` 与 `eda.pcb_Drc.check()` 真机读回验证；Tier 2（Layer 7 钢网 `FILL` + 散热 `VIA`）直写；Tier 3 写入双端元属性并由 `pinseal verify` 坐标审计 | **PASS** | [lceda_4.1.140_spike_findings.md](./docs/lceda_4.1.140_spike_findings.md)、[rule_injector.py](./src/pinseal/eda/rule_injector.py)、[cli.py](./src/pinseal/cli.py) |
| **8** | **单芯片端到端耗时（离线 IR 模式）** | 离线 IR 模式 **`≤ 5 s`** | `python benchmarks/run_matrix.py --offline-baseline --out benchmarks/results/` | 纯离线 IR 求解与容器生成耗时 **`< 0.1 s`**（故障拦截 `0.0012–0.0013 s`）；叠加 3 次本机 `lceda-pro.exe format validate` 子进程校验后，`2026-12-30T03:07:24Z` 基线实测 Case 1 **`3.0432 s`**、Case 2 **`3.0946 s`**、Case 3 **`2.7206 s`**，全部优于 `≤ 5 s` 门槛。**真实 PDF + LLM 在线模式实测见第二节** | **PASS**（离线 `2.72–3.09 s`；在线见第二节） | [run_matrix.py](./benchmarks/run_matrix.py)、[matrix_results.json](./benchmarks/results/matrix_results.json) |
| **9** | **单芯片 PDF 输入 Token 预算（120 页合成手册基线）** | 经 `pdf_locator` 定向裁剪后 **`≤ 30,000` input tokens / 芯片** | `python -m pytest tests/test_pdf_locator.py tests/test_benchmark_matrix.py -v` | **当前 `1407 tokens` 仅为 120 页自洽合成手册基线**（复用 Case 1 真实 48 脚 `STM32G431CBT6`：目录页 + 111 页干扰页 + 跨 4 页 48 脚 `LQFP-48` 带框线引脚表 + `UFQFPN48` 异封装干扰机械页 + `LQFP-48` 目标机械页 + 规则页）：命中引脚表 `[114]~[117]` 与 `[120]`、目标机械页 `[119]`、规则页 `[117]`/`[120]`；目录页排除 `True` 且目标 `LQFP-48` 机械页（P119）排在异封装 `UFQFPN48`（P118）之前 `True`（耗时 **`548 ms`**，零 LLM 调用）。**真实 65–198 页原厂 PDF 的实测 Token 见第二节 O-3** | **PASS**（合成基线；真实 PDF 见第二节） | [pdf_locator.py](./src/pinseal/ingest/pdf_locator.py)、[test_pdf_locator.py](./tests/test_pdf_locator.py)、[matrix_summary.md](./benchmarks/results/matrix_summary.md) |

---

## 二、真实原厂 PDF + 厂商 LLM 在线验收（2026-12-30 已完成第 3 轮实跑 GPT/DeepSeek 中转两家；未达标项如实分级，严禁标 PASS）

> **前置与轮次溯源（`2026-12-30T03:07:24Z` 更新）**：
> - 3 份真实原厂 Datasheet PDF（`STM32G431` 198 页 / `ESP32-S3` 87 页 / `BQ25895` 65 页）、Case 1–3 真值对标文件与冻结协议 [`benchmarks/results/frozen_protocol.json`](./benchmarks/results/frozen_protocol.json)（`2026-12-30T02:00:42Z`；旧规划备份 `frozen_protocol.backup.gpt4o_deepseekchat_20261230T012342Z.json`）已就绪；前置探针 [`probe_results.json`](./benchmarks/results/probe_results.json) 两模型均 `requested == returned` 匹配 ✅。
> - **完整轮次留档（零刷分）**：第 1 轮（`attempt1_timeout120`，`timeout=120s`）与第 2 轮（`attempt2_before_rf_fix`，`timeout=300s`，暴露 `llm_client.py` HTTP 400 `response_format` 降级死代码与 524 中转域名回显）全部原始产物均完整备份于 `benchmarks/results/*.attempt*` 及 `raw_runs_backup_*`；第 3 轮（当前最终版）仅经用户批准修复 `llm_client.py` 400 三级降级与 `security.py` 中转域名自动脱敏，**未改任何提示词/案例/指标/每家 1 次规则**。`glm-5.3-flash` + `gemini-neon` 仍标 `PENDING（账号订阅单独验证，待补）`。

| # | 验收维度 | 量化 Pass 门槛 | 复现命令 | 实测状态（第 3 轮 `2026-12-30T03:07:24Z`） |
|---|---|---|---|---|
| **O-1** | **真实原厂 PDF 引脚提取准确率与零假绿**（在线 LLM 真跑 vs 真值） | 按主方案 §6.1 对应门槛 + `false_pass_count == 0` | `python benchmarks/run_matrix.py --config benchmarks/models.yaml --out benchmarks/results/` | **PARTIAL / FAIL（精确提取未达 100%，但零容错熔断 100% 拦截、0 假绿）**：<br>- **`deepseek-v4.1-flash-1214-cheap`**（修复 400 降级后 **3/3 完整跑完**）：综合引脚精确匹配 **`81.49%`**——STM32 **`87.5%`**（42/48 精确，余 6 脚为 `VSS/VDD` vs `VSS_1~3/VDD_1~3` 后缀差异，通道 B 覆盖 `100%`）、ESP32-S3 **`92.98%`**（53/57 精确，余 4 脚为 `VDD3P3/VDDA` vs `_1/_2`，通道 B 覆盖 `100%`）、BQ25895 **`64.0%`**（余脚为 `BAT/SYS/PGND/SW` 无 `_1/_2` 后缀及 `EP` vs `25`，通道 B 覆盖 `96%`）；封装最大误差 **`0.2–1.0 mm`**；规则召回 `0.0%`；**L1 硬熔断拦截率 `100.0%`、`false_pass_count = 0`**；<br>- **`gpt-6.3-astra`**：BQ25895（65 页）完整返回——引脚 **`60.0%`**（误差 `0.3 mm`、规则 `0.0%`、通道 B `96%`、L1 拦截率 **`100.0%`**、`false_pass_count = 0`）；STM32（198 页）/ ESP32-S3（87 页）持续触发中转站 Cloudflare `HTTP 524`（120s 上游网关硬超时，已自动脱敏为 `[REDACTED_RELAY_DOMAIN]`）；<br>- **`glm-5.3-flash` / `gemini-neon`**：**PENDING（账号订阅单独验证，待补）** |
| **O-2** | **在线端到端耗时**（真实 PDF + LLM，单芯片） | **`≤ 120 s`** | 同上 | **PARTIAL**：6 个组合中 **2/6 达标**——`gpt-6.3-astra` × BQ25895 **`74.13 s`** ✅、`deepseek-v4.1-flash-1214-cheap` × STM32 **`104.29 s`** ✅；其余 DeepSeek ESP32 **`125.07 s`**（超 5.1s）、DeepSeek BQ25895 **`151.63 s`**（超 31.6s，3 芯片均值 **`127.00 s`**），`gpt-6.3-astra` STM32/ESP32 撞 Cloudflare 120s 网关限制（2 次尝试累计 `255.8–256.2 s`） |
| **O-3** | **真实原厂 PDF Token 预算**（65–198 页） | **`≤ 30,000` input tokens / 芯片** | 同上 | **PARTIAL**：Stage 1 `pdf_locator` 裁剪估算在 3 份真 PDF 上均达标（STM32 198p **`13,690`** / ESP32 87p **`13,863`** / BQ25895 65p **`13,766`** tokens）；但按 3 阶段 API 累计实计 `prompt_tokens`（含 Schema 与校验重试），4 个跑出结果的组合中 **1/4 达标**——DeepSeek BQ25895 **`26,142`** ✅，DeepSeek ESP32 **`32,872`**（超 9.6%）、DeepSeek STM32 **`33,078`**（超 10.3%）、`gpt-6.3-astra` BQ25895 **`41,357`**（超 37.9%） |

---

## 三、全仓自动化回归门禁实测记录

| 门禁命令 | 实测结果 | 说明 |
|---|---|---|
| `python -m ruff check src tests scripts benchmarks` | **`All checks passed!`**（`0 error`，`2026-12-30` 实测） | 覆盖全部源码、测试、探针与评测脚本 |
| `LCEDA_PRO_EXE=<不存在路径> python -m pytest -q -rs`（无客户端仿真） | **`266 passed, 9 skipped, 0 failed`**（Exit Code `0`，`2026-12-30` 实测） | 总计 **275** 项测试：**离线单测 266 项** + `@requires_lceda` 真机用例 **9 项**（含 `llm_client` 400 三级降级与 `security` 中转域名脱敏新增 2 项回归） |
| `python -m pytest -q`（本机完整环境，含 `lceda-pro.exe`） | **`275 passed, 0 failed, 0 skipped`**（`2026-12-30` 实测，`76.10s`；弱模型侧亦连续两次通过 `179.31s`/`190.07s`） | 包含全部 9 项 `@requires_lceda` 真机 CLI/无头 DRC 用例（当日早前出现 2 次 `test_headless_drc_case2_rules_readback` 启动时序抖动，后续隔离与连续三次全量均 100% 通过） |
| `python benchmarks/run_matrix.py --config benchmarks/models.yaml --out benchmarks/results/` | **离线基线 `7/7 passed` + 2/4 厂商真 PDF 实测落盘**（`lceda_available=true`，第 3 轮 `2026-12-30T03:07:24Z` 实测） | 产出零泄露脱敏的 `matrix_results.json`、`matrix_summary.md`、`probe_results.json` 与 `raw_runs/`（扫描 `RESULTS_LEAK_HITS: []`） |
| `.\cases\case04_fault_injection\run.ps1` | **`All Case 04 assertions PASSED!`**（`2026-12-30` 实测） | 完整覆盖 Fault 1~3 Exit `2`（含清历史脏文件）、L2 Exit `3`、`--resolve` Exit `0` |
| `lceda-pro session list --json` | **`non_closed=0`**（`2026-12-30` 实测，100% `closed`） | 门禁收尾终态复核，零僵尸会话 |
| GitHub Actions CI（`.github/workflows/ci.yml`） | 已配置 | Ubuntu + Python `3.12` 自动跑 `ruff` + 离线 `pytest` + `bash cases/case04_fault_injection/run.sh` |

---

## 四、安全与真实性自查清单

- **零密钥与中转域名泄露**：全仓不含任何真实 API Key；真实横测密钥与中转地址仅经进程环境变量注入、未写入任何 Git 跟踪文件；第 3 轮已在 `src/pinseal/security.py` 实现 `collect_env_relay_hosts()` 中转域名与二级根域自动脱敏（Cloudflare 524 错误体自动替换为 `[REDACTED_RELAY_DOMAIN]`），`benchmarks/results/` 全目录定向扫描 **0 命中**（`RESULTS_LEAK_HITS: []`）；
- **零数据造假**：第 1/2/3 轮全部原始记录完整留档（`attempt1_timeout120`、`attempt2_before_rf_fix`、`raw_runs/`），未改提示词/案例/指标刷分；未达标项（O-1/O-2/O-3）如实标 `PARTIAL`/`FAIL`，`false_pass_count = 0`（零幻觉假绿）；`glm-5.3-flash` / `gemini-neon` 如实标注 `PENDING（账号订阅单独验证，待补）`；
- **零僵尸会话**：所有 `lceda-pro open --headless` 调用均在 `finally` 中强制执行 `session close --destroy`（`non_closed=0`）。

`#嘉立创EDA AI生态热身赛`
