# PinSeal 桌面工作台（exe 壳）交付与强审整改记录

> **状态**：`WAITING_STRONG_REVIEW`（未提交、未推送）
> **基线内核**：基于 `e3ad7d8` 叠加设计指南挂载与复审整改改动（`benchmarks/results/`、`tests/conftest.py`、`skill/` 零改动）

---

## 一、交付产物信息（强审二轮同步基准）

| 项目 | 值 |
|---|---|
| **便携交付目录** | `D:\Projects\HardwareAgent\desktop\release\PinSeal\` |
| **主程序路径** | `D:\Projects\HardwareAgent\desktop\release\PinSeal\pinseal-workbench.exe` |
| **主程序大小** | `4,712,960` bytes（4.49 MB，已嵌入生产 `dist` 前端资产，含强审剩余三项修复） |
| **主程序修改时间** | `2027-01-02 21:38:40` |
| **主程序 SHA-256** | `1834FB79BFFE481C66D885E4B1A014FF5CAF64A8A610B7930B645A5FE54AF5B7` |
| **内置 Sidecar** | `D:\Projects\HardwareAgent\desktop\release\PinSeal\resources\sidecar\pinseal-sidecar\pinseal-sidecar.exe`（`16,258,388` bytes，修改时间 `2027-01-02 21:37:40`，SHA-256 `4762DEFF552BC65D6818110A7DB74572A74F6258DEF4CAC71F11C9814EA45389`） |
| **便携包总大小** | `286,198,748` bytes（`272.94 MB`，含强审剩余三项修复 + P0 矢量页防记忆填充 + 独立设置页） |
| **运行依赖** | 无需安装 Python（依赖系统 WebView2 Runtime）；真机校验自动探测本机 `lceda-pro.exe`（实测 `JLCEDA 4.1.148.7025a4ca`） |

---

## 二、本轮强审剩余三项修复

1. **`vlm_coarse` 引脚计数口径**：
   - [cli.py](file:///D:/Projects/HardwareAgent/src/pinseal/cli.py)：分开比对外围脚数与含 EPAD 总脚数，`56 外围 + EPAD = 57` 不判 `V1_PIN_COUNT_MISMATCH`。
   - [html_builder.py](file:///D:/Projects/HardwareAgent/src/pinseal/report/html_builder.py)：冲突表从 `issue.message` 解析真实双方值（如 `57` vs `52`），禁错显 `57 vs 57`。
   - 回归测试：`test_vlm_coarse_56_peripheral_plus_epad_57_no_conflict_and_conflict_table_real_values`。
2. **STM32 两行合并表头**：
   - [extract_pins.py](file:///D:/Projects/HardwareAgent/src/pinseal/ingest/extract_pins.py)：新增 `_merge_header_rows`，遇 ST 两行合并表头时先查第二行封装子表头按目标封装选列（如 `LQFP48` 第 3 列），再结合第一行定引脚名/复用列；未匹配时仍禁盲抓首列与纯文本回退。
   - 回归测试：`test_two_row_merged_header_selects_lqfp48_col3`。
3. **打开 `.eprj3` 正确语法与实机验证**：
   - [commands.rs](file:///D:/Projects/HardwareAgent/desktop/src-tauri/src/commands.rs)：改为 `lceda-pro.exe open --path <abs> --no-headless --mode offline`（exe 二进制已扫描确认 `--no-headless` 命中 `1`、`localhost:1420` 命中 `0`）。
   - 实机验证：`lceda-pro.exe open --path D:\Projects\HardwareAgent\tmp\desktop_runs\ESP32-S3_20270102_133940\ESP32-S3.eprj3 --no-headless --mode offline` → `ExitCode: 0`，返回 `{"ok":true,"value":{"headless":false,"mode":"OFFLINE","durationMs":558,...}}`。

---

## 三、此前全功能测试整改 + 独立设置页 + P0 生产构建

- **P0 矢量页尺寸防记忆填充**：
  - [vlm_extract.py](file:///D:/Projects/HardwareAgent/src/pinseal/ingest/vlm_extract.py)：`detect_missing_package_fields` 新增 `force_vlm_verify: bool = False`，开启且存在矢量页时强制将 `lead_width`/`lead_length`/`epad_x`/`epad_y` 加入待对账列表（无矢量页仍零触发）。
  - [ingest/__init__.py](file:///D:/Projects/HardwareAgent/src/pinseal/ingest/__init__.py) & [cli.py](file:///D:/Projects/HardwareAgent/src/pinseal/cli.py)：`--use-vlm` 时传入 `force_vlm_vector_check=True`，清掉文本通道未经证实的 EPAD 内存值，必须经 VLM+OCR 三方对账一致（`source="vlm+ocr"`）才可落盘，否则降 L2，禁止凭记忆直通绿屏。
  - 新增回归测试：`test_detect_missing_forces_epad_and_lead_when_use_vlm`、`test_vector_page_text_filled_4mm_triggers_reconcile_and_blocks_memory_green`。
- **P1 四项**：
  - **STM32 多封装合表**：[extract_pins.py](file:///D:/Projects/HardwareAgent/src/pinseal/ingest/extract_pins.py) 遇到显式多封装表头但未命中目标封装列时，清掉 `last_cols` 并跳过纯文本行正则回退，绝不盲抓首列误红；新增回归测试 `test_multi_package_unmatched_skips_text_fallback`。
  - **401 停留建库台**：[App.tsx](file:///D:/Projects/HardwareAgent/desktop/src/App.tsx) 识别 401/403/鉴权失败后停留在建库台展示错误，不跳转红屏审查看板。
  - **打开 `.eprj3` 传离线参数**：[commands.rs](file:///D:/Projects/HardwareAgent/desktop/src-tauri/src/commands.rs) 自动探测 `lceda-pro.exe` 并以 `--mode offline <path>` 打开本地工程（未探测到则回退 `cmd /C start`）。
  - **切页签保留建库台表单状态**：[App.tsx](file:///D:/Projects/HardwareAgent/desktop/src/App.tsx) 保持 `WorkbenchView` 常驻挂载，切换页签仅隐藏显示不重置表单。
- **小项四项**：
  - [audit_report.html.j2](file:///D:/Projects/HardwareAgent/src/pinseal/report/templates/audit_report.html.j2)：冲突表列宽优化；Tier 2 几何实体参数可读化（覆盖率/面积比/宽高比/单格尺寸/`盘中孔`，不再倾倒裸 Python dict），已补回归测试 `test_tier2_geometry_readable_in_audit_report`。
  - [HistoryView.tsx](file:///D:/Projects/HardwareAgent/desktop/src/components/HistoryView.tsx)：历史删除增加行内二次确认（`确认删除` / `取消`）。
  - [WorkbenchView.tsx](file:///D:/Projects/HardwareAgent/desktop/src/components/WorkbenchView.tsx)：拖放/选择新 PDF 或 IR JSON 时直接按文件名更新芯片型号与封装，不再受已有文本阻挡。
- **独立「设置」页 & P0 生产构建**：
  - 左侧导航新增「系统 / 设置」，模型凭据/默认输出目录/Windows DPAPI 说明全部移入 [SettingsView.tsx](file:///D:/Projects/HardwareAgent/desktop/src/components/SettingsView.tsx)，建库台仅保留状态徽章 +「前往设置 →」。
  - `tauri.conf.json` 移除 `devUrl` 与 `beforeDevCommand`，携 `--remap-path-prefix` 执行 `tauri build --no-bundle`。
- **二进制字符串扫描实测**：
  - `localhost:1420` = **`0`**、`127.0.0.1:1420` = **`0`**、`http://localhost` = **`0`**（ASCII & UTF-16LE）
  - 嵌入前端资产：`/assets/index-_9Dvk0ra.js`、`/assets/index-CrHYY0Hb.css` 均已打入 exe
  - 个人路径：`C:\Users\` = **`0`**、`C:/Users/` = **`0`**、`HardwareAgent` = **`0`**（`omen` 13 处均为英文/JS 子串）
- **干净目录冷启动五界面验收**（`tmp\clean_coldstart_test\PinSeal\`，无 Vite/Node/1420 监听，进程零 TCP 连接）：
  - [01_workbench.png](file:///D:/Projects/HardwareAgent/tmp/settings_coldstart_evidence/01_workbench.png)：建库台（仅留状态徽章 +「前往设置 →」入口）
  - [02_audit.png](file:///D:/Projects/HardwareAgent/tmp/settings_coldstart_evidence/02_audit.png)：审查看板空态正常
  - [03_resolve.png](file:///D:/Projects/HardwareAgent/tmp/settings_coldstart_evidence/03_resolve.png)：黄屏裁决空态正常
  - [04_history.png](file:///D:/Projects/HardwareAgent/tmp/settings_coldstart_evidence/04_history.png)：历史记录空态正常（`全部 (0)`）
  - [05_settings.png](file:///D:/Projects/HardwareAgent/tmp/settings_coldstart_evidence/05_settings.png)：独立设置页（双通道凭据 + 默认输出目录 + Windows DPAPI 说明，分区排版留白）

---

## 三、此前强审整改逐项落实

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

- `python -m pytest`（宿主机全量，含真实 `JLCEDA 4.1.148.7025a4ca` 与新增回归测试）→ **`450 passed, 0 failed`**
- `python -m ruff check src tests` → **`All checks passed!`**
- `pnpm --dir desktop exec tsc --noEmit` → **`0 errors`**
- `git diff --name-only -- benchmarks/results/ tests/conftest.py skill/` → **空**（基线红线文件零改动；`src/` 含本轮设计指南挂载与复审整改改动）
