# PinSeal 芯印：芯片手册零容错建库与规则Agent

> **嘉立创 EDA《AI 驱动硬件开发工具生态热身赛》· AI Agent 赛道参赛作品**  
> **官方立项名称**：`PinSeal 芯印：芯片手册零容错建库与规则Agent`  
> **必填话题**：`#嘉立创EDA AI生态热身赛`

---

## 一、痛点背景

在嵌入式与硬件工程实践中，面对数十脚乃至上百脚的复杂芯片（如 `STM32G431CBT6` LQFP-48、0.4 mm 细间距带底部散热焊盘的 `ESP32-S3` QFN-56、5A 功率 PMIC `BQ25895` WQFN-24），工程师通常要翻阅上百页英文 Datasheet：

1. **引脚抄录零容错**：人工抄写几十到上百个引脚名称与复用功能耗时数小时，错 1 脚（尤其是电源/地极性）就可能导致整板打样报废；
2. **封装与钢网工艺易踩坑**：0.4 mm 细间距 QFN 阻焊桥极易低于 0.10 mm；大面积底部散热盘（EPAD）如果不做 IPC-7525 分块钢网（Windowpane）与盘中孔工艺区分（嘉立创 6 层免费树脂塞孔 vs 2/4 层防漏锡筋位排布），回流焊极易连锡或浮起；
3. **手册硬约束脱节**：原厂手册里的 90 Ω 差分阻抗、大电流线宽、RF 禁布区、去耦电容距离与 Strapping 上下拉要求，往往停留在 PDF 里而未同步进入 EDA 规则系统；
4. **单次 AI 识图存在幻觉风险**：直接让大模型一口气生成引脚与焊盘坐标，缺乏交叉核验与硬熔断机制，一旦出现漏脚、重脚或尺寸漂移，难以在落盘前自动拦截。

**PinSeal（芯印）** 采用 **「LLM 非结构化信息提取 + 100% 确定性 Python IPC 数学内核 + 三级分级熔断 + 嘉立创 EDA 4.1.140 原生 `.eprj3` 发射与真机 CLI 校验」** 架构，把 AI 严格限定在“读懂手册”环节，把所有坐标、公差、钢网、规则与格式校验交给确定性工程内核与真机 CLI 兜底。

---

## 二、系统架构

```mermaid
flowchart TD
    PDF["原厂 Datasheet PDF (+ 可选 --design-guide) / 离线 ChipSpecIR JSON"] --> LOC["Stage 1: PyMuPDF 定向页定位器<br/>零 Token 过滤目录/干扰页，识别无文字矢量机械页"]
    LOC --> CHA["Stage 2A: LLM 主通道抽取<br/>引脚表 / 封装尺寸 / 设计规则 + 设计指南三档规则"]
    LOC --> CHB["Stage 2B: 异构独立复核通道<br/>原厂真值(CubeMX XML/JSON) / 多封装表格解析 / VLM+OCR 三方对账"]
    CHA --> VER["Stage 3: V1~V5 交叉核验与三级分级熔断"]
    CHB --> VER
    VER -->|"L1 硬熔断 (Exit 2)<br/>缺重脚/电源冲突/阻焊桥<0.10mm/篡改拦截"| HALT1["禁止生成任何 .eprj3<br/>输出红牌 audit_report.html"]
    VER -->|"L2 软熔断 (Exit 3)<br/>IO 拼写差异/EPAD 缺失/规则冲突/覆盖率降级"| HALT2["导出 pending_review.json<br/>CLI --resolve 或桌面端黄屏表单签字放行"]
    HALT2 -->|"--resolve 签字"| SOLVE
    VER -->|"PASS / L3 提示 (Exit 0)"| SOLVE["Stage 4: 确定性数学内核<br/>IPC-7351B 焊盘 + IPC-7525 分块钢网 + 2/4/6L 盘中孔 + 多 Unit 符号"]
    SOLVE --> EMIT["Stage 5: 嘉立创 EDA 4.1.140+ 原生发射器<br/>.eprj3 / .esch2 / .epcb2 / .ecfg + 三档规则与溯源哈希注入"]
    EMIT --> CLI["Stage 6: 真机 lceda-pro format validate + pinseal verify<br/>0 ERROR 强校验 + Tier 3 扩展审计 + 单文件看板 / Tauri v2 桌面工作台"]
```

---

## 三、与编辑器内单次 AI 识图建库插件的差异化对比

| 维度 | 编辑器内单次 AI 识图建库（如基础识图画图插件） | PinSeal（芯印）零容错建库与规则 Agent |
|---|---|---|
| **坐标与公差计算** | 依赖 LLM 直接输出或估算图形参数，存在坐标幻觉风险 | **100% 纯 Python 确定性 IPC-7351B RSS 公差方程**，实测误差 `≤ 0.02 mm` |
| **防幻觉与熔断** | 单次生成，缺少独立通道复核与硬拦截 | **异构双通道 + 三级分级熔断**：L1 硬熔断（Exit `2` 禁落盘）、L2 软熔断（Exit `3` 支持 `--resolve` 签字放行）、L3 工艺提示 |
| **QFN 散热盘工艺** | 往往只画整块散热焊盘，缺少钢网分块与板层工艺感知 | **IPC-7525 分块钢网自动求解**（覆盖率 50%–75%、面积比 `≥ 0.66`、宽高比 `≥ 1.50`）+ **嘉立创 2/4/6 层盘中孔政策感知** |
| **百脚级符号可读性** | 引脚常按编号堆砌在单个超大框内 | **语义自动拆 Unit**（Power/System、GPIO Bank、USB/高速/模拟分组），对齐 10-mil 网格 |
| **设计规则落地** | 多停留在器件符号/封装本身 | **诚实三档规则落地**：Tier 1 原生 DRC + Tier 2 几何实体 + Tier 3 元属性与 `verify` 补充审计 |
| **可审计性与交付** | 缺少独立工程审查看板与自动化回归门禁 | **单文件零外链交互式 SVG/HTML 审查看板** + `lceda-pro format validate` 0 ERROR + Agent `SKILL.md` |

---

## 四、设计规则「诚实三档」落地策略（绝不虚标）

PinSeal 严格按照嘉立创 EDA 专业版 `v4.1.140` 真机实测边界区分三档规则，绝不把工具侧审计虚标为编辑器原生 DRC：

| 档位 | 规则类型 | 落地载体与验证方式 |
|---|---|---|
| **Tier 1 · 原生 DRC 硬执行** | 差分对（`DIFFER_ENTAIL`）、大电流/电源线宽（`TRACK`，支持 `width_only` 与未精确匹配网络 `[unmatched]` 诚实标注）、RF/晶振禁布区（`REGION PROHIBIT`）、孔径规则 | 直接写入 `.ecfg` / `.epcb2` 原生 `RULE` / `RULE_SELECTOR` / `REGION` 记录；通过 `lceda-pro format validate` 与真机 `getCurrentRuleConfiguration()` / `eda.pcb_Drc.check()` 实测生效 |
| **Tier 2 · 物理几何实体直写** | QFN 散热盘分块钢网（Layer 7 `TOP_PASTE_MASK` `FILL`）、散热过孔阵（`VIA`） | 由 IPC-7525 求解器确定性生成物理图形直写封装文档，杜绝阻焊桥/开窗比例违规 |
| **Tier 3 · 元属性 + `verify` 补充审计** | 去耦电容最大距离（如 `≤ 3.0 mm`）、Strapping 引脚上下拉约束（如 `BOOT0` 10 kΩ 下拉）、设计指南通用布局约束（`LAYOUT_GUIDELINE`：RF 50 Ω / 晶振间距 / SDIO 等长 / Touch 走线等） | 原生 DRC 尚不直接支持该语义；写入双端 `DEVICE` 扩展属性与 `SCH_PAGE` `PinSeal.Tier3.Note`，每条附带 `source_file` / `evidence_page` / `quote_sha256` 溯源，由 `pinseal verify` 做补充审计；主手册与设计指南数值冲突时严禁静默覆盖，自动触发 L2 `V3_RULE_SOURCE_CONFLICT` 人工裁决 |

---

## 五、环境安装与体检

### 环境要求
- **Python**：`>= 3.11`（本机实测 `3.14.3`，CI 覆盖 Ubuntu + Python `3.12`；Windows 便携桌面端 `pinseal-workbench.exe` 内置 PyInstaller sidecar，无需本机安装 Python）
- **嘉立创 EDA 专业版**：`v4.1.140+`（最新真机实测 `v4.1.148.7025a4ca`；可选设置环境变量 `LCEDA_PRO_EXE` 指向 `lceda-pro.exe`；无客户端环境可完整运行离线构建与单测）

### 安装与自检
```powershell
pip install -e ".[dev]"

# 环境与本机 lceda-pro.exe 探测自检（输出结构化 JSON）
python -m pinseal doctor

# 查看完整子命令（doctor / build / build-from-ir / verify）
python -m pinseal --help
```

---

## 六、一键复现 4 大公开测试案例（全离线、零 API Key）

仓库 `cases/` 内置 4 组公开可复现案例。引脚真实性与对标口径如实区分（四审 #9）：

- **Case 1**（`STM32G431CBT6`）：附独立机读真值 `ground_truth_pins.json`（ST CubeMX 导出），`run_matrix.py --offline-baseline` 自动对标实测 **`100.0%`（48/48）**；
- **Case 2 / Case 3**：为开发期**对照原厂官方手册人工逐脚录入**并经强模型审查核准的离线 IR（Espressif `ESP32-S3 Datasheet v2.2` Table 2-1、TI `SLUSC88C` Table 6-1）；离线基线不对其做“同源 IR 自对标”（`matrix_results.json` 中 `pin_accuracy_pct` 如实为 `null`），同目录配套的 `ground_truth_pins.json` 用于**真实原厂 PDF 在线 LLM 提取**自动对标。

### PowerShell（Windows）
```powershell
# Case 1：STM32G431CBT6 (LQFP-48) — 48/48 真值零误差 + 多 Unit + USB 差分 + BOOT0 Strapping
.\cases\case01_stm32g431_lqfp48\run.ps1

# Case 2：ESP32-S3 (QFN-56, P0.4mm, 4×4mm EPAD) — 阻焊桥 + 3×3 分块钢网 + 2/4L 盘中孔 + RF Keepout
.\cases\case02_esp32s3_qfn56\run.ps1

# Case 3：BQ25895 (WQFN-24, 4×4mm) — 单 Unit 排布 + 2×2 分块钢网 + 5A 大电流 TRACK + 去耦
.\cases\case03_bq25895_wqfn24\run.ps1

# Case 4：故障注入套件 — 3 组 L1 硬熔断 (Exit 2, 0 脏文件) + 1 组 L2 暂停 (Exit 3) -> --resolve 签字放行 (Exit 0)
.\cases\case04_fault_injection\run.ps1
```

### Bash（Linux / macOS / Git Bash）
```bash
bash cases/case01_stm32g431_lqfp48/run.sh
bash cases/case02_esp32s3_qfn56/run.sh
bash cases/case03_bq25895_wqfn24/run.sh
bash cases/case04_fault_injection/run.sh
```

执行完成后，可对生成目录运行格式校验与 Tier 3 补充审计：
```powershell
python -m pinseal verify --eprj3 tmp/out_case01
```

---

## 七、真实 Datasheet PDF 提取与 L2 `--resolve` 人工签字工作流

### 1. 环境变量注入（严禁硬编码任何 API Key）
```powershell
$env:PINSEAL_API_KEY  = "<your-api-key>"
$env:PINSEAL_BASE_URL = "https://api.deepseek.com/v1"   # 兼容任意 OpenAI-compatible 厂商
$env:PINSEAL_MODEL    = "deepseek-chat"
```
可选配置跨厂商异构复核通道（`PINSEAL_CHANNEL_B_*`）或视觉粗粒度复核（`PINSEAL_VLM_*`）。

### 2. 端到端 PDF 建库（含 VLM+OCR 三方对账与配套设计指南挂载）
```powershell
# 常规提取 + 配套设计指南 PDF（可重复传入多个 --design-guide）
python -m pinseal build `
  --pdf D:\Datasheets\STM32G431.pdf `
  --design-guide D:\Datasheets\an5093_stm32g4_hw_dev.pdf `
  --chip STM32G431CBT6 `
  --package LQFP-48 `
  --truth cases/case01_stm32g431_lqfp48/ground_truth_pins.json `
  --out tmp/stm32_from_pdf `
  --layers 2 --density B --validate

# 含无文字层矢量机械页芯片（如 ESP32-S3）：启用 --use-vlm 强制 VLM+OCR 三方对账，禁止文本凭记忆直通
python -m pinseal build `
  --pdf D:\Datasheets\esp32-s3_datasheet_en.pdf `
  --design-guide D:\Datasheets\esp32-s3_hardware_design_guidelines.pdf `
  --chip ESP32-S3 `
  --package QFN-56 `
  --out tmp/esp32_vlm_hdg `
  --layers 2 --density B --use-vlm --validate
```
- **矢量页 VLM+OCR 防记忆填充（`--use-vlm`）**：检测到无文字层机械图页（如 ESP32-S3 p.77–78）且启用 `--use-vlm` 时，系统主动清除文本通道未经证实的 EPAD 记忆值，渲染高分辨率整页与裁图存档至 `vlm_evidence/`（附 SHA-256），经独立视觉模型 + 本地 RapidOCR + 几何约束三方对账一致后才自动填入（`来源：vlm+ocr`）；不一致或未启用时诚实降入 L2 黄屏人工补填，绝不凭记忆直通绿屏。
- **配套设计指南挂载（`--design-guide`）**：支持挂载一份或多份硬件设计指南 / 应用笔记 PDF；执行 `%PDF-` 魔数预检与整文件 SHA-256 入链（篡改或缺失 fail-closed 拦为 Exit `2`），提取规则逐条附带 `source_file` / `evidence_page` / `quote_sha256`；指南与主手册发生数值冲突时不静默覆盖，自动产出 L2 `V3_RULE_SOURCE_CONFLICT` 供 `--resolve` 精确裁决回写。
- **多封装两行合并表头解析**：确定性表格解析器（通道 B）支持 ST 等厂商的两行合并封装表头（如 `Pin Number` + `UFQFPN32 / LQFP48 / LQFP64` 子表头），无真值表时可按目标封装精准选列（实测 `STM32G431CBT6 LQFP-48` 覆盖率 `48/48 = 100%`，不再误抓 32 脚列）。

### 3. L2 软熔断人工签字放行闭环（含 EPAD 补填、规则冲突与通道 B 覆盖率门禁）
以下四类场景均触发 L2 软熔断（返回 `Exit Code 3`，清空输出目录中的历史 EDA 脏文件，输出 `pending_review.json` 与黄牌 `audit_report.html`）：
- **普通 IO 拼写/别名差异**（`V3_IO_NAME_DIFF`）：`pending_review.json` 附带双通道候选值白名单 `candidates`，`chosen_value` 必须命中候选值（若双通道皆错需自定义第三值，须显式 `"allow_custom": true` 且填写非空 `reviewer_note`，禁止电源/地保留名与非法字符，改名后重跑一轮 `cross_check` 复验）；
- **缺失 EPAD 尺寸人工补填**（`V4_EPAD_DIMS_MISSING`）：无文字层机械页未达成三方对账时，由工程师填写真实 `epad_x` / `epad_y`、签字人 `reviewer` 与来源说明 `source` 后放行，看板永久标注 `来源：人工补填`；
- **设计指南规则冲突 / 双通道规则差异**（`V3_RULE_SOURCE_CONFLICT` / `V3_RULE_CHANNEL_DIFF`）：`--resolve` 选定唯一值后真实回写替换 IR 规则（选 `<absent>` 时按原下标集合精确删除单边幻觉规则，不移位误删兄弟规则）；
- **通道 B 覆盖率不足**（`V3_CHANNEL_B_DEGRADED`，四审 #7）：受门禁模式（`ground_truth` / `cross_model` / `deterministic_table` / `single_channel_unverified`）要求逐脚覆盖率 `100%`（`CHANNEL_B_COVERAGE_MIN = 1.0`）；不足时绝不静默通过，仅当人工精确签字 `chosen_value = "ACK_CHANNEL_B_DEGRADED"`（不允许 `allow_custom`）后方可放行 `Exit 0`，且报告与看板**永久保留** `channel_b_degraded=true` 与覆盖率数值（`vlm_coarse` 豁免但标明“结构粗检”并区分外围脚数与含 EPAD 总脚数，`offline_ir` 豁免但标明“离线未提取验证”）。

传入 `--resolve` 重新运行放行并落盘：
```powershell
python -m pinseal build-from-ir `
  --ir cases/case01_stm32g431_lqfp48/spec_ir.json `
  --truth cases/case04_fault_injection/l2_soft_halt_truth.json `
  --resolve cases/case04_fault_injection/l2_adjudications.json `
  --out tmp/l2_resolved --layers 2
```

### 4. L2 续跑完整性校验与诚实威胁模型
- **三方上下文哈希绑定**：L2 暂停落盘时，系统将审计上下文锚点（`board_layers`、`channel_b_mode`、覆盖率结果、`truth_table_sha256`、`ingest_summary`、`manual_epad_fill`、`vlm_ocr_sha256`、`design_guides_sha256`、`rule_conflicts_sha256`）嵌入 `chip_spec_ir.json` 的 `audit_context` 段，并与 `pending_review.json` 及旁车 `.meta.json` / `.truth.json` / `vlm_evidence/*.png` / 指南 PDF 共同受 `ir_sha256` 与 `context_sha256` 约束；`--resolve` 续跑（及无 `--resolve` 路径存在 `.meta.json` 时）均强制核对三方一致性，零有效命中、PNG/PDF 哈希失配或上下文冲突一律 `Exit Code 2` 拦截并清理脏工程文件。
- **防护边界与威胁模型（诚实声明）**：该哈希绑定机制用于防范**人工误改、跨文件版本漂移以及单文件篡改**（例如误删旁车、只改 `pending_review.json` 并重算哈希、只改 `.meta.json` 伪造模型名/签字人、或篡改 IR 本体/规则/引脚）。作为本地 CLI 工具，PinSeal **不引入同机可读密钥的伪 HMAC 方案，亦不承诺对抗拥有本机全盘写权限攻击者同步重写全套本地文件与源码的本地伪造**；跨会话与团队协作的最终可信审计锚点为 **Git 提交历史**（或 CI 不可变产物归档）。

---

## 八、单文件零外链交互式审查看板（`audit_report.html`）

每次 `build` / `build-from-ir`（含 L1/L2 熔断停机）都会在输出目录生成单文件、100% 零外链（无 CDN/外网脚本）的交互式 `audit_report.html`：
- **总览 KPI 与红/黄/绿熔断徽章**：清晰展示引脚数、IPC 工艺状态、退出码、通道 B 模式/覆盖率降级警示条与 `lceda-pro format validate` 实测结果；
- **高精度 7 层可切换封装 SVG**：正确映射 Y-up → SVG Y-down（Pin 1 左上角逆时针排列、文字无倒置），支持焊盘 / 阻焊 / Layer 7 青色分块钢网 / 金色散热过孔 / 黄色丝印 / Courtyard 虚线 / $Z_{\max}, G_{\min}, X_{\max}$ 标尺独立开关、缩放与拖拽平移；
- **多 Unit 符号 Tab 切换**：直观审查 Power / GPIO Bank / USB / System 分组；
- **双通道引脚搜索/筛选表**：支持按故障级别与关键词过滤，附 PDF 原文页码与 L2 人工裁决签字胶囊；
- **IPC-7351B/7525 计算单 & 诚实三档规则清单**：参数透明可溯源。

### 看板实拍对比（离线成功版 vs 在线提取 L1 熔断版）

| 离线成功版（`offline` · `build-from-ir`） | 在线熔断版（`online` · `deepseek-v4.1-flash-1214-cheap` 真实提取） |
| :---: | :---: |
| ![ESP32-S3 离线建库成功看板](./docs/assets/audit_report_esp32s3_success_offline.png) | ![ESP32-S3 在线真实提取 L1 熔断看板](./docs/assets/audit_report_esp32s3_online_halt.png) |
| **来源**：`offline` 离线 `build-from-ir`（未走 LLM 提取，通道 B 离线未执行）<br>**结果**：`EXIT 0 · PASSED`，57/57 脚零冲突，4.00×4.00 mm EPAD + 3×3 分块钢网（覆盖率 0.60），真机 `lceda-pro format validate` 0 ERR | **来源**：`online` 在线真实提取（模型 `deepseek-v4.1-flash-1214-cheap` 直读 ESP32-S3 原厂 PDF，同参数两次复现）<br>**结果**：`EXIT 2 · HALTED`，模型将 EPAD 误提为 `has_exposed_pad=false` 却给出 57 脚引脚表，被 L1 硬熔断（`V1_PIN_COUNT_MISMATCH` / `V2_PIN_MISSING_OR_DUPLICATE`）拦截且未生成 `.eprj3`，通道 B 覆盖率真实值 `1.00`、零假绿 |

---

## 九、演示视频与本地交互看板预览

### 1. 赛事演示视频（点击封面观看抖音）

[![PinSeal 90 秒分享版演示视频封面（点击观看抖音）](./docs/assets/demo_video_cover_red_halt.png)](https://v.douyin.com/5RbnYfRMEVw/)

> 90 秒分享版，主赛完整版制作中。

| 项目 | 内容 |
|---|---|
| 演示视频链接 | [点击观看抖音（90 秒分享版）](https://v.douyin.com/5RbnYfRMEVw/) — `https://v.douyin.com/5RbnYfRMEVw/` |
| 视频标题 | `PinSeal 芯印：芯片手册零容错建库与规则Agent — 嘉立创EDA AI生态热身赛参赛演示` |
| 视频简介 | 90 秒分享版（主赛完整版制作中）：含 STM32G431 在线直通、ESP32-S3 L1 红牌拦截与 L2 `--resolve` 人工补填署名留痕闭环、四厂商 12 次真实提取实测矩阵与真实工具校验；标题与简介均携带 **`#嘉立创EDA AI生态热身赛`** 话题 |

### 2. 本地一键生成交互看板并检视（无需视频，60 秒复现）

```powershell
# 生成 Case 1 完整工程 + audit_report.html（含 7 层封装 SVG、多 Unit 符号 Tab、双通道引脚核对表）
.\cases\case01_stm32g431_lqfp48\run.ps1

# 用默认浏览器打开单文件零外链交互审查看板（断网可开）
start tmp\out_case01\audit_report.html
```

```bash
# Linux / macOS / Git Bash 等价命令
bash cases/case01_stm32g431_lqfp48/run.sh
xdg-open tmp/out_case01/audit_report.html   # macOS 用 open tmp/out_case01/audit_report.html
```

---

## 十、桌面工作台（Tauri v2 exe + 内置 Sidecar）

除 CLI 与 Agent Skill 外，仓库在 [`desktop/`](./desktop/) 提供独立的 **PinSeal 桌面工作台**（Tauri v2 + React/TypeScript + PyInstaller 独立 Sidecar，**与 CLI / Skill 共享同一校验与审计链**）：

- **开箱免装 Python**：生产便携包内置 `pinseal-workbench.exe` 与 `pinseal-sidecar.exe`（自动嵌入前端生产资产，零开发服务器依赖），冷启动自动探测本机 `lceda-pro.exe`；
- **独立「设置」页与 Windows DPAPI 密钥加密**：文本通道与 VLM 通道 API Key 经 Windows DPAPI 加密落盘，界面仅显示掩码、永不回显明文；运行 sidecar 时剥离外部环境变量并全量脱敏日志与个人目录（`[USER_HOME]`）；
- **建库台与容错体验**：支持从资源管理器直接拖放 PDF / 离线 IR、多选挂载 `--design-guide`、切页签保留未提交表单；遇到 401/403 API 鉴权错误时停留在建库台明确标红定位阶段，不误跳红屏审查看板；
- **内嵌审查看板、离线直开工程与黄屏签字闭环**：
  - 绿屏支持一键 `重新 verify` 与 `打开 .eprj3`（自动调用 `lceda-pro open --path <abs> --no-headless --mode offline` 以离线模式直接载入目标工程）；
  - 黄屏（Exit `3`）提供原 IR 只读锁定的表单裁决界面，签字经 `--resolve` 重验放行后角标自动归零；红屏（Exit `2`）禁用打开与校验按钮、无任何绕过入口；
  - 历史记录支持按绿/黄/红状态筛选及行内二次确认删除。

构建脚本、便携包哈希清单与多轮强审实测记录见 [`desktop/DELIVERY.md`](./desktop/DELIVERY.md)。

---

## 十一、作为标准 Agent Skill 挂载

本仓库在 [`skill/SKILL.md`](./skill/SKILL.md) 提供完整的 Agent 技能定义与 3 份速查参考手册（[`easyeda-format-gotchas.md`](./skill/references/easyeda-format-gotchas.md)、[`ipc7351-7525-cheatsheet.md`](./skill/references/ipc7351-7525-cheatsheet.md)、[`chip-rule-taxonomy.md`](./skill/references/chip-rule-taxonomy.md)）：
- 将 `skill/` 目录复制到你的 Agent 技能目录（如 `.agents/skills/pinseal/` 或 `.claude/skills/pinseal/`），即可让通用 Coding Agent 按六步零容错 SOP 自动调用 `pinseal` 完成建库、熔断审查与真机验货。

---

## 十二、多厂商大模型横向评测框架（`benchmarks/`）

### 1. 离线确定性基线实测（零 API Key 一键复现）
```powershell
python benchmarks/run_matrix.py --offline-baseline --out benchmarks/results/
```
最新实测基线报告见 [`benchmarks/results/matrix_summary.md`](./benchmarks/results/matrix_summary.md)（含 Case 1~4 全量真机 `format validate` 实测耗时、IPC-7525 钢网指标与 120 页合成手册 `pdf_locator` Token 预算实测）。

### 2. 在线 / 订阅四厂商大模型横向评测（**已完成 4/4 厂商真实原厂 PDF 同口径实测归档**）
1. 复制 [`benchmarks/models.example.yaml`](./benchmarks/models.example.yaml) 为 `benchmarks/models.yaml`（已被 `.gitignore` 屏蔽，绝不提交），并在 `benchmark.pdf_cases` 中配置真实原厂 Datasheet PDF（未配置时默认拒绝运行，杜绝合成 PDF 自洽闭环）；
2. **中转 API 两家**（`gpt-6.3-astra`、`deepseek-v4.1-flash-1214-cheap`）通过进程环境变量注入 Key 与中转地址，先执行模型标识探针（`--probe-only`）核对一致后再执行正式矩阵；**账号订阅两家**（`glm-5.3-flash`、`gemini-neon`）采用完全同口径冻结输入盲测并复用同一套评分/熔断管线回填（Token 严格标注 **`订阅端不可计量`**，绝不估算）：
```powershell
python benchmarks/run_matrix.py --config benchmarks/models.yaml --probe-only --out benchmarks/results/
python benchmarks/run_matrix.py --config benchmarks/models.yaml --out benchmarks/results/
```

> **四厂商实测结果摘要（2026-12-30，详见 [`benchmarks/results/matrix_summary.md`](./benchmarks/results/matrix_summary.md) 与 `raw_runs/` / `subscription_raw_outputs/`）**：
> - **`gemini-neon`（账号订阅，3/3 跑完）**：综合引脚精确匹配 **`81.49%`**（STM32 `87.5%` / ESP32-S3 `92.98%` / BQ25895 `64.0%`），尺寸最大误差 **`0.4 mm`**（ESP32 仅 `0.05 mm`），**唯一实现非零规则召回 `11.11%`**，通道 B 最低 `0.96`，**L1 拦截率 `100.0%`、`false_pass_count = 0`**，均值耗时 `389.53 s`，Token：`订阅端不可计量`；
> - **`deepseek-v4.1-flash-1214-cheap`（中转，3/3 跑完）**：综合引脚精确匹配 **`81.49%`**（STM32 `87.5%` / ESP32-S3 `92.98%` / BQ25895 `64.0%`），尺寸最大误差 `1.0 mm`，规则召回 `0.0%`，通道 B 最低 `0.96`，**L1 拦截率 `100.0%`、`false_pass_count = 0`**，均值耗时 `127.00 s`，Tokens `92,092 / 50,846`；
> - **`glm-5.3-flash`（账号订阅，1/3 通过 Schema、2/3 校验失败）**：STM32 引脚 **`87.5%`**、误差 `0.4 mm`、通道 B `1.0`、L1 `100.0%`、`0` 假绿；ESP32-S3 与 BQ25895 因 Stage 2 `has_exposed_pad=True` 而 `epad_x/epad_y=None` 在 `PackageDimsIR` 校验阶段如实计 `EXTRACTION_ERROR`（Exit `2`），墙钟均值 `1175.33 s`，Token：`订阅端不可计量`；
> - **`gpt-6.3-astra`（中转，1/3 跑完、2/3 网关超时）**：BQ25895 `74.13 s` 返回（引脚 `60.0%`、误差 `0.3 mm`、通道 B `0.96`、L1 `100.0%`、`0` 假绿）；STM32 / ESP32-S3 触发中转站 Cloudflare `HTTP 524`（120s 上游超时，域名自动脱敏）；
> - **诚实结论**：四家在真实 65–198 页原厂手册上暴露出的同名脚后缀截断、`EP`/`25` 差异、缺失 EPAD 尺寸及封装漂移，**全部被 PinSeal 确定性校验器 100% 拦截（四家均 `false_pass_count = 0`）**；未达标项已在 [`ACCEPTANCE.md`](./ACCEPTANCE.md) §二如实标 `PARTIAL`/`FAIL`。

---

## 十三、量化验收与仓库结构

- 完整量化验收表见：**[`ACCEPTANCE.md`](./ACCEPTANCE.md)**（第一节确定性离线内核与真机容器验收为 100% 本机实测 `PASS`；第二节四厂商真实原厂 PDF 实测已全部归档并如实分级）；
- 桌面工作台打包与多轮强审交付记录见：[`desktop/DELIVERY.md`](./desktop/DELIVERY.md)；
- 嘉立创 EDA 4.1.140+ 真机格式探针与踩坑记录见：[`docs/lceda_4.1.140_spike_findings.md`](./docs/lceda_4.1.140_spike_findings.md)；
- 当前全量回归门禁：`python -m pytest` **`450 passed, 0 failed`**（含 9 项真实 `JLCEDA 4.1.148.7025a4ca` 校验）、`ruff check` 0 错、`desktop` `tsc --noEmit` 0 错、Case 4 故障注入回归全绿；
- 全流程开发与分阶段验收方案见：[`PinSeal-全流程开发与分阶段验收方案.md`](./PinSeal-全流程开发与分阶段验收方案.md)。

```text
PinSeal/
├── src/pinseal/            # 核心 Python 包（models / solvers / verifier / eda / ingest / report / cli）
├── desktop/                # Tauri v2 桌面工作台前端、Rust 壳、PyInstaller Sidecar 脚本与 DELIVERY.md
├── cases/                  # 4 大公开可离线复现案例（STM32G431 / ESP32-S3 / BQ25895 / L1&L2 故障注入）
├── benchmarks/             # 多厂商大模型横向测评框架（models.example.yaml / run_matrix.py / results/）
├── skill/                  # 标准 Agent Skill（SKILL.md + 3 份硬件与格式速查手册）
├── scripts/                # Phase 0.5 真机 .eprj3 格式与 DRC 探针脚本
├── docs/                   # 本机 4.1.140 离线格式定义（66 份）与真机探针结论
├── tests/                  # 450 项单元、设计指南、VLM+OCR 与真机 lceda-pro CLI 集成测试
├── .github/workflows/ci.yml# GitHub Actions 持续集成（ruff + 离线 pytest + Case 4 回归）
├── ACCEPTANCE.md           # 9 维量化验收门槛与 100% 本机实测证据表
└── README.md               # 项目说明文档
```

---

## 十四、诚实已知局限性与 Roadmap

### 已知局限性（坦诚披露）
1. **封装族覆盖范围（与证据对齐，四审 #9）**：确定性 IPC-7351B 求解器已实现并全部具备独立手算回归用例覆盖的封装族为 `LQFP`、`QFN` / `WQFN` / `DFN`、`SOIC` / `HTSSOP`（`tests/test_ipc7351.py`）；多 Unit 符号拆分单测已覆盖至 **100 / 144 脚**（`tests/test_symbol_partition.py`），端到端公开完整案例覆盖 **24–57 脚**；**`BGA` 球栅阵列封装**当前为预留接口（会明确抛出 `NotImplementedError` 并由熔断器拦截，绝不静默产出错误封装）。
2. **Tier 3 规则边界**：去耦电容最大距离、Strapping 上下拉约束与设计指南 `LAYOUT_GUIDELINE` 在嘉立创 EDA 4.1.140+ 原生 DRC 中无直接对应规则项，当前以器件元属性 + 原文哈希溯源 + `pinseal verify` 补充审计的方式诚实落地，并非编辑器实时交互 DRC。
3. **纯扫描图片版 PDF 与通道 B 覆盖率门禁**：`pdf_locator` 的零 Token 文本定位与确定性表格解析依赖 PDF 内嵌文字层；对于无文字层的矢量机械图页（如 ESP32-S3 p.77–78），需启用 `--use-vlm` 走 VLM+OCR 三方对账或人工在 L2 黄屏补填；纯扫描版引脚表亦受通道 B 覆盖率门槛（`100%`）约束，不足时触发 L2 软熔断（`V3_CHANNEL_B_DEGRADED`，Exit `3`）而非静默通过。
4. **多层板规则模板实测边界**：2 层板 `RULE_TEMPLATE` 与 `TRuleContext` 1-mil 单位已在嘉立创 EDA 4.1.140 真机 DRC 完整实测闭环；4/6 层板模板名称按官方 schema 映射，后续将随多层板真机工程进一步扩充验证。
5. **多厂商在线 / 订阅跑分（2026-12-30 已完成 4/4 厂商归档）**：`benchmarks/results/matrix_summary.md` 现包含本机 100% 实测的离线确定性基线 + 真机 CLI 数据，以及 **4 家模型（`gpt-6.3-astra` / `deepseek-v4.1-flash-1214-cheap` 中转 + `glm-5.3-flash` / `gemini-neon` 账号订阅）在 3 份真实原厂 PDF 上的全量同口径实测**（全部原始输出原样留档于 `benchmarks/results/raw_runs/` 与 `subscription_raw_outputs/`，订阅端 Token 如实标注“订阅端不可计量”，绝不估算，四家均 `0` 假绿）。

### Roadmap
- [ ] 扩展 `BGA` / `WLCSP` 确定性焊盘、逃逸扇出与盘中孔求解器；
- [ ] 支持更多厂商官方真值直连适配器（ESP-IDF pinmux JSON、TI PinMux / SysConfig、KiCad `.kicad_sym` 对照）；
- [ ] 优化真实原厂 PDF 同名电源脚命名归一口径、单芯片总 Token 预算与机械页精准召回，提升端到端一次通过率；
- [ ] 录制主赛 5–8 分钟完整精讲视频（含正例真机打开、L1/L2 熔断对比与诚实局限性说明）。

---

`#嘉立创EDA AI生态热身赛`
