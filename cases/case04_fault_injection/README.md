# Case 04 · 埋雷反例套件（零容错 L1 硬熔断 + L2 人工裁决闭环）

验证 PinSeal 面对 3 类致命建库错误时 **100% 硬熔断拦截（Exit Code 2、零 `.eprj3` 脏文件、产出红牌 `audit_report.html`）**，以及普通 IO 差异的 **L2 软熔断（Exit Code 3）→ `--resolve` 人工签字放行（Exit Code 0）**：

1. `fault_01_missing_dup_pin.json`：缺第 48 脚 + 重复第 12 脚 → `V2_PIN_MISSING_OR_DUPLICATE`（Exit 2）
2. `fault_02_power_truth_conflict.json`：电源脚 `VBAT` 冲突 → `V3_POWER_OR_TRUTH_CONFLICT`（Exit 2）
3. `fault_03_solder_bridge_violation.json`：0.4mm 细间距阻焊桥 `< 0.10mm` → `V5_IPC_PROCESS_VIOLATION`（Exit 2）
4. `l2_soft_halt_truth.json` + `l2_adjudications.json`：普通 IO 拼写差异 → Exit 3 → `--resolve` 放行 Exit 0

- **一键复现（内含严格退出码断言）**：
  ```powershell
  ./cases/case04_fault_injection/run.ps1
  ```
