# 弱模型执行指令书：真实原厂 PDF 在线横测与门禁复跑（Phase 6 收口）

> **交接来源**：StrongModel（2026-12-30 09:56）  
> **执行锁位置**：[`PROJECT_STATE.md`](../PROJECT_STATE.md)（已解锁为 `current_phase = Phase 6`、`status = READY_FOR_WEAK_MODEL`）  
> **唯一工作区**：`D:\Projects\HardwareAgent`（严禁在外部新建目录）

---

## 一、硬性红线（开工前逐条核对，违背任一条立即回炉）

1. **严禁篡改评测公平性（冻结协议已落盘）**：
   - 冻结文件：[`benchmarks/results/frozen_protocol.json`](../benchmarks/results/frozen_protocol.json)（`2026-12-30T01:23:42Z` 冻结）。
   - **禁止**修改任何提示词（`src/pinseal/ingest/`）、**禁止**修改 `temperature` / 指标口径 / 案例列表、**禁止**删改 `benchmarks/results/raw_runs/` 原始失败记录、**禁止**挑案例或偷偷重跑刷分。
   - 若因网络中断/额度耗尽等基础设施故障确需重跑，必须保留旧 `raw_runs/` 备份并在回报中如实写明原因。
2. **严禁密钥与中转地址泄露**：
   - API Key 与中转 Base URL **只允许经当前进程环境变量注入**，**严禁**写入任何 Git 跟踪文件（含 `models.example.yaml`、`ACCEPTANCE.md`、`README.md`、`PROJECT_STATE.md`）或写入 `benchmarks/models.yaml`；
   - **严禁**在终端打印、日志或回复正文中回显任何 API Key 或中转域名。
3. **严禁越权改状态或提交**：
   - 本轮完成后 **严禁** 将 `PROJECT_STATE.md` 改为 `ALL_DONE`（`glm-4-plus` / `gemini-2.5-pro` 订阅验证与演示视频尚未补齐前不可标 `ALL_DONE`）；
   - 本轮 **严禁执行 `git commit` 或 `git push`**，完成后将 `status` 改为 `WAITING_STRONG_REVIEW` 等待强模型五审。
4. **严禁修改业务源码**：
   - 本轮是纯评测执行 + 文档回填 + 门禁复跑；若在线实测暴露代码 Bug，**先停手并完整记录现象与 `raw_runs/` 证据汇报给用户/强模型**，不要擅自改代码重跑。

---

## 二、已就绪资产清单（直接核对，勿重复下载/覆盖）

- 3 份真实原厂 Datasheet PDF：`tmp/datasheets/stm32g431cb.pdf`（198p）、`esp32-s3_datasheet_en.pdf`（87p）、`bq25895.pdf`（65p）
- 3 份真值对标表：`cases/case01_stm32g431_lqfp48/ground_truth_pins.json`、`cases/case02_esp32s3_qfn56/ground_truth_pins.json`、`cases/case03_bq25895_wqfn24/ground_truth_pins.json`
- 本机配置（gitignored）：`benchmarks/models.yaml`（已启用 `gpt-4o` + `deepseek-chat`，均配置 `api_key_env` + `base_url_env`；`glm-4-plus` + `gemini-2.5-pro` 为 `enabled: false`）
- 冻结协议：`benchmarks/results/frozen_protocol.json`

---

## 三、严格分步执行流程（PowerShell，须在可联网且可调用本机 `lceda-pro.exe` 的环境执行）

### Step 1 · 注入环境变量（仅限当前终端进程内存，切勿回显）

按用户提供的方式二选一注入变量（若 GPT 与 DeepSeek 共用同一中转站，两组填同一地址与 Key 即可）：

- **方式 A（用户提供了 `.env.bench` 等本地 gitignored 文件）**：
  ```powershell
  Get-Content .env.bench | ForEach-Object {
      if ($_ -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+?)\s*$') {
          Set-Item -Path ("Env:" + $Matches[1]) -Value $Matches[2].Trim('"').Trim("'")
      }
  }
  ```
- **方式 B（用户在对话中直接提供）**：仅在当次 PowerShell 会话中设置 `$env:OPENAI_BASE_URL`、`$env:OPENAI_API_KEY`、`$env:DEEPSEEK_BASE_URL`、`$env:DEEPSEEK_API_KEY`，执行完立即清空，绝不落盘、绝不打印值。

> **若用户本次提供的中转模型名与 `gpt-4o` / `deepseek-chat` 不同，或用户额外要求启用 `glm-4-plus` / `gemini-2.5-pro`**：先向用户确认变更并保留旧 `frozen_protocol.json` 备份，注明原因后再开跑，切勿私自修改。

### Step 2 · 前置模型标识探针（强制门禁，失败立即停跑！）

```powershell
python benchmarks/run_matrix.py --config benchmarks/models.yaml --probe-only --out benchmarks/results/
```

- **核查产物**：`benchmarks/results/probe_results.json`
- **通过标准**：命令退出码 `0`，终端输出 `ALL PROBES MATCHED — 可开跑矩阵`，且 `probe_results.json` 中所有启用模型的 `"match": true`。
- **失败处置**：若任一模型 `"match": false` 或报错（如中转返回了 `gpt-4o-mini` 等不同模型、401/403/404、超时），**立即停止后续全部步骤**，保留 `probe_results.json`，将 `requested_model`、`response_model` 与脱敏后的 `error` 原样汇报给用户！

### Step 3 · 执行正式真实 PDF 矩阵实测（每模型每芯片严格 1 次）

仅在 Step 2 全部通过后执行：

```powershell
python benchmarks/run_matrix.py --config benchmarks/models.yaml --out benchmarks/results/
```

- **核查产物**：
  1. `benchmarks/results/matrix_results.json`（确认 `mode == "multi-model-matrix"`、`pdf_cases_manifest` 含 3 份真实 PDF 的 `sha256`/`total_pages`、`llm_matrix` 非空）
  2. `benchmarks/results/matrix_summary.md`（核对表格渲染完整、无占位乱码）
  3. `benchmarks/results/raw_runs/`（确认每模型×每芯片原始记录完整保留，**禁止删除任何失败记录**）
- **注意**：单次全量跑完 2 模型 × 3 颗真实 PDF（含每案例 3 次 LLM 调用 + 本机 `lceda-pro format validate`）预计耗时 3–10 分钟，耐心等待完成，勿中途强杀。

### Step 4 · 密钥与隐私零泄露扫描（必做）

```powershell
python -c "import pathlib, re; pats=[r'sk-[A-Za-z0-9_\-]{12,}', r'Bearer\s+[A-Za-z0-9_\-\.]{12,}', r'C:/Users/[^/\\\s]+', r'C:\\Users\\[^/\\\s]+']; hits=[]; [hits.append((str(p), pat)) for p in list(pathlib.Path('benchmarks/results').rglob('*')) + [pathlib.Path('ACCEPTANCE.md'), pathlib.Path('README.md'), pathlib.Path('PROJECT_STATE.md')] if p.is_file() for pat in pats if re.search(pat, p.read_text(encoding='utf-8', errors='ignore'))]; print('LEAK_HITS:', hits); assert not hits"
```

- 若发现任何中转域名或密钥残留，立即停手并汇报（不要删 `raw_runs/` 证据）。

### Step 5 · 复跑全仓自动化门禁（含真机 `lceda-pro.exe` 全量 273 项）

按顺序逐条实跑并记录真实输出数字（严禁沿用旧数字或推算）：

```powershell
# 1. 代码规范检查
python -m ruff check src tests scripts benchmarks

# 2. 本机完整测试（含 9 项 @requires_lceda 真机 CLI/DRC，期望 273 passed, 0 failed, 0 skipped）
python -m pytest -q

# 3. 无客户端 CI 仿真测试（期望 264 passed, 9 skipped, 0 failed）
$env:LCEDA_PRO_EXE='C:\nonexistent\lceda.exe'; python -m pytest -q -rs; Remove-Item Env:LCEDA_PRO_EXE

# 4. Case 04 故障注入回归脚本（期望 All Case 04 assertions PASSED!）
.\cases\case04_fault_injection\run.ps1

# 5. 检查本机无僵尸 EDA 会话（期望 non_closed = 0）
D:\Develop\Lceda-pro\lceda-pro.exe session list --json
```

### Step 6 · 诚实回填文档与状态机（仅写实测数字，不美化不隐瞒）

1. **[`ACCEPTANCE.md`](../ACCEPTANCE.md)**：
   - **第二节（O-1 / O-2 / O-3）**：按 `matrix_results.json` 真实数据逐项回填 `gpt-4o` 与 `deepseek-chat` 的实测引脚准确率、封装最大误差、规则召回率、通道 B 覆盖率、端到端耗时、实际输入 Token 数与 `lceda-pro validate` 通过率；
     - 达标项按实标 `PASS（已实测 2/4 厂商；GLM/Gemini 订阅待补）`，未达标项如实标 **`FAIL` / `PARTIAL`** 并附原始原因，**严禁把未达标改写为 PASS**；
     - `glm-4-plus` / `gemini-2.5-pro` 继续如实标为 `PENDING（账号订阅单独验证，待补）`。
   - **第三节（门禁表）**：用 Step 5 真实跑出的最新 `pytest`（本机完整 273 项 + 无客户端仿真 264/9）、`ruff`、`case04/run.ps1` 结果更新。
2. **[`README.md`](../README.md)**：
   - **第十一节**：将“未实跑”声明更新为“已完成 `gpt-4o` / `deepseek-chat` 两家真实原厂 PDF 实测，详见 `benchmarks/results/matrix_summary.md`；`glm-4-plus` / `gemini-2.5-pro` 订阅单独验证待补”，并附上核心实测摘要（不编造未测厂商）。
3. **[`PROJECT_STATE.md`](../PROJECT_STATE.md)**：
   - 在 Phase 6 末尾追加 **「弱模型在线真实 PDF 横测与全量门禁回报（2026-12-30）」**，贴齐：
     - Step 2 探针匹配结果（请求名 vs 返回名）；
     - Step 3 两模型 × 三颗芯片完整真实数据（含任何失败案例与根因）；
     - Step 4 泄露扫描结果（`LEAK_HITS: []`）；
     - Step 5 五条门禁命令真实输出；
   - 将顶部执行锁 `status` 改回 **`WAITING_STRONG_REVIEW`**、`last_updated_by` 改为 **`WeakModel`**、更新 `last_updated_at`；
   - **再次确认：未执行 `git commit` / `push`，未标 `ALL_DONE`**。

---

## 四、给用户的简短交接提示词（可直接连同本文档截图发给弱模型）

> 请严格阅读 `PROJECT_STATE.md` 顶部执行锁与 `docs/weak_model_benchmark_runbook.md` 全文，按 Step 1 → Step 6 顺序执行真实原厂 PDF 在线横测（先跑 `--probe-only` 探针，匹配后再跑正式矩阵）和全量门禁复跑。严禁修改提示词/源码/重跑刷分，严禁泄露或落盘密钥，严禁 `git commit` 或标 `ALL_DONE`。完成后回写 `ACCEPTANCE.md`、`README.md`、`PROJECT_STATE.md` 并将状态改回 `WAITING_STRONG_REVIEW`。
