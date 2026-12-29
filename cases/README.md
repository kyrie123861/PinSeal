# PinSeal 公开测试案例库（4 大可离线一键复现案例）

所有案例均支持**全离线、零 API Key 一键复现**（`pinseal build-from-ir`），且 3 个正例引脚表均逐脚对齐原厂官方手册（ST `DS12589`、Espressif `ESP32-S3 Datasheet v2.2`、TI `SLUSC88`）。

| 案例目录 | 芯片型号 | 封装 | 考察维度 | 预期退出码 |
|---|---|---|---|---|
| `case01_stm32g431_lqfp48` | `STM32G431CBT6` | LQFP-48 (7×7mm, P0.5mm) | 48/48 DS12589 真值零误差、多 Unit 拆分、USB 差分、BOOT0 Strapping | `0` |
| `case02_esp32s3_qfn56` | `ESP32-S3` | QFN-56 (7×7mm, P0.4mm, 4×4mm EPAD) | 0.4mm 阻焊桥安全、3×3 分块钢网、2/4L 筋位过孔、USB 差分、RF Keepout | `0` |
| `case03_bq25895_wqfn24` | `BQ25895` | WQFN-24 RTW (4×4mm, P0.5mm, 2.4×2.4mm EPAD) | ≤36 脚单 Unit 语义排布、2×2 分块钢网、5A 大电流 `TRACK`、去耦 | `0` |
| `case04_fault_injection` | 3 组 L1 埋雷 + 1 组 L2 裁决 | LQFP-48 / QFN-56 | 缺重脚、电源冲突、阻焊桥违规 100% 硬熔断 + L2 `--resolve` 闭环 | `2` / `3→0` |

## 一键全量自动化回归

```powershell
python -m pytest tests/test_end_to_end_cases.py -v
```
