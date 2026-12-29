# Case 02 · ESP32-S3 (QFN-56 0.4mm 细间距 + 3×3 分块钢网 + RF Keepout)

- **原厂参考**：Espressif `esp32-s3_datasheet_en.pdf` v2.2（Table 2-1 Pin Overview, pp. 16-17）
- **考察重点**：0.4mm 细间距阻焊桥安全（`pad_gap=0.18mm >= 0.16mm`）、4.0×4.0mm 散热盘 `3×3` 分块钢网（IPC-7525 覆盖率 60% / 面积比 2.15）、嘉立创 2/4 层筋位散热过孔警示、USB 90Ω 差分（GPIO20#26 / GPIO19#25）与 RF Keepout（LNA_IN#1）规则
- **一键复现（离线零费用）**：
  ```powershell
  ./cases/case02_esp32s3_qfn56/run.ps1
  ```
