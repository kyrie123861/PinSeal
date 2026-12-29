# 芯片手册设计约束诚实三档分类词典（绝不虚标）

> PinSeal 对从原厂 Datasheet 提取的 6 大类硬件设计约束严格按嘉立创 EDA 4.1.140 的真实能力界定三档落地方式，并在 `rules_manifest.json` 与 `audit_report.html` 中透明公示。

## 1. 三档落地矩阵

| 档位 | 规则类型（`DesignRulesIR`） | 嘉立创 `.eprj3` 落地实体 | 验证方式 |
|---|---|---|---|
| **Tier 1 · 原生 DRC 硬执行** | `DiffPairRule`（差分阻抗/线宽/间距/等长） | `.ecfg` 写 `DIFFERENTIAL_PAIR` + `.epcb2` 写 `NET` 极性 + `RULE` (`DIFFER_ENTAIL`, 1 mil) + `RULE_SELECTOR` | `lceda-pro format validate` + `eda.pcb_Drc.getCurrentRuleConfiguration()` 逐值读回 |
| **Tier 1 · 原生 DRC 硬执行** | `PowerTrackRule`（大电流电源走线宽） | `.epcb2` 写 `RULE` (`TRACK`, 1 mil) + `RULE_SELECTOR` | `format validate` + `pcb_Drc` 读回与导线触发 DRC |
| **Tier 1 · 原生 DRC 硬执行** | `KeepoutRule`（RF / 晶振禁布区） | `.epcb2` 写 `REGION` (`regionType: "PROHIBIT"`, `width > 0`) | `format validate` + PCB 真机渲染与 DRC |
| **Tier 2 · 物理几何实体落盘** | `ThermalViaRule` + EPAD 分块钢网 | 封装 `PAD` 负锡膏扩展 + **Layer 7 `FILL`** 分块开窗 + 同网 `VIA` 阵列 | IPC-7525 数学验证 + `format validate` + 真机渲染 |
| **Tier 3 · 元属性 + `verify` 补充审计（非原生 DRC）** | `DecouplingRule`（去耦电容距电源脚最大欧氏距离） | 双端 `DEVICE` 扩展属性 `PinSeal.Tier3.Decoupling` + 原理图 `PinSeal.Tier3.Note` + `rules_manifest.json` | `pinseal verify` 解析 `.epcb2` 旋转/镜像后逐脚核验至最近 `C*` 的欧氏距离 |
| **Tier 3 · 元属性 + `verify` 补充审计（非原生 DRC）** | `StrappingRule`（BOOT / 模式选择上下拉约束） | 双端 `DEVICE` 扩展属性 `PinSeal.Tier3.Strapping` + 原理图 `PinSeal.Tier3.Note` + `rules_manifest.json` | `pinseal verify` 核验双端属性、原理图注释及外部上下拉电阻 `R*` |

## 2. 提取与溯源铁律

1. **强制页码与原文引证**：每条规则必须携带 `evidence_page >= 1` 与简短原文 `quote`，杜绝凭空编造规则。
2. **引脚引用强校验**：规则中的 `pos_pin` / `neg_pin` / `target_pins` / `anchor_pins` / `pin_number` 必须存在于 `PinTableIR` 中；唯一匹配引脚名时自动归一化为 `PinSpec.number`，不存在则触发 L1 `V3_RULE_PIN_UNKNOWN` 硬熔断（Exit Code 2）。
3. **典型芯片规则提取关注点**：
   - **MCU（如 STM32G4/F4）**：每个 `VDD/VDDA` 100nF 去耦（≤ 3 mm）、`USB_DP/DM` 90Ω 差分、`BOOT0` 10k 下拉、`SWDIO/SWCLK` 与晶振净空；
   - **Wi-Fi/BLE SoC（如 ESP32-S3）**：`LNA_IN` 2.4GHz RF 天线禁布区（`COPPER/TRACK/VIA` ≥ 3 mm）、`GPIO0` Strapping 上拉、EPAD 3×3 分块钢网与盘中孔、USB 差分；
   - **功率 PMIC（如 BQ25895）**：`VBUS` / `SW` / `SYS` / `BAT` 3A–5A 大电流 `TRACK` 最小线宽、`PMID` 紧邻 2 mm 高频去耦、`ILIM` 限流电阻与散热盘过孔阵。
