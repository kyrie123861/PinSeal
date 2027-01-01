# PinSeal（芯印）全流程产品设计、技术规格与分阶段开发验收方案

> **赛事归属**：嘉立创 EDA《AI 驱动硬件开发工具生态热身赛》· **AI Agent 赛道**（对应官方灵感库 **#10：复杂芯片手册零容错建库与规则提取工厂**）  
> **赛事必填话题**：`#嘉立创EDA AI生态热身赛`  
> **项目名称**：**`PinSeal`（芯印）**（GitHub 全网查重 0 重名；推荐仓库名 `PinSeal` 或 `pinseal-eda`；Python 包名与 CLI 入口均为 `pinseal`）  
> **目标工作区**：`D:\Projects\HardwareAgent`（全新立项，严禁混入旧工程代码）  
> **文档定位**：本方案同时作为**产品需求说明书（PRD）**、**零歧义技术规格书（Spec）**与**弱模型分阶段施工手册 + 强模型阶段审查门禁（Playbook）**。  
> **本机已验证基线环境（2026-12-28 实测）**：
> - 嘉立创 EDA 专业版：`D:\Develop\Lceda-pro\lceda-pro.exe`（实测版本 `JLCEDA Pro 4.1.140.8cc86230`，CLI `--help` + `doc api/format` 已验证可用；**实际 `.eprj3`/规则/REGION 落盘与 GUI 识别将在 Phase 0.5 探针实测验证**）
> - Python：`3.14.3`（已预装 `pymupdf 1.28.0`、`pypdf 6.16.2`、`pydantic 2.12.5`、`Jinja2 3.1.6`、`lxml 6.1.0`、`numpy 2.4.6`、`openai 2.30.0`、`httpx 0.28.1`）
> - Git：`2.53.0.windows.2`

---

## 一、产品定位、真实作用与赛场差异化壁垒

### 1.1 这个产品到底解决什么痛点？（产品作用）

嵌入式与硬件工程师在画新板子时，遇到**新上市或高引脚数的复杂芯片**（如 48–144 脚 MCU `STM32G4/F4`、带大面积异形散热焊盘的 `ESP32-S3` QFN-56、电源管理 PMIC / 电机驱动芯片 `BQ25895 / DRV8301`）时，面临三大高危痛点：

1. **建库耗时且零容错**：人工翻阅 80–200 页英文 PDF 手册，逐个抄录 50–144 个引脚编号、引脚名、复用功能、电源域与封装机械公差；**只要抄错 1 个引脚号或算错 0.1 mm 焊盘间距，整版打样直接报废**。
2. **异形封装与钢网工艺极易踩坑**：QFN / HTSSOP-EP 底部散热焊盘（Exposed Pad）如果直接 1:1 开锡膏窗，回流焊必出现气泡空洞、芯片浮起、周边细间距脚连锡；必须按 **IPC-7351B + IPC-7525** 计算焊盘公差、分块钢网（Windowpane，50%–70% 覆盖率、面积比 ≥ 0.66、宽高比 ≥ 1.5）与散热过孔阵。
3. **“建了库却丢了规则”**：Datasheet 里最值钱的工程硬约束（去耦电容距 VDD 必须 ≤ 3 mm、USB 90Ω 差分对线宽/间距与等长公差、晶振/RF 天线禁布区 Keepout、BOOT/Strapping 脚上下拉、大电流电源线宽）往往只停留在 PDF 里，从未自动进入 `.eprj3` 工程规则，导致后续布板违规。

**PinSeal（芯印）的完整闭环作用**：
> 输入**一份原厂芯片 Datasheet PDF（+ 可选芯片型号/封装代号/原厂 XML 真值）** → 自动完成 **PDF 定向检索与双通道零容错提取（文本表 + 视觉/真值交叉校验，不一致即硬熔断）** → **IPC-7351B / IPC-7525 确定性几何与钢网求解** → **多 Unit 智能拆分符号 + 精确封装 + 原厂硬约束规则直接写入嘉立创 `.eprj3` 工程** → 调用本机 **`lceda-pro` CLI 执行 `format validate` + 真机 DRC/ERC 复验** → 输出**单文件交互式 HTML 可视化审查报告（带 SVG 分层检视、公式明细与 PDF 页码溯源）**。

### 1.2 为什么绝不撞官方红线 #3（与官方 `eext-ai-library-builder` 及现有竞品的本质区别）

嘉立创官方自己开源了一个编辑器扩展 `easyeda/eext-ai-library-builder`（AI 智能建库助手）。为彻底满足红线 #3（不能简单复刻，功能/效率/准确性须有代差提升）和红线 #6（不与已有参赛项目雷同），PinSeal 明确建立 **5 项不可替代的工程壁垒**：

| 维度 | 官方 `eext-ai-library-builder` 插件 | **PinSeal（芯印）Agent 工厂** |
|---|---|---|
| **防幻觉与零容错机制** | 单次 LLM 识别后直接画图，幻觉错脚无硬拦截 | **异构双通道交叉自检 + 三级分级熔断闸门**：LLM 抽取 vs 确定性表格解析 / 原厂真值（CubeMX XML）比对；L1 致命错直接停机禁落盘，L2 疑似拼写差异支持 `--resolve` 人工签字裁决，杜绝盲目放行与正例误杀 |
| **焊盘与钢网计算** | 依赖 LLM 直接估参数，无公差与钢网分块求解 | **100% 确定性 Python 数学内核**：严格实现 IPC-7351B RSS 公差方程（$Z_{\max}/G_{\min}/X_{\max}$）+ IPC-7525 散热盘分块钢网（覆盖率/面积比/宽高比）+ 嘉立创 2/4/6 层塞孔工艺感知散热过孔阵 |
| **百脚级复杂芯片符号** | 简单左右排布，100 脚直接炸图 | **语义自动分 Unit 拆分引擎**：按 Power/System、GPIO Bank、Analog/High-Speed 自动拆分为多子部件并对齐 10-mil 网格 |
| **规则提取与 `.eprj3` 分档落地** | 不支持提取 Datasheet 规则，也不写 `.eprj3` 规则 | **独有核心闭环（诚实三档分明，绝不虚标）**：Tier 1 差分对（`DIFFER_ENTAIL`）/大电流线宽（`TRACK`）/禁布区（`REGION PROHIBIT`）/孔径（`RADIUS`）直入原生 DRC；Tier 2 钢网与热过孔实体直写；Tier 3 去耦距离与 Strapping 写元属性并由自带 `verify` 审计 |
| **自动化验证与评测** | 需人工在 GUI 点选框选，无 CI 与多模型基准 | **全离线可复现 CLI + `SKILL.md` + 真机 `lceda-pro` 校验 + 交互式 SVG/HTML 审板报告 + 多厂商大模型横向测评矩阵** |

---

## 二、开工前必须准备的全部外部资料与本地依赖清单

为了让弱模型执行时不出现“找不到测试文件、不知道数据格式、缺包报错”的问题，开工前需明确以下 4 类资料：

### 2.1 测试芯片原厂 Datasheet PDF（免费公开，放入 `cases/datasheets/`）

只需准备 **3 份极具代表性的原厂 PDF**（对应 3 个正例 + 1 组埋雷反例，全部为公开免费原厂文档）：

| 编号 | 芯片型号 | 封装类型 | 考察硬核维度 | 获取方式（原厂公开直链/官网） |
|---|---|---|---|---|
| **Case 1（主控 MCU + 原厂 XML 真值）** | **`STM32G431CBT6`**（或 `STM32F103C8T6`） | **LQFP-48**（7×7 mm, 0.5 mm pitch） | 48 脚多复用表、多电源域（VDD/VDDA/VBAT）、BOOT0/NRST/SWD 约束、**可用 ST 官方 CubeMX Pinout XML 做 100% 机器真值验收** | ST 官网搜索 `DS12589`（STM32G431x6/x8/xB Datasheet PDF） |
| **Case 2（异形散热盘细间距 QFN + RF 规则）** | **`ESP32-S3`（芯片本体 QFN-56）** | **QFN-56**（7×7 mm, 0.4 mm pitch, 带 **4.0×4.0 mm Exposed Pad**） | 极细 0.4 mm 间距（检验阻焊桥与焊盘宽度防连锡）、**大面积底部散热焊盘 3×3 分块钢网 + 散热过孔阵**、Strapping 引脚约束、USB D+/D- 90Ω 差分规则、2.4GHz RF Keepout 规则 | Espressif 官网搜索 `esp32-s3_datasheet_en.pdf` |
| **Case 3（功率/电源芯片 · 热焊盘与大电流规则）** | **`BQ25895`**（或 `TPS54302` / `DRV8301`） | **WQFN-24**（4×4 mm, 0.5 mm pitch, 带 EPAD）或 **HTSSOP-56** | 电源/开关节点（SW/PMID/SYS/BAT）高电流走线宽度规则（`TRACK`）、输入/自举去耦电容紧贴约束、散热焊盘过孔与敷铜规则 | TI 官网搜索 `SLUSC88`（BQ25895 Datasheet PDF） |
| **Case 4（埋雷反例套件 · 自动生成无需新 PDF）** | 基于 Case 1 & Case 2 派生 3 个故障注入用例 | LQFP-48 / QFN-56 | **测试“零容错熔断”能力**：① 缺脚/重脚；② 双通道引脚冲突；③ 焊盘过宽致阻焊桥 < 0.10mm 或钢网面积比 < 0.66 | 由测试脚本基于真实 IR 自动注入可控故障（离线可复现） |

> **关键设计原则（避免仓库过大与版权问题）**：
> - 在 `cases/` 中保存**精选测试页面提取包 / 离线 Fixture JSON + 原厂 PDF 下载校验脚本（含 SHA256）**，这样评委既可以一键跑全离线复现，也可以直接喂入完整原厂 PDF 实测！
> - **STM32 真值 XML**（Case 1 客观验收利器）：可从 GitHub 开源仓库 `stm32-rs/stm32-data-sources` 或本机已安装的 STM32CubeMX `db/mcu/STM32G431C(6-8-B)Tx.xml` 中提取 1 个轻量 JSON 真值表放入 `cases/case01_stm32g431/ground_truth_pins.json`（标明来源 ST CubeMX）。

### 2.2 必须固化的嘉立创 EDA 专业版官方底层技术规范（已通过本机 `4.1.140` 实测核验）

> **⚠️ 极其重要：以下 8 条硬规则是弱模型最容易写错的“生死红线”，所有代码必须 100% 遵守！**

1. **三套完全不同的长度单位体系（绝不可混用！）**：
   - `FOOTPRINT` 与 `PCB` 图元坐标/焊盘/线宽/孔径：**全部是 `mil`**（`1 mm = 1000 / 25.4 ≈ 39.3700787 mil`），**即使 `CANVAS.unit` 写着 `"mm"`，数据依然是 `mil`**！
   - `SYMBOL` 与 `SCH_PAGE` 坐标：**全部是画布单位（`1 单位 = 10 mil`）**，Y 轴向上为正（Y-up）。
   - `TRuleContext`（设计规则内容对象，**Phase 0.5 真机 DRC 实测修订**）：**盘上 `.epcb2` 长度数值实为 `1 unit = 1 mil`**（`unit: "mil"`，与 `TPcbPad`/`TPcbLine` 同样按 `mm_to_mil` 写入；已通过 15 mil vs 25 mil 导线触发 `probeTrack` 实证，官方 `doc format TRuleContext` 中“1 unit = 10 mil”注释已过时，仅编辑器加载进内部 DRC 引擎时才 ÷10）！
2. **容器文件行语法（`.esch2` / `.epcb2`）**：
   - 每行格式：`{"type":"TYPE","ticket":N,"id":"..."}||{body}|`（仅 `DOCHEAD` 无 `id`）。
   - **行结束符**：必须纯 **LF（`\n`）**，禁止 CRLF（`\r\n`）。
   - **末尾竖线**：除**文件最后一行**外，每行末尾必须加 `|`；最后一行不加 `|`。
   - 同一容器文件内可按顺序嵌入多个文档（`DOCHEAD` 开头）：`.esch2` 内嵌 `SYMBOL` + `DEVICE` + 主文档 `SCH_PAGE`；`.epcb2` 内嵌 `SYMBOL` + `FOOTPRINT` + `DEVICE` + 主文档 `PCB`（主文档必须在最后）。
3. **CANVAS 存在性规则**：
   - `SCH_PAGE` / `SYMBOL`：必须有简化版 `CANVAS`：`{"originX":0,"originY":0}`。
   - `PCB` / `FOOTPRINT`：必须有完整版 `CANVAS`（含 `unit`, `gridXSize`, `snapXSize` 等）。
   - `DEVICE` / `CONFIG` / `SCH`：**绝不能**写 `CANVAS` 行。
4. **未分组 `groupId` 类型陷阱**：
   - 原理图/符号（`SCH_PAGE` / `SYMBOL`）：未分组写**空字符串 `""`**。
   - PCB/封装（`PCB` / `FOOTPRINT`）：未分组必须写**数字 `0`**（不是字符串 `"0"`！）。
5. **SMD 焊盘 `hole` 与 `expansion` 陷阱**：
   - SMD 贴片焊盘的 `hole` 字段，真实客户端写零尺寸对象：`{"holeType":"ROUND","width":0,"height":0}`，`layerId: 1`（顶层），`plated: true`；通孔焊盘放 `layerId: 12`（`MULTI`），`defaultPad.padType: "ELLIPSE"`。
   - `topSolderExpansion` / `topPasteExpansion` 写 **`null` 表示“遵循设计规则”**；写具体数值（mil）则覆盖规则。
   - **QFN 散热焊盘分块钢网实现方案（零歧义）**：
     - 散热主焊盘（`PAD`，`layerId: 1`）将 `topPasteExpansion` 设为极大负值（或设为 `-min(w, h) / 2` 使自动锡膏层收缩至 0），并在 **`layerId: 7`（`TOP_PASTE_MASK` 顶层锡膏层）** 用多个 `FILL` 矩形（注意：`FILL.path` 必须是**嵌套数组 `[["R", x, y, w, h, 0, 0]]`**！）精确绘制 IPC-7525 分块窗口！
     - 注意 `"R"` 矩形锚点规则：`["R", x, y, w, h, 0, 0]` 中 `(x, y)` 是**左上角（min-x, max-y）**，`h` 向 `-y` 方向延伸，覆盖区域为 $[x, x+w] \times [y-h, y]$。
     - 封装外框与丝印使用 `POLY` 折线格式：`[x0, y0, "L", x1, y1, x2, y2, x0, y0]`（丝印在 `layerId: 3`，封装本体/Courtyard 在 `layerId: 48` 或文档层 `layerId: 13`）。
6. **精确的 PCB 图层 ID（`EPCB_LayerId`，实测 4.1.140）**：
   - `1` = `TOP`（顶层铜皮），`2` = `BOTTOM`，`3` = `TOP_SILKSCREEN`，`5` = `TOP_SOLDER_MASK`，`7` = `TOP_PASTE_MASK`，`9` = `TOP_ASSEMBLY`，`11` = `BOARD_OUTLINE`，`12` = `MULTI`，`13` = `DOCUMENT`，`48` = 元件体/占位区。
7. **设计规则 `RULE` 与 `REGION` 隐藏陷阱（实测 4.1.140）**：
   - 差分对规则枚举官方拼写是 **`DIFFER_ENTAIL`**（不是 `DIFFERENTIAL`！千万别手滑改拼写）。
   - `RULE` 行的 `id` 是 JSON 数组串 `["RULE","<ERuleType>","<ruleName>"]`，且写盘时 `ruleType` 与 `ruleName` **不出现在 body 载荷中**（只存在于外层 `id`）；同理 `RULE_SELECTOR` 的 `id` 是 `["RULE_SELECTOR", <selector>]`。
   - **`TPcbRegion` 致命静默丢弃坑**：`REGION.width` **必须严格 `> 0`**（单位 mil，如写 `2`），若为 `0` 或空，解码端会**静默丢弃整条禁布区且不报任何错误**！另：`PROHIBIT` 区域盘上 `name` 字段会落成 `"PROHIBIT"`，判断类型一律以 `regionType` 为准。
   - **规则落地诚实三档界定（绝不夸大宣称）**：
     - **Tier 1 · 嘉立创原生 DRC 硬执行**：`DIFFER_ENTAIL`（差分对）、`TRACK`（电源线宽）、`REGION PROHIBIT`（禁布区）、`RADIUS`（过孔孔径）——可真实写入 `.epcb2` 及经 `eda.pcb_Drc` 触发原生 DRC。
     - **Tier 2 · PCB 物理几何实体落盘**：Layer 7 `TOP_PASTE_MASK` 分块钢网 `FILL`、`TPcbVia` 散热过孔阵。
     - **Tier 3 · 结构化元属性 + 自带 `verify` 扩展审计（非原生 DRC）**：嘉立创 `ERuleType` 中**不存在**“去耦电容欧氏距离”与“Strapping 上下拉”原生 DRC 规则；这两类规则诚实标注为写入 `DEVICE` 扩展属性与原理图注释，并由工具自带 `verify` 命令解析 `.epcb2`/`.esch2` 坐标与网表执行补充几何/语义审计。
8. **Windows 下调用 `lceda-pro.exe` 的两个必知坑**：
   - 在 PowerShell 直接 `$x = & lceda-pro --help` 会捕不到 stdout；在 Python 中必须使用 `subprocess.run([exe, ...], capture_output=True, text=True, encoding="utf-8")`（已在本机实测 RC=0 稳定返回 JSON！）。
   - 所有传给 `lceda-pro` 或 JS 代码的文件路径必须统一使用**正斜杠 `/`**（如 `D:/Projects/HardwareAgent/...`）。
   - 每次 `lceda-pro format validate --file <path>` 返回后，必须同时检查顶层 `ok` 和嵌套的 **`value.ok`**（有错误时顶层 `ok` 仍可能为 `true`！）。

### 2.3 Python 依赖清单（`pyproject.toml`）

```toml
[project]
name = "pinseal"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = [
    "pydantic>=2.10",
    "pymupdf>=1.25",
    "jinja2>=3.1",
    "openai>=1.60",
    "httpx>=0.28",
    "jsonschema>=4.23",
    "typer>=0.15",
]

[project.optional-dependencies]
dev = [
    "pytest>=8.3",
    "pytest-cov>=6.0",
    "ruff>=0.9",
]
```

---

## 三、系统总体架构与仓库目录蓝图

### 3.1 核心流水线架构（AI 负责非结构化提取，Python 确定性内核负责全部数学与校验）

```text
[输入层] 原厂 Datasheet PDF (+ 可选芯片型号/密度等级 A|B|C / 可选原厂 XML 真值)
    │
    ▼
[Stage 1 · PDF 智能定向定位器] (pdf_locator.py · 纯 Python PyMuPDF)
    ├─ 扫描目录与关键词，零 Token 定位 3 类关键页：
    │   ① 引脚定义表页（Pin Description / Pinout Table）
    │   ② 封装机械尺寸图页（Package Mechanical Data / Outline / Land Pattern）
    │   ③ 硬件设计约束页（Power Supply / Decoupling / Layout Guidelines / Thermal / USB/RF）
    └─ 导出关键页纯文本 + 表格块 + 300 DPI PNG 局部图（严格控 Token 成本）
    │
    ▼
[Stage 2 · 异构双通道信息提取引擎] (extractors/ · 严格避免同源幻觉)
    ├─ 通道 A（LLM 结构化语义抽取）：基于关键页表格文本规范化为 PinTableIR / PackageDimsIR / DesignRulesIR
    ├─ 通道 B（真异构独立复核通道，按权威度优先）：
    │   ├─ ① 原厂真值锚点（如 ST CubeMX XML / JSON，最高置信度）
    │   ├─ ② 纯确定性 PyMuPDF `find_tables()` + 正则表格解析器（零 LLM 相关性）
    │   └─ ③ 跨厂商异构模型；或 VLM 仅做粗粒度结构核对（总脚数、四边分布、Pin 1、电源/地脚号，不拿 VLM OCR 单字符拼写误杀正例）
    └─ 每条提取结果强制携带 evidence（页码 page、原文片段 quote、置信度 confidence）
    │
    ▼
[Stage 3 · 零容错交叉验证与三级分级熔断闸门] (verifier/cross_check.py · 纯 Python 确定性)
    ├─ 规则 V1：引脚总数 == 封装标称引脚数（含 EPAD 映射核对）
    ├─ 规则 V2：引脚编号连续性校验（无缺失、无重复；BGA 按 JEDEC 网格字母表跳过 I/O/Q/S/X/Z 核对）
    ├─ 规则 V3：双通道逐脚比对（电源/地属性或原厂真值冲突 → L1 ERROR；普通 IO 拼写差异 → L2 REVIEW_REQUIRED）
    ├─ 规则 V4：机械尺寸物理自洽性校验（min ≤ nom ≤ max；(N_side - 1) * pitch < body_size；EPAD < body_size - 2*lead）
    ├─ 规则 V5：IPC-7351B & IPC-7525 工艺边界校验（阻焊桥 < 0.10mm 或钢网面积比 < 0.66 / 宽高比 < 1.5 → L1 ERROR）
    └─ ★ 三级分级熔断决策：
        ├─ L1 硬熔断（ERROR，Exit Code 2，禁止落盘，不支持 `--resolve` 放行）：立即阻断落盘，输出冲突报告！
        ├─ L2 软熔断（REVIEW_REQUIRED，Exit Code 3）：暂停并导出待裁决清单，允许用户确认后传 `--resolve adjudications.json` 签字放行！
        └─ L3 提示（WARNING，Exit Code 0）：仅记录告警（如 0.10–0.15mm 阻焊桥警戒、2/4 层盘中孔成本提醒），正常落盘。
    │
    ▼（仅当 0 ERROR 通过闸门后执行）
[Stage 4 · 确定性几何与符号求解器] (solvers/ · 纯 Python 零 LLM 参与)
    ├─ ipc7351.py：RSS 公差求解 Z_max / G_min / X_max + 焊盘坐标生成 + 丝印避让 + Courtyard + Pin1 标识
    ├─ stencil_thermal.py：QFN/HTSSOP 散热盘分块钢网窗口（Windowpane）+ 散热过孔阵求解
    └─ symbol_partition.py：百脚 MCU 多 Unit 自动分组（Power/System, Bank A/B/C, Analog/HS）与 10-mil 网格布局
    │
    ▼
[Stage 5 · 嘉立创原生格式生成 & `.eprj3` 规则注入引擎] (eda/ · 纯 Python + lceda-pro CLI)
    ├─ emitter_symbol.py / emitter_footprint.py / emitter_device.py（严格对齐 4.1.140 schema）
    ├─ project_builder.py：组装完整可打开的 `<chip>.eprj3` 验证工程（含示范外围电路：去耦电容/差分对/测试网表 + 设计规则 RULE/REGION 注入）
    └─ lceda_cli.py：
        ① 调用 `lceda-pro format validate --file <esch2/epcb2>` 做离线语法/引用强校验
        ② 可选启动 headless 会话调用 `PCB_Drc` 写入/核验规则并运行真机 `check()` DRC
    │
    ▼
[Stage 6 · 单文件交互式 HTML 审查报告 & 多模型评测矩阵] (report/ & benchmarks/)
    ├─ report_html.py：生成单文件自包含 `audit_report.html`（内置交互式 SVG 符号/封装分层图 + 引脚证据表 + IPC 计算单 + 规则清单 + CLI 验收徽章）
    └─ benchmarks/run_matrix.py：一键对同一组案例横向跑 ≥3 家大模型厂商并生成对比报告
```

### 3.2 仓库目录结构（严格锁定，弱模型不得随意改动顶层结构）

```text
D:\Projects\HardwareAgent\
├── PROJECT_STATE.md                   # 【双模型同步记忆文件】当前阶段锁、执行回报、审查纠偏与踩坑记忆
├── PinSeal-全流程开发与分阶段验收方案.md # 本主方案文档（架构、公式、分阶段施工与验收标准）
├── README.md                          # 中文项目主页（含 #嘉立创EDA AI生态热身赛、一键复现、架构图）
├── ACCEPTANCE.md                      # 赛事目标验收表（逐项指标 + 命令 + 实测输出截图/日志路径）
├── pyproject.toml                     # Python 包配置与依赖声明
├── .gitignore                         # 忽略 .venv, __pycache__, 临时输出、API Key 文件
├── skill/
│   ├── SKILL.md                       # 面向 Claude Code / Antigravity / Codex / Trae 的标准 Agent Skill
│   └── references/
│       ├── easyeda-format-gotchas.md  # 嘉立创 4.1.140 格式红线速查（单位/图层/RULE/validate）
│       ├── ipc7351-7525-cheatsheet.md # IPC-7351B 焊盘与 IPC-7525 钢网分块参数表
│       └── chip-rule-taxonomy.md      # 芯片手册设计约束分类词典（去耦/差分/热过孔/Keepout/Strapping）
├── src/
│   └── pinseal/
│       ├── __init__.py
│       ├── cli.py                     # 统一命令行入口 `python -m pinseal ...`
│       ├── models/                    # 【Phase 1】Pydantic v2 数据契约（零外部副作用）
│       │   ├── __init__.py
│       │   ├── ir.py                  # PinSpec, PinTableIR, PackageDimsIR, DesignRulesIR, ChipSpecIR
│       │   ├── geometry.py            # PadGeom, StencilAperture, ThermalVia, FootprintGeom, SymbolUnitGeom
│       │   └── verification.py        # CheckIssue, Severity, VerificationReport
│       ├── solvers/                   # 【Phase 2】100% 确定性数学求解器（零 LLM）
│       │   ├── __init__.py
│       │   ├── ipc7351.py             # LQFP / QFN / SOIC / DFN / BGA IPC-7351B 焊盘与 Courtyard 计算
│       │   ├── stencil_thermal.py     # IPC-7525 散热盘分块钢网 & 散热过孔阵计算
│       │   └── symbol_partition.py    # 符号引脚语义分组、多 Unit 拆分与坐标排布
│       ├── verifier/                  # 【Phase 2】零容错交叉验证与硬熔断引擎
│       │   ├── __init__.py
│       │   ├── cross_check.py         # V1~V5 全部硬约束校验、双通道比对、真值比对、熔断决策
│       │   └── truth_adapters.py      # ST CubeMX XML / JSON 真值加载适配器
│       ├── eda/                       # 【Phase 3】嘉立创 EDA 4.1.140 原生格式发射器与 CLI 桥接
│       │   ├── __init__.py
│       │   ├── units.py               # mm↔mil / rule_internal / sch_unit 精确换算与 ID 生成
│       │   ├── record_writer.py       # 行格式 `{head}||{body}|`（LF、末行无`|`、ticket 管理）
│       │   ├── emitter_symbol.py      # 生成 SYMBOL 文档记录流（支持多 PART / Unit）
│       │   ├── emitter_footprint.py   # 生成 FOOTPRINT 文档记录流（含 Layer 7 分块钢网 FILL + 散热过孔）
│       │   ├── emitter_device.py      # 生成 DEVICE 元数据记录流
│       │   ├── rule_injector.py       # 将 DesignRulesIR 映射为 .epcb2 RULE / RULE_SELECTOR / REGION / NET
│       │   ├── project_builder.py     # 生成完整 .eprj3 文件夹工程（.eprj3 + .esch2 + .epcb2 + .ecfg + .evar）
│       │   └── lceda_cli.py           # 自动探测并调用 lceda-pro.exe（format validate / headless DRC）
│       ├── ingest/                    # 【Phase 4】PDF 定位与双通道大模型提取器
│       │   ├── __init__.py
│       │   ├── pdf_locator.py         # PyMuPDF 自动定位引脚页、机械图页、布局规则页并导出图/表
│       │   ├── llm_client.py          # 统一 OpenAI-compatible 客户端（支持多厂商切换与 Token 统计）
│       │   ├── extract_pins.py        # 通道 A（表格/文本）+ 通道 B（视觉/独立复核）引脚提取
│       │   ├── extract_package.py     # 机械尺寸表与封装轮廓提取
│       │   └── extract_rules.py       # 电气/热/高速/去耦硬约束提取
│       └── report/                    # 【Phase 5】单文件交互式 HTML 审查看板
│           ├── __init__.py
│           ├── svg_render.py          # 纯 Python 生成高精度分层封装 SVG 与多 Unit 符号 SVG
│           ├── html_builder.py        # Jinja2 渲染单文件自包含 audit_report.html
│           └── templates/
│               └── audit_report.html.j2
├── cases/                             # 【Phase 5】≥4 个公开可复现测试案例（3 正例 + 1 埋雷反例组）
│   ├── README.md                      # 案例说明、PDF 来源与一键复现命令
│   ├── case01_stm32g431_lqfp48/       # 正例 1：LQFP-48 MCU + CubeMX 真值表 + 离线 Fixture + 预期输出
│   ├── case02_esp32s3_qfn56/          # 正例 2：QFN-56 0.4mm 异形散热盘 + 分块钢网 + RF Keepout
│   ├── case03_bq25895_wqfn24/         # 正例 3：PMIC 电源管理芯片 + 大电流 TRACK + 去耦/热规则
│   └── case04_fault_injection/        # 反例组：缺脚/重脚、双通道冲突、阻焊桥/钢网面积比违规（必须熔断）
├── benchmarks/                        # 【Phase 6】多厂商大模型横向测评框架与结果
│   ├── run_matrix.py                  # 一键跑多模型测评（记录准确率/误差/熔断率/耗时/Token）
│   ├── models.example.yaml            # 模型配置模板（严禁提交真实 API Key）
│   └── results/                       # 各厂商实测报告（JSON + Markdown 汇总表）
└── tests/                             # 全程伴随每个 Phase 的单元测试与集成测试
    ├── test_models.py
    ├── test_ipc7351.py
    ├── test_stencil_thermal.py
    ├── test_symbol_partition.py
    ├── test_verifier.py
    ├── test_eda_emitter.py
    ├── test_lceda_cli_validate.py
    ├── test_pdf_locator.py
    └── test_end_to_end_cases.py
```

---

## 四、核心数据结构与确定性数学公式规格（弱模型编码直接照抄）

### 4.1 关键数据契约（`src/pinseal/models/ir.py`）

所有中间表示使用 **Pydantic v2 `BaseModel`**，开启 `extra="forbid"`，确保弱模型不会拼错字段名：

1. **`DimensionRange`**：
   - `min_mm: float`, `nom_mm: float`, `max_mm: float`
   - 校验器：`min_mm <= nom_mm <= max_mm`，且 `min_mm >= 0`。
   - 计算属性：`tolerance_mm = max_mm - min_mm`。
2. **`PinSpec`**：
   - `number: str`（支持 `"1"`, `"48"`, `"EP"` / `"57"`, BGA `"A1"`）
   - `name: str`（主引脚名，如 `"PA11"`, `"VDD_1"`, `"EPAD_GND"`）
   - `alt_functions: list[str]`（复用功能列表，如 `["USB_DM", "TIM1_CH4", "CAN_RX"]`）
   - `electrical_type: Literal["POWER_IN", "POWER_OUT", "GND", "INPUT", "OUTPUT", "BIDIR", "PASSIVE", "NC", "ANALOG", "BOOT_STRAP", "CLOCK"]`
   - `bank: str`（逻辑分组，如 `"POWER"`, `"SYSTEM"`, `"PORTA"`, `"PORTB"`, `"USB"`, `"RF"`）
   - `voltage_domain: str | None`（如 `"VDD_3V3"`, `"VDDA"`, `"VBUS_5V"`）
   - `five_volt_tolerant: bool | None`
   - `strapping_note: str | None`（如 `"BOOT0: pull-down 10k for normal flash boot"`）
   - `evidence_page: int`、`evidence_quote: str`、`confidence: float`（0.0~1.0）
3. **`PackageDimsIR`**：
   - `package_name: str`（如 `"LQFP-48_7x7mm_P0.5mm"`）
   - `family: Literal["LQFP", "QFN", "SOIC", "DFN", "HTSSOP", "BGA"]`
   - `pin_count: int`（外围引脚数，不含 EPAD）
   - `has_exposed_pad: bool`
   - `epad_pin_number: str | None`（若 `has_exposed_pad=True`，通常为 `str(pin_count + 1)`，如 QFN-56 的 `"57"`）
   - `pitch_mm: float`（引脚中心距 $e$）
   - `body_x: DimensionRange`（本体宽 $D_1$ / $D$）
   - `body_y: DimensionRange`（本体长 $E_1$ / $E$）
   - `span_x: DimensionRange`（相对引脚外端距 $D$；对 QFN 等无引脚封装等于 `body_x`）
   - `span_y: DimensionRange`（相对引脚外端距 $E$；对 QFN 等于 `body_y`）
   - `lead_width: DimensionRange`（引脚宽 $b$）
   - `lead_length: DimensionRange`（引脚接触长度 $L$）
   - `epad_x: DimensionRange | None`、`epad_y: DimensionRange | None`
   - `pins_per_side: tuple[int, int, int, int] | None`（左、下、右、上四边引脚数，之和必须等于 `pin_count`；对 SOIC/HTSSOP 为 `(N/2, 0, N/2, 0)`）
   - `density_level: Literal["A", "B", "C"] = "B"`（默认 IPC Density Level B = Nominal）
   - `evidence_page: int`
4. **`DesignRulesIR`**：
   - `decoupling_rules: list[DecouplingRule]`（`target_pins`, `cap_value`, `max_distance_mm`, `evidence_page`, `quote`）
   - `diff_pair_rules: list[DiffPairRule]`（`pair_name`, `pos_pin`, `neg_pin`, `impedance_ohm`, `trace_width_mm`, `spacing_mm`, `max_skew_mm`, `evidence_page`, `quote`）
   - `power_track_rules: list[PowerTrackRule]`（`net_pattern`, `min_width_mm`, `default_width_mm`, `max_current_a`, `evidence_page`, `quote`）
   - `thermal_via_rule: ThermalViaRule | None`（`drill_mm`, `pad_mm`, `pitch_mm`, `target_net`, `evidence_page`）
   - `keepout_rules: list[KeepoutRule]`（`zone_name`, `prohibit_types: list[Literal["COPPER", "TRACK", "VIA", "COMPONENT"]]`, `clearance_mm`, `anchor_pins`, `evidence_page`, `quote`）
   - `strapping_rules: list[StrappingRule]`（`pin_number`, `pin_name`, `default_state`, `pull_resistor_ohm`, `evidence_page`, `quote`）

### 4.2 确定性 IPC-7351B 焊盘求解公式（`src/pinseal/solvers/ipc7351.py`）

**禁止 LLM 计算任何坐标！全部由以下确定性公式计算：**

1. **公差参数默认值（可配置）**：
   - PCB 制造公差 $F = 0.10\text{ mm}$
   - 贴片机贴装精度 $P = 0.05\text{ mm}$
   - 焊盘圆整网格：取 $0.01\text{ mm}$ 精度（写盘时转为 `mil` 保留 4 位小数）

2. **焊脚延伸目标表（IPC-7351B，单位 mm）**：

| 封装家族 | 密度等级 | Toe ($J_t$) | Heel ($J_h$) | Side ($J_s$) | Courtyard Excess |
|---|---|---:|---:|---:|---:|
| **LQFP / SOIC / HTSSOP（Gull-Wing, pitch ≤ 0.625mm）** | A (Most) | `0.55` | `0.45` | `0.01` | `0.50` |
| **LQFP / SOIC / HTSSOP（Gull-Wing, pitch ≤ 0.625mm）** | **B (Nominal, 默认)** | `0.35` | `0.35` | `-0.02` | `0.25` |
| **LQFP / SOIC / HTSSOP（Gull-Wing, pitch ≤ 0.625mm）** | C (Least) | `0.15` | `0.25` | `-0.04` | `0.10` |
| **LQFP / SOIC（Gull-Wing, pitch > 0.625mm）** | B (Nominal) | `0.35` | `0.35` | `0.03` | `0.25` |
| **QFN / DFN（No-Lead）** | A (Most) | `0.40` | `0.00` | `-0.04` | `0.50` |
| **QFN / DFN（No-Lead）** | **B (Nominal, 默认)** | `0.30` | `0.00` | `-0.04` | `0.25` |
| **QFN / DFN（No-Lead）** | C (Least) | `0.20` | `0.00` | `-0.04` | `0.10` |

3. **RSS 统计公差方程**（分别对 X 轴与 Y 轴求解）：
   - 令 $L_{\min} = \text{span.min\_mm}$，$L_{\max} = \text{span.max\_mm}$，$C_L = L_{\max} - L_{\min}$
   - 内侧接触跨距：$S_{\max} = L_{\max} - 2 \cdot \text{lead\_length.min\_mm}$，$S_{\min} = L_{\min} - 2 \cdot \text{lead\_length.max\_mm}$，$C_S = S_{\max} - S_{\min}$
   - 引脚宽公差：$W_{\min} = \text{lead\_width.min\_mm}$，$C_W = \text{lead\_width.max\_mm} - W_{\min}$
   - 求解：
     $$Z_{\max} = L_{\min} + 2 J_t + \sqrt{C_L^2 + F^2 + P^2}$$
     $$G_{\min} = S_{\max} - 2 J_h - \sqrt{C_S^2 + F^2 + P^2}$$
     $$X_{\max} = W_{\min} + 2 J_s + \sqrt{C_W^2 + F^2 + P^2}$$
   - 单个焊盘尺寸与中心距：
     $$\text{pad\_len} = \frac{Z_{\max} - G_{\min}}{2}, \quad \text{pad\_center\_span} = \frac{Z_{\max} + G_{\min}}{2}, \quad \text{pad\_width} = X_{\max}$$
   - **嘉立创工艺安全兜底校验（V5 规则）**：
     - 相邻焊盘边到边间隙 $\text{gap} = e - \text{pad\_width}$。
     - 若 $\text{gap} < 0.15\text{ mm}$（普通绿油阻焊桥极易断桥），发 `WARNING`；若 $\text{gap} < 0.10\text{ mm}$（直接触发制板/贴片连锡高风险），触发 **`ERROR` 熔断**！
     - 四方引脚遵循 **JEDEC 逆时针（CCW）编号规范**：Pin 1 位于**左侧最上方**（`left` 边从上到下 `1..nL` → `bottom` 边从左到右 → `right` 边从下到上 → `top` 边从右到左）。

### 4.3 确定性 IPC-7525 散热盘分块钢网与过孔阵求解（`src/pinseal/solvers/stencil_thermal.py`）

输入：散热焊盘尺寸 $P_x \times P_y$（mm）、钢网厚度 $T = 0.12\text{ mm}$（嘉立创 SMT 常用 0.12mm 激光钢网，可配）、目标覆盖率 $C \in [0.55, 0.70]$（默认 `0.60`）、最小筋宽 $w_{\text{web}} \ge 0.25\text{ mm}$、边距缩进 $m_{\text{edge}} = 0.15\text{ mm}$。

1. **自动选择最佳网格数 $(N_x, N_y)$**：
   - 令每个开窗理想边长落在 $[0.8\text{ mm}, 1.4\text{ mm}]$ 区间，计算候选 $N_x = \max(1, \text{round}(P_x / 1.2))$，$N_y = \max(1, \text{round}(P_y / 1.2))$（若 $P_x, P_y \ge 2.2\text{ mm}$ 强制 $N_x, N_y \ge 2$，避免整块单窗空洞）。
2. **反解单个开窗尺寸 $(a_x, a_y)$**：
   - 可用区域 $U_x = P_x - 2 m_{\text{edge}} - (N_x - 1) w_{\text{web}}$，$U_y = P_y - 2 m_{\text{edge}} - (N_y - 1) w_{\text{web}}$。
   - 按目标面积 $A_{\text{target}} = C \cdot P_x P_y$ 等比缩放：
     $$k = \sqrt{\frac{A_{\text{target}}}{U_x U_y}}, \quad a_x = \min\left(\frac{U_x}{N_x}, \frac{U_x}{N_x} \cdot k\right), \quad a_y = \min\left(\frac{U_y}{N_y}, \frac{U_y}{N_y} \cdot k\right)$$
3. **强制通过 IPC-7525 双重公式验收**：
   - 实际覆盖率：$C_{\text{actual}} = \frac{N_x N_y a_x a_y}{P_x P_y} \in [0.50, 0.80]$
   - 宽高比：$\text{AR}_{\text{aspect}} = \frac{\min(a_x, a_y)}{T} \ge 1.50$
   - 面积比：$\text{AR}_{\text{area}} = \frac{a_x a_y}{2(a_x + a_y)T} \ge 0.66$
   - 任一不达标则自动微调网格 $(N_x, N_y)$ 重算；仍不达标则报 `ERROR` 熔断。
4. **散热过孔阵求解（含嘉立创 2/4/6 层塞孔工艺与成本感知）**：
   - 模型参数显式包含 `board_layers: Literal[2, 4, 6] = 4` 与 `via_in_pad_mode: Literal["resin_plugged_6l", "web_placed_or_tented_2l4l", "none"]`。
   - **嘉立创（JLCPCB）真实工艺与成本规则**（必须写入求解策略与审查报告，不得漏报！）：
     - **钻孔与孔环**：推荐内径 **`0.30 mm`**（11.81 mil，避免 `< 0.30 mm` 触发小孔附加费）、外径 **`0.50–0.60 mm`**（满足外径 ≥ 内径 + 0.15 mm 推荐孔环）、中心距 `1.00–1.20 mm`、距散热盘边缘 ≥ `0.45 mm`、同网络孔边到孔边 ≥ `0.20 mm`。
     - **6 层及以上板（`resin_plugged_6l`）**：嘉立创**免费支持盘中孔（树脂塞孔 + 电镀盖帽）**，可直接按均匀阵列打在 EPAD 内部并标注“免费盘中孔工艺”。
     - **4 层板（需特殊工艺收费）与 2 层板（不支持标准免费盘中孔）**：普通未塞孔过孔直接打在 QFN 散热盘锡膏开窗内会在回流焊时发生**漏锡/虚焊/背面锡珠**！生成器对 2/4 层板必须：① 在报告中以显著 `WARNING` 标明“4 层板树脂塞孔需额外收费 / 2 层板不支持免费盘中孔，存在漏锡风险”；② 支持 `web_placed_or_tented_2l4l` 模式，优先将散热过孔排布在分块钢网的**筋位（Web）十字交叉处**（避开锡膏窗口中心）并标注“背面绿油盖孔”或由用户改选 `none`。

---

## 五、面向“弱模型直读执行 + 强模型阶段审查”的分阶段施工计划（Phase 0 ~ Phase 6）

> **⚠️ 弱模型开工必读（自动状态机规则，严格遵守）**：
> 1. **开工前先读 [`PROJECT_STATE.md`](./PROJECT_STATE.md)**：只允许执行其中 `current_phase` 指向且 `status == READY_FOR_WEAK_MODEL`（或 `FIX_REQUIRED`）的那 **1 个阶段**，**严禁跨阶段抢跑**！
> 2. **做完立即自测并回写记忆**：完成本阶段清单后，必须实际运行本阶段的【自动化验收命令】，将**真实命令行输出、新增/修改文件列表、遇到的问题**写入 `PROJECT_STATE.md` 对应阶段的“弱模型执行回报”栏，并将顶部状态改为 `WAITING_STRONG_REVIEW`。
> 3. **立即停机等待强模型检查**：在 `PROJECT_STATE.md` 未被强模型更新为 `APPROVED` 并解锁下一阶段前，**绝对不要执行后续 Phase，也不要擅自 `git commit`**（或仅在强模型审查通过后按建议提交）。
> 4. **每次修复都同步记忆**：若强模型审查后将状态设为 `FIX_REQUIRED` 并列出纠偏项，弱模型须逐条修正后重新跑验收命令并更新 `PROJECT_STATE.md` 再次提审。

---

### Phase 0：仓库初始化、环境验证与项目骨架搭建（预计 0.5 天）

#### 本阶段目标与严格边界
- **只做**：初始化 Git 仓库、创建标准目录骨架、`pyproject.toml`、基础 `.gitignore`、以及一条能跑通本机 `lceda-pro.exe` 的最小探测脚本。
- **严禁**：本阶段不要写任何 PDF 解析、LLM 调用或 `.eprj3` 业务代码。

#### 弱模型执行清单（步步到位）
1. 在 `D:\Projects\HardwareAgent` 执行 `git init`，配置默认分支 `main`。
2. 按本文档 **3.2 节** 创建完整空目录树与各包 `__init__.py`。
3. 编写 `pyproject.toml`（按 2.3 节依赖，注册入口 `pinseal = "pinseal.cli:app"`），并执行 `pip install -e ".[dev]"`（若缺 `pytest` / `typer` / `jsonschema` 自动安装）。
4. 编写 `src/pinseal/eda/lceda_cli.py` 的第一版**只读探测功能**：
   - `detect_lceda_executable() -> Path`：按顺序检查环境变量 `LCEDA_PRO_EXE` → `shutil.which("lceda-pro")` → Windows 常见安装路径（含 `D:/Develop/Lceda-pro/lceda-pro.exe`）。
   - `get_version_info() -> dict`：用 `subprocess.run([str(exe), "--help"], capture_output=True, text=True, encoding="utf-8")` 解析版本号（不得使用 PowerShell 管道拼接）。
5. 编写 `src/pinseal/cli.py` 骨架，提供 `pinseal doctor` 命令，输出 JSON（Python 版本、`lceda-pro` 路径与版本、关键依赖版本）。
6. 编写 `tests/test_doctor.py` 验证 `detect_lceda_executable()` 与 `pinseal doctor`。

#### 本阶段自动化验收命令
```powershell
python -m pytest tests/test_doctor.py -v
python -m pinseal doctor
```

#### 强模型（我）审查门禁 Checklist
- [ ] 是否未混入 `Car2.0` 或任何无关旧文件？
- [ ] `.gitignore` 是否屏蔽了 `.env`、API Key、`*.pdf`（大文件策略已约定）与临时输出？
- [ ] `lceda_cli.py` 是否避免硬编码绝对路径，并正确捕获 `lceda-pro.exe` stdout（实测输出 `4.1.140`）？
- [ ] **Git Commit**：`chore: init repo structure and lceda-pro CLI detector`

---

### Phase 0.5：真机 `.eprj3` 格式与 GUI 可行性探针（Spike，预计 0.5 天 · 最高优先级风险前置！）

> **设立原因**：绝不在未实测过嘉立创 4.1.140 客户端真实读写与 GUI 渲染前盲写上层求解器！本阶段用半天打穿最容易翻车的底层格式与规则链路，把格式不确定性归零。

#### 本阶段目标与严格边界
- **只做**：写一个独立探针脚本 `scripts/spike_eprj3_probe.py`，硬编码生成一个**最小可运行 `.eprj3` 探针工程**（`tmp/spike_probe/`），并用本机 `lceda-pro 4.1.140` 跑通离线 `format validate` + 真机 GUI 打开肉眼核对 + 无头 `eda.pcb_Drc.check()`。
- **严禁**：本阶段不写通用 Pydantic 模型、不写 IPC 求解器、不接 LLM。

#### 弱模型执行清单（步步到位）
1. 先查询并保存本机 `lceda-pro doc format` 的核心类型定义到 `docs/lceda_4.1.140_schemas/`（`TMSymbol`, `TSchPin`, `TSchAttr`, `TMFootprint`, `TPcbPad`, `TPcbFill`, `TPcbPoly`, `TPcbVia`, `TPcbRegion`, `TRuleWire`, `TRuleSelectorWire`, `TMDevice`）。
2. 编写 `scripts/spike_eprj3_probe.py`，生成最小 `tmp/spike_probe/` 工程，必须同时覆盖以下 **5 类高风险图元**：
   - 1 个极简 4 脚 `SYMBOL` + `DEVICE` + `SCH_PAGE`（`P1.esch2`）；
   - 1 个极简 `QFN-16` 封装（含 SMD `PAD` + 中央 EPAD + **`layerId: 7` 2×2 分块钢网 `FILL`** + 1 颗散热 `VIA` + Layer 3 丝印 + Layer 48 Courtyard）；
   - 1 条 **`ERuleType.DIFFER_ENTAIL`** `RULE` + `RULE_SELECTOR` + `NET` 差分对；
   - 1 条 **`ERuleType.TRACK`** `RULE` + `RULE_SELECTOR`；
   - 1 个 **`TPcbRegion`** 禁布区（`regionType: "PROHIBIT"`, **`width > 0`**！）。
3. 调用 `lceda-pro format validate --file tmp/spike_probe/sch/Schematic1/P1.esch2` 与 `tmp/spike_probe/pcb/PCB1.epcb2`，记录完整返回 JSON，确保两者均满足 **`ok == true` 且 `value.ok == true`（0 ERROR）**。
4. 通过 `lceda-pro open --path tmp/spike_probe/spike_probe.eprj3` 实测调用 `eda.pcb_Drc.check(true, false, true)` 与 `eda.pcb_Drc.getCurrentRuleConfiguration()`，验证注入的规则与 REGION 是否被客户端真正识别，并记得 `session close --destroy`。
5. 把实测中发现的任何字段差异/隐性限制整理写入 `docs/lceda_4.1.140_spike_findings.md` 并同步回写 `PROJECT_STATE.md`。

#### 本阶段自动化验收命令
```powershell
python scripts/spike_eprj3_probe.py --out tmp/spike_probe --verify-cli
```

#### 强模型（我）审查门禁 Checklist
- [ ] `P1.esch2` 与 `PCB1.epcb2` 是否均以 `value.ok == true`（0 ERROR）通过 `lceda-pro format validate`？
- [ ] **本机嘉立创 EDA GUI 实开确认**：Layer 7 2×2 分块钢网窗口、散热过孔、Keepout REGION、以及设计规则面板里的 `DIFFER_ENTAIL` / `TRACK` 是否**全部真实可见且数值换算正确**（没差 10 倍）？
- [ ] 探针实测出来的 100% 合法 JSON 行模板是否已沉淀到 `docs/lceda_4.1.140_spike_findings.md`，供 Phase 3 直接复用？
- [ ] **Git Commit**：`chore(spike): verify EasyEDA Pro 4.1.140 .eprj3 footprint/stencil/rule/region roundtrip`

---

### Phase 1：数据契约（IR Schema）与核心模型层（预计 0.5 天）

#### 本阶段目标与严格边界
- **只做**：实现 `src/pinseal/models/ir.py`、`geometry.py`、`verification.py`，以及对应的严格单元测试与 JSON Schema 导出。
- **严禁**：本阶段不写求解器、不写文件发射器、不碰 LLM。

#### 弱模型执行清单（步步到位）
1. 编写 `src/pinseal/models/ir.py`：严格按照 **4.1 节** 实现 `DimensionRange`、`PinSpec`、`PinTableIR`、`PackageDimsIR`、`DecouplingRule`、`DiffPairRule`、`PowerTrackRule`、`ThermalViaRule`、`KeepoutRule`、`StrappingRule`、`DesignRulesIR`、`ChipSpecIR`。
   - 所有模型统一配置 `model_config = ConfigDict(extra="forbid")`。
   - `DimensionRange` 必须用 `@model_validator(mode="after")` 强校验 `0 <= min_mm <= nom_mm <= max_mm`。
   - `PackageDimsIR` 必须校验 `pins_per_side` 之和等于 `pin_count`（若提供）。
2. 编写 `src/pinseal/models/geometry.py`：定义 `PadGeom`（位置/尺寸/角度/层/编号/是否散热盘）、`StencilAperture`（中心/宽高/面积/面积比/宽高比）、`ThermalViaGeom`、`PolylineGeom`、`FootprintGeom`、`SymbolPinGeom`、`SymbolUnitGeom`、`SymbolGeom`。
3. 编写 `src/pinseal/models/verification.py`：定义 `Severity = Literal["ERROR", "REVIEW_REQUIRED", "WARNING", "INFO"]`、`CheckIssue(code, severity, category, message, pin_or_field, evidence, suggestion)`、`AdjudicationItem(pin_or_field, chosen_value, reviewer_note)`、`VerificationReport(passed: bool, hard_halted: bool, needs_review: bool, summary: dict, issues: list[CheckIssue])`。
4. 在 `tests/test_models.py` 编写 ≥15 个单测，覆盖正常序列化/反序列化、非法公差（`min > max`）、未知字段拒绝（`extra="forbid"`）、非法引脚数之和拦截。

#### 本阶段自动化验收命令
```powershell
python -m pytest tests/test_models.py -v
```

#### 强模型（我）审查门禁 Checklist
- [ ] 所有单位字段是否显式带后缀（`_mm` / `_mil` / `_ohm` / `_a`），杜绝无单位裸 float？
- [ ] `PinSpec` 与 `DesignRulesIR` 的每条规则是否都强制包含 `evidence_page` 溯源字段？
- [ ] `VerificationReport.halted` 是否严格绑定 `any(i.severity == "ERROR" for i in issues)`？
- [ ] **Git Commit**：`feat(models): define strict Pydantic v2 IR, geometry, and verification schemas`

---

### Phase 2：100% 确定性数学内核（IPC-7351B + IPC-7525 钢网 + 符号拆 Unit + 零容错熔断引擎）（预计 1.5 天）

#### 本阶段目标与严格边界
- **只做**：实现 `src/pinseal/solvers/` 与 `src/pinseal/verifier/` 全部纯 Python 确定性算法与高覆盖率单测。
- **严禁**：严禁在 `solvers/` 与 `verifier/` 中导入任何 LLM SDK 或网络请求！

#### 弱模型执行清单（步步到位）
1. 实现 `src/pinseal/solvers/ipc7351.py`：
   - 严格按 **4.2 节** 公式与 Density Level A/B/C 查表实现 `solve_footprint(pkg: PackageDimsIR) -> FootprintGeom`。
   - 支持 `LQFP`、`QFN`、`SOIC`、`DFN`、`HTSSOP`（预留 `BGA` 网格接口）。
   - 生成：外围全部焊盘（严格 JEDEC 逆时针编号，Pin 1 在左上）、散热焊盘（若有）、**自动避让焊盘 ≥ 0.20 mm 的顶层丝印框**、Pin 1 圆形/三角极性标、IPC Courtyard 占位框。
   - 返回的 `FootprintGeom.calc_trace` 必须记录完整的 $Z_{\max}, G_{\min}, X_{\max}, C_L, C_S, C_W, F, P$ 中间计算数值，供 HTML 报告展示！
2. 实现 `src/pinseal/solvers/stencil_thermal.py`：
   - 严格按 **4.3 节** 实现 `solve_thermal_pad_stencil(epad_x_mm, epad_y_mm, stencil_thickness_mm=0.12, target_coverage=0.60) -> tuple[list[StencilAperture], dict]`。
   - 实现 `solve_thermal_vias(epad_x_mm, epad_y_mm, drill_mm=0.30, pad_mm=0.60, pitch_mm=1.10) -> list[ThermalViaGeom]`。
3. 实现 `src/pinseal/solvers/symbol_partition.py`：
   - 实现 `build_symbol_layout(pin_table: PinTableIR, max_pins_per_unit: int = 36) -> SymbolGeom`。
   - 当引脚数 ≤ 36 时：单 Unit，智能分区排布（顶部 `POWER_IN/OUT`、底部 `GND`、左侧 `INPUT/CLOCK/BOOT`、右侧 `OUTPUT/BIDIR/ANALOG`）。
   - 当引脚数 > 36（如 48/56/64/100 脚）时：自动拆分为多个语义 Unit（`Unit 1: Power & System`、`Unit 2: Port A / Comm`、`Unit 3: Port B / IO`...），每个引脚坐标严格对齐 10-unit 网格，绝不重叠、绝不漏脚。
4. 实现 `src/pinseal/verifier/truth_adapters.py` 与 `src/pinseal/verifier/cross_check.py`：
   - 完整实现 **V1~V5 校验 + 三级分级熔断 + `--resolve` 人工裁决放行**：
     - **L1 硬熔断（`ERROR`，禁止落盘 `.eprj3`，不支持 `--resolve` 放行）**：
       - `V1_PIN_COUNT_MISMATCH`（总数不符）
       - `V2_PIN_MISSING_OR_DUPLICATE`（缺脚或重脚）
       - `V3_POWER_OR_TRUTH_CONFLICT`（电源/地脚极性冲突，或与原厂真值 XML/JSON 冲突）
       - `V4_PACKAGE_DIM_INCONSISTENT`（物理尺寸自相矛盾，或 EPAD 与外围焊盘间隙 < 0.20mm）
       - `V5_IPC_PROCESS_VIOLATION`（相邻焊盘间隙 < 0.10mm；或钢网面积比 < 0.66 / 宽高比 < 1.50 / 覆盖率不在 `[0.50, 0.80]`）
     - **L2 软熔断（`REVIEW_REQUIRED`，默认暂停返回 Exit Code `3`，支持传入 `--resolve adjudications.json` 人工签字裁决后放行）**：
       - `V3_IO_NAME_DIFF`（非电源普通 IO 引脚在异构双通道间存在拼写/别名差异）
     - **L3 提示（`WARNING`，不阻断）**：
       - 仅复用功能顺序差异、阻焊桥在 `0.10–0.15 mm` 警戒区、2/4 层板散热盘中孔工艺与费用提示。
5. 编写全套单测 `tests/test_ipc7351.py`、`tests/test_stencil_thermal.py`、`tests/test_symbol_partition.py`、`tests/test_verifier.py`：
   - 用真实 `STM32G431CBT6 (LQFP-48)` 与 `ESP32-S3 (QFN-56, 7x7mm, 0.4mm pitch, 4x4mm EPAD)` 手算真值断言焊盘坐标与尺寸误差 **< 0.02 mm**！
   - 构造全部 3 类埋雷反例，断言 `report.halted is True` 且错误码精准命中！

#### 本阶段自动化验收命令
```powershell
python -m pytest tests/test_ipc7351.py tests/test_stencil_thermal.py tests/test_symbol_partition.py tests/test_verifier.py -v
```

#### 强模型（我）审查门禁 Checklist
- [ ] **重点查坐标系与引脚顺序**：用纸面手算核对 LQFP-48 与 QFN-56 的 Pin 1、Pin 12、Pin 13、Pin 24、Pin 25、Pin 36、Pin 37、Pin 48 坐标方向是否严格逆时针且对称无偏移！
- [ ] **重点查 0.4 mm pitch QFN 阻焊桥**：确认 `ESP32-S3` QFN-56 算出 `pad_width ≈ 0.20~0.24 mm`，相邻焊盘间隙 `≥ 0.16 mm`，绝不连锡！
- [ ] **重点查钢网数学**：确认 `4.0×4.0 mm` EPAD 的 `3×3` 分块开窗总面积覆盖率在 `55%–68%`、筋宽 ≥ `0.25 mm`、面积比 ≥ `0.66`！
- [ ] **重点查符号拆分守恒**：断言 `sum(len(u.pins) for u in symbol.units) == len(pin_table.pins)` 且集合完全一致！
- [ ] **Git Commit**：`feat(core): implement IPC-7351B/7525 solvers, symbol partitioner, and zero-fault verifier`

---

### Phase 3：嘉立创 EDA 4.1.140 原生格式发射器、规则注入与真机 CLI 校验闭环（预计 1.5–2 天）

> **⚠️ 本阶段是全项目最核心的工程分水岭！必须用本机真实的 `lceda-pro format validate` 做硬门禁，绝不允许凭空臆造文件格式！**

#### 本阶段目标与严格边界
- **只做**：实现 `src/pinseal/eda/` 全部模块，能够从 `ChipSpecIR + FootprintGeom + SymbolGeom` 输出完整的 `.eprj3` 工程目录（含 `.esym` / `.efoo` / `DEVICE` 嵌入 + 规则注入），并 **100% 通过 `lceda-pro format validate` 且能在本机嘉立创 EDA 专业版中正常打开与跑 DRC**。
- **严禁**：本阶段先不接 LLM 和 PDF（全部用 Phase 2 的确定性测试夹具驱动，确保底层 100% 稳健）。

#### 弱模型执行清单（步步到位）
1. **先查询后编码（防格式漂移）**：弱模型写 `emitter_*.py` 前，先运行一条探针脚本把本机 `lceda-pro doc format --class-name <Type>` 的关键类型（`TMSymbol`, `TSchPin`, `TSchAttr`, `TMFootprint`, `TPcbPad`, `TPcbFill`, `TPcbPoly`, `TPcbVia`, `TPcbRegion`, `TRuleWire`, `TRuleSelectorWire`, `TMDevice`）保存到 `docs/lceda_4.1.140_schemas/` 备查。
2. 实现 `src/pinseal/eda/units.py` 与 `record_writer.py`：
   - 精确封装 `mm_to_mil(mm)`（用于 `FOOTPRINT`/`PCB` 图元及 `.epcb2` 盘上 `TRuleContext` `unit:"mil"` 规则值，**严禁再除以 10**）、`mm_to_sch_canvas(mm)`（`1 unit = 10 mil`）、`new_hex16()`、`new_hex32()`。
   - `RecordStreamWriter` 强制保证：纯 `\n` 换行、除最后一行外每行尾带 `|`、`ticket` 单调递增、`DOCHEAD` 无 `id`、`DEVICE/CONFIG/SCH` 不输出 `CANVAS`。
3. 实现 `emitter_symbol.py`、`emitter_footprint.py`、`emitter_device.py`：
   - `emitter_footprint.py` 必须严格遵守 **2.2 节第 4/5/6 条**：
     - `groupId: 0`（数字 0）
     - SMD 焊盘 `hole: {"holeType":"ROUND","width":0,"height":0}`，`layerId: 1`
     - QFN 散热主焊盘关闭自动助焊膏（或负扩展），并在 **`layerId: 7`（`TOP_PASTE_MASK`）** 输出 `FILL` 嵌套数组矩形 `[["R", x, y, w, h, 0, 0]]`（注意 `(x, y)` 为 min-x / max-y 左上角！）
     - 在散热盘内输出 `VIA` 散热过孔阵（`layerId` 不在 VIA 字段中，VIA 需含 `holeDiameter` 和 `viaDiameter`，`viaType: "NORMAL"`）
     - 丝印在 `layerId: 3`、Courtyard 在 `layerId: 48`（使用折线 `POLY` `[x0,y0,"L",...]`）
4. 实现 `rule_injector.py`（严格按三档分类诚实落地，直接复用 Phase 0.5 探针验证通过的记录模板）：
   - **Tier 1（原生 DRC 硬执行）**：
     - **差分对规则** → `.ecfg`（SCH 域）写 `DIFFERENTIAL_PAIR` + `.epcb2` 写 `NET`（标记 `differentialName`）+ `RULE`（`id: ["RULE","DIFFER_ENTAIL","<name>"]`，`unit: "mil"`，盘上 `1 unit = 1 mil`）+ `RULE_SELECTOR`
     - **大电流电源线宽规则** → `RULE`（`id: ["RULE","TRACK","<name>"]`）+ `RULE_SELECTOR`
     - **RF / 晶振禁布区** → `REGION`（`regionType: "PROHIBIT"`, `prohibitType: ["COPPER","TRACK","VIA"]`, **`width > 0`**, 嵌套 `path`）
   - **Tier 2（物理几何实体直写）**：Layer 7 `TOP_PASTE_MASK` 分块钢网 `FILL`、`TPcbVia` 散热过孔阵（按 2/4/6 层工艺策略生成）。
   - **Tier 3（结构化元属性落盘 + `verify` 补充审计，明确声明非原生 DRC）**：去耦电容距离与 Strapping 约束写入元件 `DEVICE` 扩展属性 + 原理图注释 `TEXT` + 生成配套规则清单 `rules_manifest.json` 供 `verify` 执行坐标/网表审计。
5. 实现 `project_builder.py`：
   - 生成完整的 `<project_name>/` 目录：`<name>.eprj3` 索引 JSON、`sch/Schematic1/P1.esch2`（放置生成的复杂芯片符号 + 关键去耦/差分/Strapping 示范标注）、`sch/Schematic1/Schematic1.ecfg`、`sch/Schematic1/Schematic1.evar`、`pcb/PCB1.epcb2`（放置生成的封装 + 完整板框 + 散热过孔 + 注入的规则与 Keepout 区域）。
6. 扩展 `src/pinseal/eda/lceda_cli.py`：
   - 实现 `validate_format(file_path: Path) -> FormatValidateResult`：调用 `lceda-pro format validate --file <posix_path>`，**同时解析顶层 `ok` 与嵌套 `value.ok` / `value.summary` / `value.problems`**。
   - 实现 `run_headless_drc(eprj3_path: Path, apply_rules_js: Path | None = None) -> DrcResult`：通过 `lceda-pro open --path <eprj3> --headless true` → `invoke` 调 `eda.pcb_Drc.check()`（及可选规则写入）→ **`finally` 块强制 `session close --session <id> --destroy`**（绝不遗留僵尸窗口！）。
7. 编写集成测试 `tests/test_eda_emitter.py` & `tests/test_lceda_cli_validate.py`：生成 STM32G431 与 ESP32-S3 的 `.eprj3` 工程，并断言 `P1.esch2` 与 `PCB1.epcb2` 均以 **`value.ok == True`（0 ERROR）通过 `lceda-pro format validate`**！

#### 本阶段自动化验收命令
```powershell
python -m pytest tests/test_eda_emitter.py tests/test_lceda_cli_validate.py -v
```

#### 强模型（我）审查门禁 Checklist
- [ ] **最高优先级真机核验**：检查 `lceda-pro format validate` 的真实输出 JSON，确认 `.esch2` 与 `.epcb2` 均为 **`value.ok: true` 且 `errors == 0`**！
- [ ] **人工在嘉立创 EDA GUI 打开一次生成的 `.eprj3`**：肉眼确认 QFN-56 焊盘方向、Pin 1 标识、Layer 7 分块钢网窗口、散热过孔、Keepout 区域、多 Unit 符号完全正确且不乱码/不偏移！
- [ ] 检查 `TRuleContext` 盘上数值是否按 Phase 0.5 真机 DRC 终审口径写为 **`1 unit = 1 mil`**（`unit: "mil"`，不除以 10），且 `getCurrentRuleConfiguration()` 逐值读回零偏差！
- [ ] 检查 `lceda_cli.py` 是否在异常路径下也一定关闭了 CLI session（`--destroy`）？
- [ ] **Git Commit**：`feat(eda): emit EasyEDA Pro 4.1.140 native .eprj3/symbol/footprint/rules and pass CLI format validate`

---

### Phase 4：PDF 定向定位 + 双通道 LLM 提取引擎 + 完整端到端 CLI（预计 1.5 天）

> **里程碑节点提示**：本阶段完成后（建议在 `2027-01-10` 前完成），你已经可以直接用真实原厂 PDF 跑通 Case 1 & Case 2 并在嘉立创 EDA 打开验货，**立刻可以录制 ≥60 秒实机操作视频投稿配套活动《拥抱 AI，邀友同行》（`2027-01-15` 截止）先锁定 ¥100–¥150 京东 E 卡！**

#### 本阶段目标与严格边界
- **只做**：实现 `src/pinseal/ingest/`（PDF 定位器、OpenAI 兼容多厂商 LLM 客户端、双通道引脚/封装/规则提取）与端到端命令行 `pinseal build` / `pinseal verify`。
- **严禁**：严禁在代码或日志里硬编码任何 API Key（统一从环境变量 `PINSEAL_API_KEY` / `PINSEAL_BASE_URL` / `PINSEAL_MODEL` 读取）。

#### 弱模型执行清单（步步到位）
1. 实现 `src/pinseal/ingest/pdf_locator.py`（纯 PyMuPDF，零 Token 消耗）：
   - 扫描整份 PDF 每页文本，用打分正则定位 Top-K 关键页：
     - `pinout_pages`（命中 `Pin description`, `Pin definitions`, `Pinout`, `Alternate function`, `LQFP`/`QFN` 表格特征）
     - `package_pages`（命中 `Package information`, `Mechanical data`, `Dimensions`, `Land pattern`, `Exposed pad`, 含 `MIN/NOM/MAX` 表头）
     - `rule_pages`（命中 `Layout guidelines`, `Decoupling`, `Power supply scheme`, `Differential`, `Strapping`, `Thermal pad`, `Keep-out`）
   - 输出选中页的纯文本、PyMuPDF `find_tables()` 提取的结构化表格、以及关键机械图/引脚图页的 250–300 DPI PNG 图片（保存到临时工作目录）。
2. 实现 `src/pinseal/ingest/llm_client.py`：
   - 统一封装 OpenAI-compatible `chat.completions.create`，支持文本 + 多模态（base64 image）调用、JSON Schema 严格约束输出、失败指数退避重试（最多 3 次）、以及完整记录 `model_name`, `prompt_tokens`, `completion_tokens`, `elapsed_ms`。
3. 实现 `extract_pins.py`、`extract_package.py`、`extract_rules.py`：
   - **通道 A（LLM 结构化抽取）**：喂入定位出的表格文本，要求严格输出符合 `PinTableIR` / `PackageDimsIR` / `DesignRulesIR` 的 JSON，并强制附带 `evidence_page` 和 `evidence_quote`。
   - **通道 B（真异构独立复核，避免同模型自证幻觉与 VLM 误杀）**：
     - 优先使用 **① 原厂真值 XML/JSON**（如 Case 1 CubeMX XML）；
     - 其次使用 **② 纯确定性 PyMuPDF `find_tables()` + 正则规则抽取器**（零 LLM 参与，与通道 A 完全异构，核对引脚号、总数与主名）；
     - 若启用视觉模型（VLM）复核引脚图 PNG，仅执行**粗粒度结构校验**（总脚数、四边分布、Pin 1 角位、电源/地脚号），避免 90° 小字 OCR 误读触发 L1 硬熔断；普通 IO 拼写差异归为 L2 `REVIEW_REQUIRED` 交 `--resolve` 人工签字裁决。
   - 显式记录 `channel_b_mode: "ground_truth" | "deterministic_table" | "cross_model" | "vlm_coarse"`。
4. 完善 `src/pinseal/cli.py` 完整子命令：
   - `pinseal doctor`（环境体检）
   - `pinseal build --pdf <datasheet.pdf> --chip <name> --package <pkg> --out <dir> [--truth <truth.json>] [--resolve <adjudications.json>] [--layers 4] [--density B] [--dry-run]`
   - `pinseal build-from-ir --ir <chip_spec.json> --out <dir> [--resolve <adjudications.json>] [--layers 4]`（**离线零费用复现模式**）
   - `pinseal verify --eprj3 <dir> [--rules <rules_manifest.json>]`（执行 `lceda-pro format validate` + Tier 3 去耦距离/Strapping 补充审计）
   - **明确退出码契约**：`0` = 全部通过并生成 `.eprj3`；`2` = L1 硬熔断（禁止写入 `.eprj3`）；`3` = L2 待人工裁决（导出 `pending_review.json`，待 `--resolve` 签字后放行）。
5. 编写 `tests/test_pdf_locator.py`（用 PyMuPDF 动态生成的轻量模拟 Datasheet PDF 做 CI 单测，不依赖外部网络）。

#### 本阶段自动化验收命令
```powershell
python -m pytest tests/test_pdf_locator.py -v
# 离线夹具端到端回归（无需 API Key）
python -m pinseal build-from-ir --ir cases/case01_stm32g431_lqfp48/spec_ir.json --out tmp/out_case01
```

#### 强模型（我）审查门禁 Checklist
- [ ] 检查 `pdf_locator.py` 对 100+ 页真实 ST/Espressif/TI PDF 是否准确抓出关键页，且总送入 LLM 的字符数控制在合理预算内（不把整本 200 页 PDF 傻傻塞进 Prompt）？
- [ ] 检查双通道提取是否真正独立（通道 B 不能看到通道 A 的答案，否则会“自证幻觉”）？
- [ ] 检查 `build` 熔断时 Exit Code 是否严格为 `2` 且目标目录未产生脏 `.eprj3` 文件？
- [ ] **Git Commit**：`feat(ingest): add PyMuPDF page locator, dual-channel LLM extractor, and end-to-end CLI`

---

### Phase 5：单文件交互式 HTML 审查看板 + 4 大公开测试案例 + 标准 `SKILL.md`（预计 1.5 天）

#### 本阶段目标与严格边界
- **只做**：打造最抓评委眼球的视觉与交互体验（单文件 SVG/HTML 审查报告）、固化 ≥4 个可一键复现的完整测试案例、并按 Agent 生态规范写好 `skill/SKILL.md` 与参考文档。

#### 弱模型执行清单（步步到位）
1. 实现 `src/pinseal/report/svg_render.py`：
   - 纯 Python 生成**高精度分层封装 SVG**（支持勾选图层：顶层焊盘红、阻焊绿、**分块钢网青色网格**、散热过孔金、丝印黄、Courtyard 灰虚线，附带 Pin 1 标示与 $Z_{\max}/G_{\min}/X_{\max}$ 尺寸标尺线！）。
   - 纯 Python 生成**多 Unit 原理图符号 SVG**（支持 Tab 切换 Unit 1 / Unit 2 / ...）。
2. 实现 `src/pinseal/report/html_builder.py` 与 `templates/audit_report.html.j2`：
   - 产出**单文件零外链 `audit_report.html`**（不依赖 CDN，断网也能完美打开！），包含 5 个面板：
     1. **顶部总览卡片**：芯片型号、封装、引脚数、熔断状态绿/红徽章、`lceda-pro format validate` 徽章、DRC 结果；
     2. **交互式封装 & 符号检视器**：内嵌分层 SVG + 图层复选开关 + 缩放平移；
     3. **双通道引脚核对表**：搜索/筛选（全部 / 仅看冲突 / 仅看电源脚），逐脚展示通道 A、通道 B、真值对比、PDF 页码溯源；
     4. **IPC-7351B & IPC-7525 确定性计算单**：完整列出输入公差、$Z_{\max}/G_{\min}/X_{\max}$、相邻焊盘间隙、钢网覆盖率/面积比/宽高比；
     5. **已注入 `.eprj3` 的原厂设计规则清单**：去耦/差分/线宽/热过孔/Keepout/Strapping 逐条对照 PDF 原文引证。
3. 完整固化 `cases/` 下 4 个可复现测试案例：
   - `case01_stm32g431_lqfp48`（正例 1：48 脚 MCU + CubeMX 真值对比 100% 通过）
   - `case02_esp32s3_qfn56`（正例 2：0.4mm 细间距 QFN-56 + 4×4mm 散热盘 3×3 分块钢网 + RF Keepout）
   - `case03_bq25895_wqfn24`（正例 3：PMIC 电源管理芯片 + 大电流 TRACK + 热过孔与去耦规则）
   - `case04_fault_injection`（反例组：3 种埋雷故障，全部预期 `Exit Code == 2` + `halted == True` + 精准报错码）
   - 每个案例目录均含：`spec_ir.json`（离线可复现输入）、`expected.json`（量化断言预期）、`run.ps1` / `run.sh`（一键运行命令）与 `README.md`。
4. 编写 `skill/SKILL.md` 及 `skill/references/` 3 份参考手册：
   - 定义清晰触发词、6 步 SOP、硬熔断护卫规则（`halted == True` 严禁绕过直接写 `.eprj3`）、真机 CLI 验收步骤与安全回滚规范。
5. 编写端到端回归测试 `tests/test_end_to_end_cases.py`，一键跑遍 Case 1~4 并校验全部 `expected.json` 断言与 HTML 报告产出！

#### 本阶段自动化验收命令
```powershell
python -m pytest tests/test_end_to_end_cases.py -v
```

#### 强模型（我）审查门禁 Checklist
- [ ] 在浏览器实开 Case 1、Case 2、Case 4 的 `audit_report.html`：确认无 JS 报错、SVG 封装各层坐标比例真实不畸变、分块钢网清晰可见、Case 4 红牌熔断一目了然！
- [ ] 检查 4 个案例是否全部做到**无外部网络也能一键复现**，且预期断言全部是硬核量化指标（引脚准确率、焊盘误差、面积比、format validate 0 错）！
- [ ] 检查 `skill/SKILL.md` 是否精炼、防幻觉守卫规则完整，且能被主流 AI 编程工具直接加载执行！
- [ ] **Git Commit**：`feat(report,cases,skill): add interactive SVG/HTML audit dashboard, 4 runnable cases, and Agent SKILL.md`

---

### Phase 6：多厂商大模型横向实测矩阵、文档终稿与赛事打包交付（预计 1–1.5 天）

#### 本阶段目标与严格边界
- **只做**：完成赛事**关键加分项（多模型横向实测）**，补齐 `README.md`、`ACCEPTANCE.md`、CI 流水线、以及演示视频脚本与实机录制检查。

#### 弱模型执行清单（步步到位）
1. 实现 `benchmarks/run_matrix.py`：
   - 读取 `benchmarks/models.yaml`（本地配置，已加入 `.gitignore`；仓库只提交 `models.example.yaml`），用**完全相同的代码版本 + 相同的 4 组测试案例（含真实 PDF 提取与故障拦截）**，依次评测 **≥3 家不同厂商模型**（推荐组合：如 `DeepSeek` + `Qwen` + `GLM` / `Gemini` / `Claude`）。
   - 自动产出 `benchmarks/results/matrix_summary.md` 与原始运行日志（脱敏，绝不含 API Key！），对比指标：
     - 引脚提取准确率（vs 真值）
     - 机械尺寸提取误差（mm）
     - 规则提取召回率
     - 反例熔断拦截率（应全部 100%）
     - `lceda-pro format validate` 一次通过率
     - 平均耗时与 Token 消耗
     - **坦诚记录弱模型/某厂商的真实失败案例与根因**（评委极度看重真实性，参考竞品高分经验！）。
2. 编写完整中文 `README.md`：
   - 顶部显著位置保留统一话题 `#嘉立创EDA AI生态热身赛`；
   - 包含项目定位、架构图、与官方工具对比、环境安装、一键复现 4 大案例的完整命令、多模型实测矩阵、演示视频链接、已知局限性与 Roadmap。
3. 编写 `ACCEPTANCE.md`（目标验收表）：
   - 逐项列出验收目标、量化指标、复现命令、实测结果与证据文件路径（全部基于真实跑出的结果填写，严禁编造！）。
4. 添加 `.github/workflows/ci.yml`：每次 Push 自动跑 `ruff check` + `pytest`（离线测试集全绿）。

#### 本阶段自动化验收命令
```powershell
python -m pytest -v
python benchmarks/run_matrix.py --config benchmarks/models.yaml --out benchmarks/results/
```

#### 强模型（我）审查门禁 Checklist
- [ ] 核查全仓是否含 `#嘉立创EDA AI生态热身赛`（`README.md` + 视频简介）？
- [ ] 核查全仓是否存在泄露的 API Key、隐私路径或未脱敏日志？
- [ ] 逐项核对 `ACCEPTANCE.md` 与真实运行输出是否 100% 一致（无虚标、无造假）？
- [ ] 核查 Git Commit 历史是否真实、连续、分阶段推进，且无大文件垃圾？
- [ ] **Git Commit**：`feat(benchmarks,docs): add multi-model benchmark matrix, ACCEPTANCE.md, README, and CI`

---

## 六、硬性量化验收门槛、范围分级与砍单预案

### 6.1 `ACCEPTANCE.md` 硬性量化验收门槛表（绝不空谈指标名）

| 验收维度 | 量化 Pass 门槛 | 验证方式 |
|---|---|---|
| **真值对标引脚准确率**（Case 1 STM32G431 vs CubeMX XML） | **`100%`**（48/48 编号与主名零差错） | `pytest` + `build-from-ir` / 真实 PDF 对比 |
| **IPC-7351B 焊盘尺寸与中心距误差** | **`≤ 0.02 mm`**（对比手工标准计算值） | `tests/test_ipc7351.py` |
| **IPC-7525 分块钢网工艺达标** | 覆盖率 **`50%–75%`**，面积比 **`≥ 0.66`**，宽高比 **`≥ 1.50`**，筋宽 **`≥ 0.25 mm`** | `tests/test_stencil_thermal.py` |
| **反例套件（Case 4）L1 硬熔断拦截率** | **`100%`**（3/3 返回 Exit Code `2` 且不生成 `.eprj3`） | `tests/test_end_to_end_cases.py` |
| **L2 软熔断与人工裁决闭环** | 注入单脚 IO 拼写差异返回 Exit Code `3`；传入 `--resolve` 后返回 `0` 并落盘 | `tests/test_verifier.py` |
| **`lceda-pro format validate` 一次通过率（正例）** | **`100%`**（`.esch2` & `.epcb2` 均为 `value.ok == true`、`0 Error`） | `tests/test_lceda_cli_validate.py` |
| **规则落地诚实覆盖** | Tier 1（差分/线宽/Keepout）在 GUI 规则面板与 DRC 中实测生效；Tier 3 在 `verify` 报告明确标为扩展审计 | Phase 0.5 & Phase 3 真机截图 + 日志 |
| **单芯片端到端耗时** | 离线 IR 模式 **`≤ 5 s`**；真实 PDF + LLM 模式 **`≤ 120 s`** | CLI 计时日志 |
| **单芯片 PDF 输入 Token 预算** | 经 `pdf_locator` 定向裁剪后 **`≤ 30,000` input tokens / 芯片**（估算单次成本 **`≤ ¥0.5`**） | `llm_client.py` 实测统计 |

### 6.2 工期缓冲评估与 P0 / P1 / P2 范围分级（含砍单预案）

> **现实工期评估**：虽然纯代码估算约 9 个理想工作日，但计入**弱模型纠偏往返、真实 PDF 奇葩表格适配、嘉立创 GUI 联调与演示视频录剪（约 2×–3× 缓冲）**，实际需约 **20–25 个有效研发日**。距配套活动（`01/15`，18 天）紧迫，距主赛（`02/12`，46 天）充裕但必须设止损闸门。

| 优先级 | 包含范围 | 是否可砍 |
|---|---|---|
| **P0 · 保底完赛红线** | Phase 0 + **Phase 0.5 探针** + Phase 1/2/3/4 核心链路 + **3 个案例**（STM32 LQFP-48 + ESP32-S3 QFN-56 + 埋雷反例组）+ `lceda-pro format validate` 0 Error + 1 家主力模型实测 + 中文 `README` / `ACCEPTANCE.md` + `SKILL.md` + 演示视频 | **绝对不可砍** |
| **P1 · 冲奖主力项** | 交互式分层 SVG/HTML 看板 + **≥3 家厂商大模型横向对比矩阵** + 真机 Headless `eda.pcb_Drc.check()` 自动验证 | 优先保住，时间紧张时可先降级实现 |
| **P2 · 锦上添花项** | Case 3（BQ25895 PMIC 电源芯片）+ HTML 前端缩放拖拽交互动画 + PyInstaller 单文件打包 | **可随时裁剪** |

**两个强制砍单决策检查日**：
- **检查日 1（`2027-01-10`）**：若 Phase 0.5~Phase 4 尚未跑通 Case 1/2，**立即砍掉 P2（Case 3 与复杂 HTML 交互，改静态 SVG + 简版 HTML）**，全力保 `01/15` 前录制 ≥60 秒实机视频投稿配套活动。
- **检查日 2（`2027-01-28`）**：若主赛前两周尚未进入 Phase 6，**立即锁定 3 个案例 + 2 家模型实测 + 完整 `ACCEPTANCE.md`**，留足 10 天专攻真机稳定性与高质感主赛演示视频。

### 6.3 时间排期节奏建议

| 时间窗 | 目标阶段 | 产出里程碑 |
|---|---|---|
| **12/28 – 12/30** | Phase 0 + **Phase 0.5（探针）** | 完成建仓、CLI 探测，**半天内用真机验证 `.eprj3` / Layer 7 钢网 / `DIFFER_ENTAIL` / `REGION` 过校验并在 GUI 实开！** |
| **12/31 – 01/05** | Phase 1 + Phase 2 + Phase 3 | 完成 IR、IPC-7351B/7525（含 2/4/6 层塞孔策略）、三级熔断引擎与原生 `.eprj3` 发射器 |
| **01/06 – 01/11** | Phase 4（MVP 达标） | 跑通真实原厂 PDF（STM32G431 + ESP32-S3）端到端建库与真机验货 |
| **01/12 – 01/14** | **配套活动冲刺** | 用 Case 1/2 录制 ≥60 秒真实全流程视频，带 `#嘉立创EDA AI生态热身赛` 投稿《拥抱 AI，邀友同行》（`01/15` 截止） |
| **01/16 – 02/03** | Phase 5 + Phase 6 | 补齐静态/交互 HTML 看板、Case 3（视检查日 2 决定）、`SKILL.md` 与 ≥3 家厂商多模型横向矩阵 |
| **02/04 – 02/12** | 终审与主赛提交 | 录制主赛 5–8 分钟完整精讲视频（含正例、L1/L2 熔断对比、嘉立创真机验证、多模型实测与诚实局限性），提交主赛！ |

---

## 七、双模型协同记忆协议（弱模型直读执行 & 强模型阶段审查）

本项目使用工作区根目录的 **`PROJECT_STATE.md`** 作为弱模型与强模型之间的唯一状态机与同步记忆枢纽。你无需每次手动复制长提示词，直接把本方案与 `PROJECT_STATE.md` 交给模型即可自动闭环。

### 7.1 状态机流转规则（强制执行）

```text
[READY_FOR_WEAK_MODEL] ──(弱模型只干当前 Phase + 跑验收 + 写回报)──▶ [WAITING_STRONG_REVIEW]
                                                                            │
                                              ┌────(强模型查出跑偏/Bug)──────┤
                                              ▼                             │(强模型核验全绿)
                                       [FIX_REQUIRED]                       ▼
                                  (弱模型按纠偏单修复再自测)         [APPROVED → 解锁下一 Phase]
                                              │                     (同步踩坑记忆 + git commit)
                                              └──────────────────▶ [READY_FOR_WEAK_MODEL (Phase+1)]
```

### 7.2 弱模型（执行者）硬性纪律

每次启动时自动执行以下 5 步，不得跳过：
1. **读状态锁**：打开 `PROJECT_STATE.md`，确认 `current_phase`、`status` 以及“已锁定决策 / 踩坑记忆”。
   - 若 `status == WAITING_STRONG_REVIEW`：立即停止并提示用户“当前阶段正在等待强模型审查，未解锁下一阶段”。
   - 若 `status == FIX_REQUIRED`：只修复 `PROJECT_STATE.md` 中强模型列出的纠偏清单。
   - 若 `status == READY_FOR_WEAK_MODEL`：只实现本方案中对应 `current_phase` 的文件与功能，严禁越界触碰其他 Phase。
2. **守格式红线**：严格遵守本方案 **2.2 节** 全部嘉立创 EDA 4.1.140 红线（三套单位体系、`groupId` 类型、SMD `hole`、Layer 7 钢网 `FILL`、`DIFFER_ENTAIL` 拼写、行尾 `|` 与 LF 换行）。
3. **跑真实验收**：实际运行当前 Phase 的自动化验收命令，严禁编造测试输出或跳过失败用例。
4. **同步回写 `PROJECT_STATE.md`**：在对应阶段区块填写真实变更文件、验收命令原始结果、未决问题或新发现的坑，并将 `status` 改为 `WAITING_STRONG_REVIEW`。
5. **收手停机**：汇报“Phase X 已完成自测并更新 `PROJECT_STATE.md`，请交给强模型审查”。

### 7.3 强模型（审查者）每次检查的标准动作

当你切回强模型并说“检查当前阶段”时，强模型自动执行：
1. 读取 `PROJECT_STATE.md` 与实际改动文件（不轻信弱模型口头汇报，亲自核对源码并复跑验收命令）。
2. 对照本方案该 Phase 的 **【强模型审查门禁 Checklist】** 逐条审计架构是否跑偏、数学/单位/格式是否暗藏 Bug。
3. **若发现问题**：直接定位根因，可选就地修复关键偏差或在 `PROJECT_STATE.md` 写入精确纠偏清单、把 `status` 设为 `FIX_REQUIRED`，同时将本次踩坑沉淀到“踩坑记忆区”，防止弱模型后续再犯。
4. **若全部通过**：更新 `PROJECT_STATE.md` 进度表为 `DONE`，沉淀本阶段已验证事实与接口快照，将 `current_phase` 推进到下一阶段并置为 `READY_FOR_WEAK_MODEL`，给出可执行的规范 `git commit`（或直接完成提交）。

---

## 八、官方赛事立项申报归档信息（2026-12-28 定稿）

> 以下内容为嘉立创 EDA《AI 驱动硬件开发工具生态热身赛》官方报名立项表对应归档，后续撰写 `README.md`、`ACCEPTANCE.md` 与录制演示视频时，须与本节承诺的边界、三档规则声明及验收案例保持 100% 一致，绝不虚标或违背立项范围。

- **参赛赛道**：`AI Agent 赛道（Agent / Skill / Workflow）`
- **立项项目名称（≤30 字符合规版，28 字符）**：`PinSeal 芯印：芯片手册零容错建库与规则Agent`
- **计划接入的全球模型厂商（按实测可用性增减，最终以提交作品验证记录为准）**：
  1. `DeepSeek（深度求索）`
  2. `阿里云通义千问（Qwen）`
  3. `智谱 AI（GLM）`
  4. `Google（Gemini）`
  5. `火山方舟（豆包）`
- **项目目标简述（立项原文归档）**：

```text
1. 场景与痛点：
面向嵌入式与硬件工程师的“新芯片/高引脚数复杂芯片建库与设计约束落地”环节（如 48–100 脚 MCU、0.4mm 细间距带底部散热焊盘 QFN、功率 PMIC）。工程师人工翻阅上百页英文 Datasheet 抄录引脚定义与复用表、按 IPC 标准计算封装焊盘公差、设计 QFN 散热盘分块钢网与盘中孔，再把手册里的差分阻抗、大电流线宽、禁布区、去耦与 Strapping 约束逐条转入 EDA，不仅耗时数小时，而且抄错 1 个引脚或算错阻焊桥/钢网开窗就会直接导致整版打样报废。

2. 核心功能（及与已有 AI 建库工具的差异点）：
区别于编辑器内单次 LLM 识图画符号/封装的插件（如官方 eext-ai-library-builder 仅做基础图形生成，缺乏防幻觉拦截、公差/钢网求解与工程规则写入），PinSeal 采用“LLM 非结构化提取 + 纯 Python 确定性工程内核 + 真机 CLI 校验”架构，重点实现 5 项差异化能力：
(1) PyMuPDF 定向页定位：零 Token 消耗自动定位引脚表、机械尺寸图与布局约束页，严格控制单芯片 Token 预算（≤30k input tokens）；
(2) 异构双通道交叉核验与三级分级熔断：LLM 结构化抽取与确定性表格解析/原厂真值（如 STM32 CubeMX XML）交叉比对。缺脚/重脚、电源极性或真值冲突、阻焊桥 <0.10mm、钢网面积比 <0.66 触发 L1 硬熔断（Exit Code 2，禁止落盘）；普通 IO 拼写差异触发 L2 软熔断（Exit Code 3，支持人工签字裁决文件 --resolve 后放行），兼顾零容错与正例不误杀；
(3) 纯 Python 确定性 IPC-7351B/7525 求解器：按 RSS 公差方程求解 Zmax/Gmin/Xmax 与引脚坐标（误差 ≤0.02mm）；自动求解 QFN 散热盘分块钢网（覆盖率 50%–75%、面积比 ≥0.66、宽高比 ≥1.50），并结合嘉立创 2/4/6 层板工艺政策区分免费/收费盘中孔与漏锡警示；
(4) 百脚级芯片语义自动拆 Unit 符号排布（按 Power/System、GPIO Bank、模拟/高速分组，对齐 10-mil 网格）；
(5) 芯片手册设计规则三档诚实落地：Tier 1（差分对 DIFFER_ENTAIL、大电流线宽 TRACK、RF/晶振禁布区 REGION PROHIBIT、孔径 RADIUS）直接写入 .epcb2 原生 DRC 规则；Tier 2（Layer 7 分块钢网与散热过孔阵）物理实体直写；Tier 3（原生 DRC 不支持的去耦距离与 Strapping 约束）写入器件元属性并由工具自带 verify 命令做坐标/网表补充审计。

3. EDA 接入方案：
深度接入嘉立创 EDA 专业版离线文件夹工程（.eprj3 / .esch2 / .epcb2）与官方 lceda-pro CLI（目标基线 v4.1.140+）：
(1) 原生发射符合 4.1.140 格式规范的 SYMBOL、FOOTPRINT（含 Layer 7 顶层锡膏分块 FILL）、DEVICE、RULE/RULE_SELECTOR 与 REGION 记录流；
(2) 每次生成自动调用 `lceda-pro format validate` 强校验（要求顶层 ok 与嵌套 value.ok 均为 true、0 Error）；
(3) 通过 `lceda-pro open --headless` 与 `invoke` 桥接调用 `eda.pcb_Drc` 复核规则并运行真机 DRC 检查，产出可直接在客户端打开的 .eprj3 工程。

4. 预期交付与验证：
交付形态：标准 Agent Skill（SKILL.md + 参考规范）+ 跨平台 Python CLI 工具（pinseal）+ 单文件交互式 SVG/HTML 审查看板 + 多模型横向评测脚本。
验证案例（≥3 组公开可复现，兼顾真实 PDF 实测与离线 IR 复现）：
- 正例 1：STM32G431CBT6（LQFP-48）— 对标 ST CubeMX XML 真值验收引脚 100% 零差错、多 Unit 符号与差分/线宽规则；
- 正例 2：ESP32-S3（QFN-56, 0.4mm 细间距 + 4×4mm 散热盘）— 验收阻焊桥、3×3 分块钢网 IPC-7525 达标、散热盘中孔工艺提示与 RF Keepout 规则；
- 正例 3（扩展）：BQ25895（WQFN-24 电源芯片）— 验收大电流 TRACK 与去耦/热规则审计；
- 反例组：人工埋雷套件（缺脚/重脚、双通道冲突、阻焊桥/钢网面积比违规）— 验收 L1 硬熔断 100% 拦截与 L2 人工裁决闭环。
#嘉立创EDA AI生态热身赛
```
