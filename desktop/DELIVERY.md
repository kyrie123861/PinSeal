# PinSeal 桌面工作台（exe 壳）交付与强审整改记录

> **状态**：`WAITING_STRONG_REVIEW`（未提交、未推送）
> **基线内核**：基于 `e3ad7d8` 叠加设计指南挂载与复审整改改动（`benchmarks/results/`、`tests/conftest.py`、`skill/` 零改动）

---

## 一、交付产物信息（强审二轮同步基准）

| 项目 | 值 |
|---|---|
| **便携交付目录** | `D:\Projects\HardwareAgent\desktop\release\PinSeal\` |
| **主程序路径** | `D:\Projects\HardwareAgent\desktop\release\PinSeal\pinseal-workbench.exe` |
| **主程序大小** | `4,625,408` bytes（4.41 MB） |
| **主程序修改时间** | `2027-01-02 16:11:13` |
| **主程序 SHA-256** | `86F102A364D901D343AFE431608056ED86730FECDEF9ED13BC83F9523E5378B1` |
| **内置 Sidecar** | `D:\Projects\HardwareAgent\desktop\release\PinSeal\resources\sidecar\pinseal-sidecar\pinseal-sidecar.exe`（`16,255,268` bytes，修改时间 `2027-01-02 18:53:59`，SHA-256 `C4AC31A75E780BAD2B90CE106D669F498304FF935DE00171FAABF1D31910E0D1`） |
| **便携包总大小** | `286,107,029` bytes（`272.85 MB`，含 `--design-guide` 终审尾项修复 sidecar 同步） |
| **运行依赖** | 无需安装 Python（依赖系统 WebView2 Runtime）；真机校验自动探测本机 `lceda-pro.exe`（实测 `JLCEDA 4.1.148.7025a4ca`） |

---

## 二、本轮强审整改逐项落实

### P0-1：路径脱敏破坏修复
- [redact.rs](file:///D:/Projects/HardwareAgent/desktop/src-tauri/src/redact.rs) 拆分为：
  - `redact_secrets_only`：仅脱敏 API Key、Token、`sk-...`、`Bearer ...`、`AIza...`、`api_key=...`、URL 凭据与非官方中转域名，**完整保留真实文件系统路径**；
  - `redact_text`：先执行 `redact_secrets_only`，再把用户主目录替换为 `[USER_HOME]`，专供日志、`summary`、`error` 与 UI 展示。
- [runner.rs](file:///D:/Projects/HardwareAgent/desktop/src-tauri/src/runner.rs) 改为对 `stdout` 使用 `redact_secrets_only`，先解析真实 JSON 路径（`audit_report`、`ir_path`、`pending_review_path`、`eprj3`、`doctor` 可执行文件路径），仅对 `stderr`、日志行、`summary` 和错误消息执行 `redact_text`。
- **实测（默认 `C:\Users\<user>\Documents\PinSealProjects` 目录）**：
  - 绿屏：`STM32G431CBT6_R2` → `Exit 0 · PASSED`，真实 `.eprj3` 落盘，内嵌看板正常，`打开 .eprj3` 可用，点击 `重新 verify` → `verify Exit 0 · PASSED | format_validate: PASSED | tier3: PASS`；日志中个人路径已脱敏为 `[USER_HOME]`。
  - 黄屏：`ESP32-S3_R2_L2` → `Exit 3` → 表单填 `4.0×4.0` + 签字人 `HW-QA` + 来源 → `--resolve` → `Exit 0 · 绿屏通过` + `来源：人工补填`。
  - 红屏：`STM32G431_R2_RED` → `Exit 2 · HARD_HALTED`，零 `.eprj3`，`打开 .eprj3` 禁用。

### P0-2：`desktop/.gitignore` 追加 `release/`
- [desktop/.gitignore](file:///D:/Projects/HardwareAgent/desktop/.gitignore) 已追加 `release/`。
- `git status -u --short` 仅列出 `desktop/` 下源码、配置与文档，**零二进制构建产物**。

### P1-1：清理个人路径 & Sidecar 减重
- Rust Release 构建显式携带 `--remap-path-prefix`（映射 `.cargo` → `/cargo`、`.rustup` → `/rustup`、`%USERPROFILE%` → `/user`、`D:\Projects\HardwareAgent` → `/workspace`）。
- **二进制个人路径扫描实测**：
  - `pinseal-workbench.exe`：`C:\Users\` = **`0`**、`C:/Users/` = **`0`**、`HardwareAgent` = **`0`**、UTF-16LE = **`0`**（不区分大小写 `omen` 13 处均为英文/JS 子串：`women`/`menos`/`moment`/`phenomena`/`comentario`/`fromEntries`/`somename`）。
  - `pinseal-sidecar.exe`：`C:\Users\` = **`0`**、`C:/Users/` = **`0`**、`omen` = **`0`**、`HardwareAgent` = **`0`**。
  - sidecar `_internal/` 文本/元数据扫描：`direct_url.json` = **`0`**、`C:\Users\`/`C:/Users/` = **`0`**。
- [build_sidecar.ps1](file:///D:/Projects/HardwareAgent/desktop/sidecar/build_sidecar.ps1) 自动清理：
  - `direct_url.json` × 1
  - `opencv_videoio_ffmpeg510_64.dll`（`39.26 MB`）
  - `_multiarray_tests.cp314-win_amd64.pyd`（`64 KB`）及 numpy `tests/` 目录
  - 共减重 **`39.33 MB`**；验证 `RapidOCR` 实测正常识别（`page_061_full.png` → `detected_boxes=11`）。

### UI 五项顺手修
1. **来源文案**：`runner.rs` / `AuditBoardView.tsx` / `HistoryView.tsx` 统一将 `none`/空值映射为 **`文本提取`**。
2. **看板日志同类警告折叠计数**：内嵌 `audit_report.html` 后处理脚本自动将同类警告（如 `V3_ALT_FUNCTION_ORDER_DIFF`）折叠为单行并带可点击 `× 16` 展开/收起开关。
3. **设置页默认输出目录脱敏**：`store.rs` 输出 `output_root` 与 `config_path` 展示为 **`[USER_HOME]/Documents/PinSealProjects`**，保存时保留真实磁盘路径不被占位符覆盖。
4. **出厂空占位**：`WorkbenchView.tsx` 芯片型号/封装出厂为空字符串，占位提示为 `输入芯片型号` / `选择或输入封装类型`，无示例芯片预填。
5. **去重页眉页脚 & BQ 排版/EPAD 橙字**：隐藏内嵌 `audit_report.html` 自有 `.topbar` / `.footbar`；右栏放宽至 `318px` 优化 `.conflicts` 列宽与折行；将 SVG 中 `text.epad-pending-note` 收纳进本体白底铭牌内（`y=16`、`EPAD 待补填`），**完全不压两侧焊盘**。

### P2 两项
1. **401/鉴权报错阶段映射**：`runner.rs` 的 `finalize_stages` 按 `errors[0].code` 与 `401`/`403`/`unauthorized` 语义精准定位至 `locate`（PDF）或 `reconcile`（离线）失败，不误标为 L1 硬熔断。实测无效 Key 触发真实 401 时阶段准确输出 `('locate', 'fail', 'API 鉴权失败 (401)')`，后续阶段全部 `skipped`，且响应与日志中零 Key 泄漏。
2. **已 resolve 的 L2 不计黄屏徽章**：`App.tsx` 排除已有 `exit_code === 0` 子记录的 L2 记录；实测 `ESP32-S3_R2_L2` 裁决前后左侧橙色角标 **`1 → 0`**。

---

## 三、验收与截图证据（`tmp/desktop_evidence_r2/`）

- [r2_01_factory_and_masked_settings.png](file:///D:/Projects/HardwareAgent/tmp/desktop_evidence_r2/r2_01_factory_and_masked_settings.png)：出厂空芯片/封装占位 + `[USER_HOME]/Documents/PinSealProjects` 脱敏显示
- [r2_02_green_default_docs_reverify.png](file:///D:/Projects/HardwareAgent/tmp/desktop_evidence_r2/r2_02_green_default_docs_reverify.png)：默认 `Documents\PinSealProjects` 绿屏 + 无双层页眉页脚 + `verify Exit 0 · PASSED`
- [r2_03a_yellow_l2_form_default_docs.png](file:///D:/Projects/HardwareAgent/tmp/desktop_evidence_r2/r2_03a_yellow_l2_form_default_docs.png)：默认目录 L2 黄屏人工补填表单
- [r2_03b_yellow_resolved_green_badge_zero.png](file:///D:/Projects/HardwareAgent/tmp/desktop_evidence_r2/r2_03b_yellow_resolved_green_badge_zero.png)：签字 `--resolve` 后绿屏 + `来源：人工补填` + 黄屏角标归零
- [r2_04_red_halt_default_docs.png](file:///D:/Projects/HardwareAgent/tmp/desktop_evidence_r2/r2_04_red_halt_default_docs.png)：默认目录 L1 红屏不可绕过（`打开 .eprj3` 禁用）
- [r2_05_bq_ui_fixed_collapsed_and_epad.png](file:///D:/Projects/HardwareAgent/tmp/desktop_evidence_r2/r2_05_bq_ui_fixed_collapsed_and_epad.png)：BQ 冲突表宽列排版 + `EPAD 待补填` 居中白底铭牌不压焊盘 + `V3_ALT_FUNCTION_ORDER_DIFF` 同类警告折叠
- [r2_06_history_final.png](file:///D:/Projects/HardwareAgent/tmp/desktop_evidence_r2/r2_06_history_final.png)：历史列表（无 `none`、裁决续跑标注清晰）

---

## 四、内核回归门禁

- `python -m pytest`（宿主机全量，含真实 `JLCEDA 4.1.148.7025a4ca` 与新增 19 项设计指南/终审回归测试）→ **`444 passed, 0 failed`**
- `python -m ruff check src tests` → **`All checks passed!`**
- `pnpm --dir desktop exec tsc --noEmit` → **`0 errors`**
- `git diff --name-only -- benchmarks/results/ tests/conftest.py skill/` → **空**（基线红线文件零改动；`src/` 含本轮设计指南挂载与复审整改改动）
