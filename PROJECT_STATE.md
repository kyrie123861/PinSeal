# PinSeal（芯印）项目状态与双模型同步记忆（PROJECT_STATE.md）

> **用途**：本文件是「弱模型分阶段施工 ↔ 强模型阶段审查纠偏」的**唯一状态机与同步记忆文件**。  
> **主方案文档**：[`PinSeal-全流程开发与分阶段验收方案.md`](./PinSeal-全流程开发与分阶段验收方案.md)

---

## 一、当前执行锁（弱模型开工前必须先核对此表！）

| 字段 | 当前值 | 说明 |
|---|---|---|
| **current_phase** | `Phase 0.5` | 当前唯一允许执行的阶段（严禁跨阶段执行） |
| **status** | `READY_FOR_WEAK_MODEL` | 取值：`READY_FOR_WEAK_MODEL` / `WAITING_STRONG_REVIEW` / `FIX_REQUIRED` / `ALL_DONE` |
| **last_updated_by** | `StrongModel` | 最后更新角色（`StrongModel` / `WeakModel`） |
| **last_updated_at** | `2026-12-28 20:10` | 最后更新时间 |
| **workspace_root** | `D:\Projects\HardwareAgent` | 唯一合法工作区（严禁在外部新建项目目录） |

---

## 二、全阶段进度总览

| Phase | 阶段名称 | 状态 | 对应 Git Commit | 强模型放行时间 |
|---|---|---|---|---|
| **Phase 0** | 仓库初始化、环境验证与项目骨架搭建 | `APPROVED` | 待弱模型微调后提交 `chore: init repo structure and lceda-pro CLI detector` | 2026-12-28 20:10 |
| **Phase 0.5** | **真机 `.eprj3` 格式与 GUI 可行性探针（Spike，风险前置）** | `READY_FOR_WEAK_MODEL` | — | — |
| **Phase 1** | 数据契约（IR Schema）与核心模型层 | `LOCKED` | — | — |
| **Phase 2** | 确定性数学内核（IPC-7351B/7525 + 符号拆 Unit + 三级分级熔断） | `LOCKED` | — | — |
| **Phase 3** | 嘉立创 EDA 4.1.140 原生格式发射器、规则注入与真机 CLI 校验 | `LOCKED` | — | — |
| **Phase 4** | PDF 定向定位 + 双通道 LLM 提取引擎 + 完整端到端 CLI | `LOCKED` | — | — |
| **Phase 5** | 单文件交互式 SVG/HTML 审查看板 + 4 大公开测试案例 + `SKILL.md` | `LOCKED` | — | — |
| **Phase 6** | 多厂商大模型横向实测矩阵、文档终稿与赛事打包交付 | `LOCKED` | — | — |

---

## 三、已锁定决策与硬核踩坑记忆（强模型维护，弱模型只读遵守）

### 3.1 锁定架构与合规红线
1. **项目命名与定位**：**`PinSeal`（芯印）**（官方立项申报名称：`PinSeal 芯印：芯片手册零容错建库与规则Agent`；GitHub 查重 0 重名；包名/CLI：`pinseal`；推荐仓库名：`PinSeal` 或 `pinseal-eda`）— 对应官方灵感库 **#10：复杂芯片手册零容错建库与规则提取工厂**（AI Agent 赛道，必填话题 `#嘉立创EDA AI生态热身赛`）。
2. **禁止复用旧工程**：全部开发在 `D:\Projects\HardwareAgent` 从零新建 Git 仓库，严禁混入 `Car2.0` 或 `D:\Projects\eda-spec-agent`。
3. **风险前置原则**：必须先跑完 **Phase 0.5 真机格式探针**（实测最小 `.eprj3` + Layer 7 钢网 + `DIFFER_ENTAIL` + `REGION` 过 `format validate` 并在 GUI 打开）再进入 Phase 1/2。
4. **异构双通道 + 三级熔断**：L1 硬熔断（Exit Code 2，不可绕过）；L2 普通 IO 拼写差异软熔断（Exit Code 3，支持 `--resolve` 人工签字放行，避免 VLM 读 56 脚图误杀）；L3 警告（不阻断）。
5. **规则落地诚实三档（绝不虚标）**：Tier 1（差分/线宽/Keepout/孔径）进原生 DRC；Tier 2（钢网/热过孔）几何落盘；Tier 3（去耦距离/Strapping）写元属性并由 `verify` 补充审计。
6. **嘉立创盘中孔工艺感知**：6 层板免费树脂塞孔盘中孔；4 层收费、2 层不支持免费盘中孔且易漏锡（推荐 `0.30 mm` 孔避开小孔费，2/4 层板默认给出成本/漏锡警示并优先排布在钢网筋位）。
7. **安全红线**：严禁在代码、测试或日志中硬编码或提交任何 API Key。

### 3.2 已实测本机环境与 4.1.140 致命坑备忘（切勿重踩！）
- **本机嘉立创 EDA 专业版**：`D:\Develop\Lceda-pro\lceda-pro.exe`（`JLCEDA Pro 4.1.140.8cc86230`）；Python `3.14.3`；Git `2.53.0`。
- **CLI 调用坑**：PowerShell 直接抓 stdout 为空；Python 必须用 `subprocess.run([exe, ...], check=False, capture_output=True, text=True, encoding="utf-8")`，且传参路径统一用正斜杠 `/`。`format validate` 必须同时检查顶层 `ok` 和嵌套 `value.ok`。在受限沙箱内调用本机 `lceda-pro.exe` 会异常退出（`returncode=3`），真机探针/CLI 校验务必在正常本机环境执行。
- **工程卫生与框架踩坑备忘（Phase 0 新增）**：
  - Typer 单命令时会折叠子命令，`src/pinseal/cli.py` 必须保留 `@app.callback()` 维持多命令模式。
  - 每阶段提审前除跑本阶段 `pytest` / CLI 验收外，需额外执行 `ruff check src tests` 确保 0 lint error。
- **三套单位绝对不能混用**：
  - `FOOTPRINT / PCB` 坐标与尺寸 = **`mil`**（`1 mm = 1000 / 25.4 mil`），即使 `CANVAS.unit` 是 `"mm"`；
  - `SYMBOL / SCH_PAGE` 坐标 = **画布单位（`1 unit = 10 mil`）**，Y 轴向上；
  - `TRuleContext`（设计规则）长度 = **内部单位（`1 unit = 10 mil = 0.254 mm`）**。
- **格式细节红线**：
  - 容器文件必须纯 LF（`\n`），除最后一行外每行末尾带 `|`；`DEVICE/CONFIG/SCH` 不得写 `CANVAS`。
  - 未分组 `groupId`：原理图/符号用 `""`，PCB/封装用数字 `0`（非字符串 `"0"`）。
  - SMD 焊盘 `hole` 写 `{"holeType":"ROUND","width":0,"height":0}`，`layerId: 1`。
  - QFN 分块钢网落 `layerId: 7`（`TOP_PASTE_MASK`）的 `FILL`，`path` 必须嵌套二维数组 `[["R", x, y, w, h, 0, 0]]`，`(x, y)` 是左上角（min-x, max-y）。
  - 差分对规则官方枚举拼写为 **`DIFFER_ENTAIL`**（非 `DIFFERENTIAL`）。
  - **`TPcbRegion.width` 必须严格 `> 0`**，否则解码端静默丢弃整条 REGION 且无任何报错；`PROHIBIT` 区域判别一律看 `regionType` 而非 `name`。

---

## 四、分阶段执行回报与强模型审查记录

### Phase 0：仓库初始化、环境验证与项目骨架搭建
- **当前状态**：`APPROVED`（已放行 Phase 0.5；随 Phase 0 首次 Commit 前顺手修复 3 处小瑕疵即可，无需额外回炉）
- **弱模型执行回报**（完成后由弱模型填写）：
  - **新增/修改文件**：
    - Git：`git init -b main`（仅初始化，**未 commit**，等待强模型审查后按建议提交）
    - 根目录：`.gitignore`、`pyproject.toml`（按方案 2.3 依赖 + `[project.scripts] pinseal = "pinseal.cli:app"` + hatchling src-layout 配置）
    - 包骨架（含全部 `__init__.py`）：`src/pinseal/{__init__,__main__,cli}.py`、`src/pinseal/eda/lceda_cli.py`、`src/pinseal/{models,solvers,verifier,eda,ingest,report}/__init__.py`、`src/pinseal/report/templates/.gitkeep`
    - 空目录占位：`skill/references/.gitkeep`、`cases/.gitkeep`、`benchmarks/.gitkeep`、`benchmarks/results/.gitkeep`
    - 测试：`tests/test_doctor.py`（4 个用例：真实探测、env 覆盖优先、env 缺失抛错、doctor JSON 输出）
  - **自动化验收命令与真实输出**：
    - `python -m pytest tests/test_doctor.py -v` → **`4 passed, 1 warning in 1.05s`**（Python 3.14.3 / pytest 9.2.0 / pluggy 1.7.0）
    - `python -m pinseal doctor` → exit 0，真实 JSON 输出（关键节选）：`"python": "3.14.3"`、`"lceda": {"executable": "D:/Develop/Lceda-pro/lceda-pro.EXE", "version": "4.1.140.8cc86230", "returncode": 0}`、依赖版本 pydantic 2.12.5 / pymupdf 1.28.0 / jinja2 3.1.6 / openai 2.30.0 / httpx 0.28.1 / jsonschema 4.26.0 / typer 0.30.1
    - `pip install -e ".[dev]"` 一次成功，全部依赖在 Python 3.14 下有现成 wheel，无源码编译
  - **遇到的问题/备注**：
    1. **typer 单命令折叠坑（已修复）**：app 只注册 1 个命令且无 callback 时，typer 会把 `doctor` 折叠为主命令，导致 `pinseal doctor` 报 `Got unexpected extra argument(s) (doctor)`。修复：给 app 显式加 `@app.callback()` 强制多命令模式。**后续新增子命令时保留该 callback**。
    2. lceda_cli 探测顺序 `LCEDA_PRO_EXE` → `shutil.which` → 常见路径（含本机 `D:/Develop/Lceda-pro/lceda-pro.exe`），环境变量指向不存在文件时抛 `FileNotFoundError` 不静默回退；`--help` 调用遵守方案 2.2：`subprocess.run([exe, "--help"], capture_output=True, text=True, encoding="utf-8", errors="replace")` + 30s 超时保护 + 路径统一正斜杠。
    3. pytest 输出 1 条 `PytestRemovedIn10Warning`（来自 anyio 插件，非本项目代码），不影响验收；后续可评估固定 pytest 版本或忽略。
    4. 遵守协议：**未执行 git commit、未跨阶段编写任何 PDF/LLM/.eprj3 业务代码**。
- **强模型审查结论与纠偏记录**（2026-12-28 20:10 实测复核）：
  - **审查结果**：**`APPROVED`（通过，放行进入 Phase 0.5）**。
    - 独立复核项全部通过：工作区干净无 `Car2.0`/旧工程混入；`.gitignore` 已屏蔽 `.env`/`.env.*`/`*.key`/`models.yaml`/`*.pdf`/`tmp/`/`out/`；目录骨架与 `pyproject.toml` 完全对齐方案 2.3 & 3.2；未跨阶段写业务代码；未擅自 commit；真实本机实测 `python -m pinseal doctor` 稳定捕获 `4.1.140.8cc86230`（`returncode: 0`）。
  - **随 Phase 0 首次 Commit 前顺手修复的 3 处小瑕疵（预计 2 分钟，无需额外回炉）**：
    1. **Ruff Lint (`PLW1510`)**：`src/pinseal/eda/lceda_cli.py:60` 的 `subprocess.run(...)` 补充显式 `check=False`，确保 `ruff check src tests` 0 error。
    2. **测试断言盲区**：`tests/test_doctor.py` 中 `test_doctor_outputs_valid_json` 未断言 `report["lceda"]["returncode"] == 0` 和 `report["lceda"]["version"]`（导致受限环境下 `returncode=3, version=null` 仍会假绿）；请补上这两个断言，并改用 `pytest.raises(FileNotFoundError)`，同时增加 1 个 mock `get_version_info()` 异常/超时单测。
    3. **诊断与注释细节**：`lceda_cli.py` 中 `_COMMON_INSTALL_PATHS` 注释写“末位为本机实测路径”，请将 `D:/Develop/Lceda-pro/lceda-pro.exe` 移至元组末位与注释一致；且当 `completed.returncode != 0` 时保留截断后的 `stderr` 字段便于后续排查。
  - **Phase 0 提交指引**：完成上述 3 处微调并通过 `python -m pytest tests/test_doctor.py -v` 与 `ruff check src tests` 后，执行首个 Git Commit：
    `git add .gitignore pyproject.toml PROJECT_STATE.md PinSeal-全流程开发与分阶段验收方案.md benchmarks cases skill src tests`（按需决定是否一并纳入 `赛前调研与立项构想-20261228.md`）→ `git commit -m "chore: init repo structure and lceda-pro CLI detector"`，随后把 Commit SHA 回填至上方进度表，并直接开始 **Phase 0.5**。

---

### Phase 0.5：真机 `.eprj3` 格式与 GUI 可行性探针（Spike，风险前置）
- **当前状态**：`READY_FOR_WEAK_MODEL`
- **强模型开工提醒（务必遵守）**：
  1. **严格边界**：本阶段只做 `docs/lceda_4.1.140_schemas/`、`scripts/spike_eprj3_probe.py`、`tmp/spike_probe/` 验证与 `docs/lceda_4.1.140_spike_findings.md`；**严禁**提前写通用 Pydantic 模型、IPC 求解器或 LLM 代码。
  2. **真机双校验必查项**：
     - `lceda-pro format validate` 必须同时检查顶层 `ok == true` 和嵌套 `value.ok == true`（`P1.esch2` 与 `PCB1.epcb2` 均须 0 ERROR）；
     - `TPcbRegion` 的 `width` 必须严格 `> 0`，差分规则枚举用 `DIFFER_ENTAIL`，Layer 7 分块钢网 `FILL.path` 必须嵌套二维数组 `[["R", x, y, w, h, 0, 0]]`，单位严格区分（PCB=`mil`、规则=`10 mil`、符号=`10 mil`）；
     - 跑完 `lceda-pro open` + `eda.pcb_Drc.check` / `getCurrentRuleConfiguration` 后**必须执行 `session close --destroy`**，避免残留无头进程。
  3. **GUI 肉眼核对**：探针跑通后，在回报中附上命令行真实输出，并提示用户用嘉立创 EDA GUI 打开 `tmp/spike_probe/spike_probe.eprj3` 共同核对钢网、过孔、REGION 与规则面板。
  4. **提审前必跑**：`python scripts/spike_eprj3_probe.py --out tmp/spike_probe --verify-cli` + `ruff check src tests scripts`，然后回写本区块并将 `status` 改为 `WAITING_STRONG_REVIEW`（暂不 commit Phase 0.5）。
- **弱模型执行回报**（完成后由弱模型填写）：
  - **Phase 0 首次 Commit SHA**：_（待填写）_
  - **新增/修改文件**：_（待填写）_
  - **自动化验收命令与真实输出**：_（待填写）_
  - **遇到的格式差异与坑**：_（待填写）_
- **强模型审查结论与纠偏记录**（审查后由强模型填写）：
  - 审查结果：_（待审查）_
  - 纠偏清单 / 新增记忆：_（待审查）_

---

*(后续 Phase 1 ~ Phase 6 区块将在上一阶段放行时由强模型自动追加，避免弱模型提前误读)*
