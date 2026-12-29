# Case 01 · STM32G431CBT6 (LQFP-48 + ST DS12589 Table 12 真值对标)

- **原厂参考**：STMicroelectronics `DS12589`（STM32G431x6/x8/xB Table 12 LQFP48）+ STM32CubeMX 引脚真值表
- **考察重点**：48 脚多 Unit 语义拆分、100% 真值引脚零误差、IPC-7351B LQFP-48 焊盘公差（`Z_max=9.5153mm`, `pad_gap=0.22mm`）、USB 90Ω 差分规则（PA12#34 / PA11#33）与 PB8-BOOT0#45 Strapping 审计
- **一键复现（离线零费用）**：
  ```powershell
  ./cases/case01_stm32g431_lqfp48/run.ps1
  ```
