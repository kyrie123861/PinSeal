# Case 03 · BQ25895 (WQFN-24 RTW 电源 PMIC + 大电流 TRACK + 单 Unit 符号)

- **原厂参考**：Texas Instruments `SLUSC88`（BQ25895 Table 6-1 RTW WQFN-24 4×4mm）
- **考察重点**：≤36 脚单 Unit 语义分列排布、2.4×2.4mm 散热盘 `2×2` 分块钢网与散热过孔、大电流 `VBUS`/`SW` 电源线宽规则（`TRACK`）、PMID/VBUS 去耦、USB `D+`/`D-`（Pin 2/3）与 ILIM 限流电阻约束
- **一键复现（离线零费用）**：
  ```powershell
  ./cases/case03_bq25895_wqfn24/run.ps1
  ```
