# PinSeal（芯印）：芯片手册零容错建库与规则 Agent

> **嘉立创 EDA《AI 驱动硬件开发工具生态热身赛》· AI Agent 赛道参赛作品**  
> **必填话题**：`#嘉立创EDA AI生态热身赛`

**PinSeal（芯印）** 面向复杂芯片（如 48–144 脚 MCU `STM32G4`、0.4 mm 细间距大散热盘 `ESP32-S3` QFN-56、功率 PMIC `BQ25895`）的数据手册建库与设计约束落地环节，采用 **「LLM 非结构化提取 + 纯 Python 确定性 IPC 数学内核 + 嘉立创 EDA 4.1.140 原生 `.eprj3` 发射与 CLI 真机校验」** 架构，解决人工建库耗时易错、AI 幻觉错脚无拦截、QFN 分块钢网与盘中孔工艺踩坑以及手册约束未进入工程规则等痛点。

---

## 核心特性（开发路线与差异化壁垒）

1. **PyMuPDF 定向页定位**：零 Token 定位引脚定义表、机械尺寸图与布局约束页，严格控制单芯片 Token 预算。
2. **异构双通道交叉核验与三级分级熔断**：
   - **L1 硬熔断（Exit Code `2`，不可绕过）**：缺脚/重脚、电源/地极性或原厂真值（CubeMX XML）冲突、阻焊桥 `< 0.10 mm`、钢网面积比 `< 0.66` / 宽高比 `< 1.50` 时立即停机禁止落盘；
   - **L2 软熔断（Exit Code `3`）**：普通 IO 引脚拼写差异暂停输出待裁决清单，支持 `--resolve adjudications.json` 人工签字放行；
   - **L3 提示（Exit Code `0`）**：工艺警戒与 2/4 层板盘中孔漏锡/成本提醒，不阻断落盘。
3. **100% 确定性数学内核（零 LLM 坐标幻觉）**：严格实现 IPC-7351B RSS 公差方程、IPC-7525 散热盘分块钢网（Windowpane）与嘉立创 2/4/6 层塞孔工艺感知散热过孔阵，以及多 Unit 符号自动拆分。
4. **规则诚实三档落地（绝不虚标）**：
   - **Tier 1（原生 DRC 硬执行）**：差分对（`DIFFER_ENTAIL`）、大电流线宽（`TRACK`）、禁布区（`REGION PROHIBIT`）、孔径规则直入 `.epcb2`；
   - **Tier 2（物理几何直写）**：Layer 7 `TOP_PASTE_MASK` 分块钢网 `FILL` 与散热过孔阵；
   - **Tier 3（元属性 + `verify` 补充审计）**：原生 DRC 不支持的去耦距离与 Strapping 约束写元属性并由工具自带 `verify` 审计。
5. **嘉立创 EDA 4.1.140 真机闭环**：离线 `lceda-pro format validate`（`ok && value.ok` 0 Error）+ 无头会话 `eda.pcb_Drc.check()` 复验。

---

## 当前开发进度（持续演进中）

| 阶段 | 内容 | 状态 |
|---|---|---|
| **Phase 0** | 仓库初始化、环境自检 CLI（`pinseal doctor`）与项目骨架 | ✅ 已完成并验收 |
| **Phase 0.5** | 嘉立创 EDA 4.1.140 真机 `.eprj3` 格式与 DRC/规则/钢网探针（含 `TRuleContext` 1 mil 实测终审） | ✅ 已完成并验收 |
| **Phase 1** | 严格 Pydantic v2 数据契约（IR / 几何 / 三级熔断与人工裁决模型，49 项单测） | ✅ 已完成并验收 |
| **Phase 2** | 确定性数学内核（IPC-7351B/7525 + 多 Unit 符号拆分 + V1~V5 熔断器，107 项单测通过） | ✅ 已完成并验收 |
| **Phase 3** | 嘉立创 4.1.140 原生格式发射器、三档规则注入与真机 CLI 校验（163 项单测与真机 DRC 读回全绿） | ✅ 已完成并验收 |
| **Phase 4** | PDF 定向定位 + 异构双通道 LLM 提取 + 完整端到端 CLI（191 项单测通过） | ✅ 已完成并验收 |
| **Phase 5** | 单文件零外链交互式 SVG/HTML 审查看板 + 4 大原厂真值公开案例 + 标准 `SKILL.md`（209 项测试全绿） | ✅ 已完成并验收 |
| **Phase 6** | 多厂商大模型横向实测矩阵、`ACCEPTANCE.md` 与赛事交付 | 🚧 即将开工 |

完整技术规格与分阶段验收标准详见：[PinSeal-全流程开发与分阶段验收方案.md](./PinSeal-全流程开发与分阶段验收方案.md)；阶段实测格式沉淀详见：[docs/lceda_4.1.140_spike_findings.md](./docs/lceda_4.1.140_spike_findings.md)。

---

## 快速开始（当前可用命令）

### 环境要求
- Python `>= 3.11`（实测 `3.14.3`）
- 嘉立创 EDA 专业版 `v4.1.140+`（可选设置环境变量 `LCEDA_PRO_EXE` 指向 `lceda-pro.exe`）

### 安装与自检
```powershell
pip install -e ".[dev]"

# 环境与本机 lceda-pro.exe 探测自检
python -m pinseal doctor

# 查看完整 CLI 子命令（doctor / build / build-from-ir / verify）
python -m pinseal --help

# 运行全部单元测试与真机 CLI 门禁
python -m pytest -v

# 一键复现 4 大离线公开案例（自动产出 .eprj3 与零外链交互式 audit_report.html）
.\cases\case01_stm32g431_lqfp48\run.ps1
.\cases\case02_esp32s3_qfn56\run.ps1
.\cases\case03_bq25895_wqfn24\run.ps1
.\cases\case04_fault_injection\run.ps1

# 运行嘉立创 EDA 4.1.140 真机格式与 DRC 探针
python scripts/spike_eprj3_probe.py --out tmp/spike_probe --verify-cli
```

---

## 仓库目录结构

```text
PinSeal/
├── src/pinseal/
│   ├── cli.py              # CLI 统一入口（pinseal doctor 等）
│   ├── models/             # Phase 1：严格 Pydantic v2 IR / 几何 / 三级熔断模型
│   ├── solvers/            # Phase 2：IPC-7351B/7525 与符号多 Unit 求解器
│   ├── verifier/           # Phase 2：V1~V5 零容错交叉校验与熔断引擎
│   ├── eda/                # Phase 3：嘉立创 4.1.140 发射器与 lceda-pro CLI 桥接
│   ├── ingest/             # Phase 4：PDF 定位与异构双通道 LLM 提取
│   └── report/             # Phase 5：单文件交互式 SVG/HTML 审查看板
├── scripts/
│   └── spike_eprj3_probe.py        # Phase 0.5 真机 .eprj3 格式与 DRC 探针
├── docs/
│   ├── lceda_4.1.140_schemas/      # 从本机 4.1.140 提取的离线格式定义（66 份）
│   └── lceda_4.1.140_spike_findings.md
├── tests/                  # 单元测试与真机集成测试（209 项）
├── cases/                  # 4 大公开可复现案例（STM32G431 / ESP32-S3 / BQ25895 / L1&L2 故障注入）
├── benchmarks/             # 多模型横向测评（Phase 6 填充）
└── skill/                  # 标准 Agent Skill（SKILL.md + 3 份硬件/格式速查手册）
```

---

`#嘉立创EDA AI生态热身赛`
