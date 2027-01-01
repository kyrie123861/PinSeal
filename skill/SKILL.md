---
name: pinseal
description: "PinSeal（芯印）：复杂芯片 Datasheet 零容错建库（符号/封装/分块钢网/散热过孔）与原厂硬约束规则提取注入嘉立创 EDA 专业版（.eprj3 / 4.1.140+）的确定性 Agent 技能。当用户需要从芯片 PDF 手册或 IR 生成嘉立创符号/封装/设计规则、校验 QFN 散热盘分块钢网与盘中孔工艺、或执行 lceda-pro format validate 与 Tier 3 去耦/Strapping 审计时使用。"
---

# PinSeal（芯印）零容错芯片建库与规则提取 SOP

> **核心原则**：AI 只负责非结构化 Datasheet 信息提取；**全部焊盘公差、钢网分块、符号坐标、交叉核验与 `.eprj3` 格式发射均由 100% 确定性 Python 内核执行**，严禁让大模型心算任何坐标或跳过 L1 硬熔断。

## 1. 触发场景

- 从原厂芯片 Datasheet PDF（STM32 / ESP32 / TI PMIC 等 24–57 脚完整案例芯片；符号拆分单测覆盖至 144 脚）提取引脚表、封装机械尺寸与硬件设计规则；
- 按 IPC-7351B / IPC-7525 计算高精度 SMD 焊盘、QFN 散热盘分块钢网与嘉立创 2/4/6 层工艺感知散热过孔；
- 将原厂规则按诚实三档写入嘉立创 EDA 4.1.140 `.eprj3` 工程并执行 `lceda-pro format validate` + `pinseal verify` 复核；
- 产出单文件零外链交互式 SVG/HTML 审查看板（`audit_report.html`）。

## 2. 六步零容错标准作业流程（SOP）

### Step 1 · 环境体检
先运行环境自检，确认 Python、依赖与本机 `lceda-pro.exe` 可用：
```bash
python -m pinseal doctor
```

### Step 2 · 定向提取或离线 IR 驱动
- **真实 Datasheet PDF 模式**（通过环境变量注入 `PINSEAL_API_KEY` / `PINSEAL_MODEL` / 可选 `PINSEAL_BASE_URL`，严禁硬编码密钥）：
  ```bash
  python -m pinseal build \
    --pdf <datasheet.pdf> \
    --chip <PART_NUMBER> \
    --package <PACKAGE_HINT> \
    --out <out_dir> \
    --layers 4 --density B --validate
  ```
  - 若具备原厂真值表（如 ST CubeMX XML / JSON），务必传入 `--truth <truth.xml|json>` 作为通道 B 最高权威锚点；
  - 若未传 `--truth`，默认启用纯确定性 PyMuPDF 表格/正则解析器（`deterministic_table`）独立复核，亦可配置 `PINSEAL_CHANNEL_B_*` 启用跨厂商异构复核，或 `--use-vlm`（需配置 `PINSEAL_VLM_*`）启用粗粒度视觉结构核对。
- **离线零费用复现模式**（无需任何 API Key）：
  ```bash
  python -m pinseal build-from-ir \
    --ir <spec_ir.json> \
    --out <out_dir> \
    --layers 2 --validate
  ```

### Step 3 · 严守三级分级熔断规范（L1 不支持 `--resolve` 放行）
根据 CLI 退出码执行严格分支：
- **`Exit Code 0`（PASS）**：已生成 `.eprj3` 工程、`rules_manifest.json`、`verification_report.json` 与 `audit_report.html`。
- **`Exit Code 2`（L1 硬熔断 · 不支持 `--resolve` 放行）**：触发缺脚/重脚（`V1`/`V2`）、电源/地或原厂真值冲突（`V3_POWER_OR_TRUTH_CONFLICT`）、规则引用未知引脚（`V3_RULE_PIN_UNKNOWN`）、封装尺寸矛盾（`V4`）或阻焊桥 `< 0.10 mm` / 钢网面积比 `< 0.66`（`V5`）。
  - **护卫红线**：此时目标目录**绝不存在任何 `.eprj3`/`.esch2`/`.epcb2`/`.ecfg` 工程文件**；**严禁**手工改代码跳过熔断或直接拼装 `.eprj3`！必须打开 `<out_dir>/audit_report.html` 与 `verification_report.json` 定位 PDF 原文页码并修正源数据后重跑。
- **`Exit Code 3`（L2 软熔断 · 人工签字放行）**：
  - **普通 IO 引脚名差异**（`V3_IO_NAME_DIFF`）：查看 `<out_dir>/pending_review.json` 与黄牌 `audit_report.html`，从双通道 `candidates` 白名单选取非空 `chosen_value` 并填写 `reviewer_note`（若双通道皆错确需第三值，须显式 `"allow_custom": true` + 非空 `reviewer_note`，且禁止电源/地保留名与非法字符，改名后会重跑一轮 `cross_check` 复验）；
  - **通道 B 覆盖率不足**（`V3_CHANNEL_B_DEGRADED`）：受门禁模式（`ground_truth`/`cross_model`/`deterministic_table`/`single_channel_unverified`）逐脚覆盖率 `< 100%` 时触发，绝不静默通过；仅当 `chosen_value` 精确填写 `"ACK_CHANNEL_B_DEGRADED"`（禁止 `allow_custom`）后方可放行 `Exit 0`，且报告永久保留 `channel_b_degraded=true` 与覆盖率警示；
  - 填妥后执行：
    ```bash
    python -m pinseal build-from-ir --ir <spec_ir.json> --truth <truth.json> \
      --resolve <adjudications.json> --out <out_dir>
    ```

### Step 4 · 真机格式强校验与 Tier 3 补充审计
```bash
python -m pinseal verify --eprj3 <out_dir>
```
- 离线容器卫生（纯 LF、末行无 `|`）+ 真机 `lceda-pro format validate`（强制顶层 `ok == true` 且嵌套 `value.ok == true`，`0 ERROR`）；
- Tier 3 扩展审计：核对双端 `DEVICE` 扩展属性与 `SCH_PAGE` `PinSeal.Tier3.Note`，按旋转/底层镜像后的真实焊盘坐标逐脚核算外部去耦电容欧氏距离，并审计 Strapping 上下拉标注；
- 如需进一步跑真机无头 DRC，加 `--drc`（保证 `finally` 强制 `session close --destroy`，零僵尸会话）。

### Step 5 · 审查单文件交互式 HTML 看板
在浏览器离线打开 `<out_dir>/audit_report.html`（单文件零外链），核对：
1. 封装分层 SVG（Pin 1 左上角逆时针序、Layer 7 青色分块钢网、金色散热过孔、丝印与 Courtyard、$Z_{\max}/G_{\min}/X_{\max}$ 标尺）；
2. 多 Unit 符号 Tab 切换与电气语义分组；
3. 双通道引脚核对表与 PDF 页码溯源；
4. IPC-7351B/7525 计算单与嘉立创 2/4/6 层盘中孔工艺提醒；
5. 诚实三档规则清单（绝不把 Tier 3 虚标为原生 DRC）。

### Step 6 · 嘉立创 EDA GUI 打开验货
在嘉立创 EDA 专业版（4.1.140+）打开 `<out_dir>/<PART_NUMBER>.eprj3`，复核原理图多部件符号、封装焊盘/Layer 7 分块钢网/散热过孔及 PCB 规则面板中的 `TRACK`、`DIFFER_ENTAIL` 与 `REGION PROHIBIT`。

## 3. 安全与合规红线

1. **严禁**硬编码或提交任何 LLM API Key（仅允许环境变量注入）；
2. **严禁**跳过 L1 硬熔断（`Exit Code 2`）强行输出 `.eprj3`；
3. **诚实三档声明**：Tier 1（`TRACK` / `DIFFER_ENTAIL` / `REGION PROHIBIT`）进原生 DRC；Tier 2（Layer 7 钢网 `FILL` / 散热 `VIA`）物理实体落盘；Tier 3（去耦距离 / Strapping）写元属性由 `pinseal verify` 补充审计，绝不虚标。

## 4. 参考手册（按需查阅）

- [references/easyeda-format-gotchas.md](references/easyeda-format-gotchas.md) — 嘉立创 EDA 4.1.140 格式红线与真机实测踩坑速查
- [references/ipc7351-7525-cheatsheet.md](references/ipc7351-7525-cheatsheet.md) — IPC-7351B 焊盘、IPC-7525 分块钢网与嘉立创 2/4/6 层盘中孔参数表
- [references/chip-rule-taxonomy.md](references/chip-rule-taxonomy.md) — 芯片手册设计约束诚实三档分类词典与提取口径
