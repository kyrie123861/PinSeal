//! Sidecar subprocess runner for PinSeal desktop workbench.
//!
//! Security & audit invariants:
//! - Always strips ambient `PINSEAL_*` env vars before spawning so the desktop app
//!   never silently borrows environment credentials to fake settings.
//! - Uses `CREATE_NO_WINDOW` on Windows to avoid console window flashing.
//! - Redacts every stdout/stderr line with `redact_text` before logging or emitting.
//! - Never bypasses Exit 2 (L1 hard halt) or Exit 3 (L2 soft halt).

use crate::redact::{redact_secrets_only, redact_text};
use crate::store::{append_history, load_resolved_secrets, HistoryRecord, ResolvedSecrets};
use chrono::Local;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::fs;
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};
use tauri::{AppHandle, Emitter};
use uuid::Uuid;

#[cfg(target_os = "windows")]
use std::os::windows::process::CommandExt;

#[cfg(target_os = "windows")]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

const STRIPPED_ENV_VARS: &[&str] = &[
    "PINSEAL_API_KEY",
    "PINSEAL_BASE_URL",
    "PINSEAL_MODEL",
    "PINSEAL_CHANNEL_B_API_KEY",
    "PINSEAL_CHANNEL_B_BASE_URL",
    "PINSEAL_CHANNEL_B_MODEL",
    "PINSEAL_VLM_API_KEY",
    "PINSEAL_VLM_BASE_URL",
    "PINSEAL_VLM_MODEL",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "DEEPSEEK_API_KEY",
    "DEEPSEEK_BASE_URL",
    "ZHIPU_API_KEY",
    "GEMINI_API_KEY",
];

#[derive(Debug, Clone, Serialize)]
pub struct LogEvent {
    pub time: String,
    pub level: String, // "info" | "warn" | "error" | "ok"
    pub text: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct StageState {
    pub key: String,   // locate | extract | reconcile | geometry | rules | validate
    pub label: String, // 定位 | 提取 | 对账 | 几何 | 规则 | 真机校验
    pub status: String, // pending | active | ok | warn | fail | skipped
    pub note: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct BuildOutcome {
    pub record: HistoryRecord,
    pub stages: Vec<StageState>,
    pub raw_result: Value,
    pub logs: Vec<LogEvent>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct BuildRequest {
    pub mode: String, // "pdf" | "offline_ir"
    pub pdf_path: Option<String>,
    pub ir_path: Option<String>,
    pub truth_path: Option<String>,
    #[serde(default)]
    pub design_guide_paths: Option<Vec<String>>,
    pub chip: String,
    pub package: String,
    pub layers: i32,
    pub density: String,
    pub use_vlm: bool,
    pub validate: bool,
    pub dry_run: bool,
    pub out_dir: Option<String>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ResolveItemInput {
    pub pin_or_field: String,
    pub chosen_value: String,
    pub reviewer_note: String,
    #[serde(default)]
    pub allow_custom: bool,
    pub epad_x: Option<f64>,
    pub epad_y: Option<f64>,
    pub reviewer: Option<String>,
    pub source: Option<String>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ResolveRequest {
    pub parent_id: Option<String>,
    pub ir_path: String,
    pub pending_review_path: String,
    #[serde(default)]
    pub truth_path: Option<String>,
    pub validate: bool,
    pub items: Vec<ResolveItemInput>,
    pub chip: String,
    pub package: String,
    pub layers: i32,
    pub density: String,
}

pub fn initial_stages(offline_ir: bool, validate: bool) -> Vec<StageState> {
    vec![
        StageState {
            key: "locate".into(),
            label: "定位".into(),
            status: if offline_ir { "skipped" } else { "pending" }.into(),
            note: if offline_ir { "离线 IR 模式跳过" } else { "" }.into(),
        },
        StageState {
            key: "extract".into(),
            label: "提取".into(),
            status: if offline_ir { "skipped" } else { "pending" }.into(),
            note: if offline_ir { "离线 IR 模式跳过" } else { "" }.into(),
        },
        StageState {
            key: "reconcile".into(),
            label: "对账".into(),
            status: "pending".into(),
            note: "".into(),
        },
        StageState {
            key: "geometry".into(),
            label: "几何".into(),
            status: "pending".into(),
            note: "".into(),
        },
        StageState {
            key: "rules".into(),
            label: "规则".into(),
            status: "pending".into(),
            note: "".into(),
        },
        StageState {
            key: "validate".into(),
            label: "真机校验".into(),
            status: if validate { "pending" } else { "skipped" }.into(),
            note: if validate { "" } else { "未勾选 --validate" }.into(),
        },
    ]
}

pub fn locate_sidecar_exe() -> Result<PathBuf, String> {
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            candidates.push(dir.join("resources").join("sidecar").join("pinseal-sidecar").join("pinseal-sidecar.exe"));
            candidates.push(dir.join("sidecar").join("pinseal-sidecar").join("pinseal-sidecar.exe"));
            candidates.push(dir.join("pinseal-sidecar").join("pinseal-sidecar.exe"));
            // Dev mode: target/{debug,release}/pinseal-workbench.exe -> ../../resources/sidecar/...
            if let Some(target_dir) = dir.parent() {
                if let Some(tauri_dir) = target_dir.parent() {
                    candidates.push(
                        tauri_dir
                            .join("resources")
                            .join("sidecar")
                            .join("pinseal-sidecar")
                            .join("pinseal-sidecar.exe"),
                    );
                }
            }
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        candidates.push(
            cwd.join("src-tauri")
                .join("resources")
                .join("sidecar")
                .join("pinseal-sidecar")
                .join("pinseal-sidecar.exe"),
        );
        candidates.push(
            cwd.join("desktop")
                .join("src-tauri")
                .join("resources")
                .join("sidecar")
                .join("pinseal-sidecar")
                .join("pinseal-sidecar.exe"),
        );
    }

    for c in &candidates {
        if c.is_file() {
            return Ok(c.clone());
        }
    }
    let searched = candidates
        .iter()
        .map(|p| p.to_string_lossy().replace('\\', "/"))
        .collect::<Vec<_>>()
        .join("; ");
    Err(format!(
        "未找到内置 Python Sidecar 可执行文件（pinseal-sidecar.exe）。已搜索：{searched}"
    ))
}

fn new_clean_command(sidecar: &Path) -> Command {
    let mut cmd = Command::new(sidecar);
    for key in STRIPPED_ENV_VARS {
        cmd.env_remove(key);
    }
    cmd.env("PYTHONUTF8", "1");
    cmd.env("PYTHONIOENCODING", "utf-8");
    cmd.stdout(Stdio::piped());
    cmd.stderr(Stdio::piped());
    cmd.stdin(Stdio::null());
    #[cfg(target_os = "windows")]
    {
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    cmd
}

fn inject_channel_env(cmd: &mut Command, secrets: &ResolvedSecrets, use_vlm: bool) {
    if !secrets.text_api_key.trim().is_empty() {
        cmd.env("PINSEAL_API_KEY", secrets.text_api_key.trim());
    }
    if !secrets.text_base_url.trim().is_empty() {
        cmd.env("PINSEAL_BASE_URL", secrets.text_base_url.trim());
    }
    if !secrets.text_model.trim().is_empty() {
        cmd.env("PINSEAL_MODEL", secrets.text_model.trim());
    }
    if use_vlm {
        if !secrets.vlm_api_key.trim().is_empty() {
            cmd.env("PINSEAL_VLM_API_KEY", secrets.vlm_api_key.trim());
        }
        if !secrets.vlm_base_url.trim().is_empty() {
            cmd.env("PINSEAL_VLM_BASE_URL", secrets.vlm_base_url.trim());
        }
        if !secrets.vlm_model.trim().is_empty() {
            cmd.env("PINSEAL_VLM_MODEL", secrets.vlm_model.trim());
        }
    }
}

fn push_log(app: &AppHandle, logs: &Arc<Mutex<Vec<LogEvent>>>, level: &str, text: String) {
    let ev = LogEvent {
        time: Local::now().format("%H:%M:%S").to_string(),
        level: level.to_string(),
        text,
    };
    if let Ok(mut guard) = logs.lock() {
        guard.push(ev.clone());
    }
    let _ = app.emit("build-log", &ev);
}

fn emit_stages(app: &AppHandle, stages: &[StageState]) {
    let _ = app.emit("build-stage", stages);
}

fn parse_last_json_object(stdout: &str) -> Option<Value> {
    let trimmed = stdout.trim();
    if trimmed.is_empty() {
        return None;
    }
    if let Ok(v) = serde_json::from_str::<Value>(trimmed) {
        if v.is_object() {
            return Some(v);
        }
    }
    // Fallback: locate the outermost JSON object from the first '{' whose parse succeeds.
    for (idx, ch) in trimmed.char_indices() {
        if ch == '{' {
            if let Ok(v) = serde_json::from_str::<Value>(&trimmed[idx..]) {
                if v.is_object() {
                    return Some(v);
                }
            }
        }
    }
    None
}

fn derive_source_label(result: &Value, mode: &str) -> String {
    if let Some(manual) = result.get("manual_epad_fill") {
        if manual.is_object() {
            return "人工补填".to_string();
        }
    }
    if let Some(vlm) = result.get("vlm_ocr_summary") {
        if let Some(src) = vlm.get("source").and_then(|s| s.as_str()) {
            match src {
                "vlm+ocr" => return "vlm+ocr".to_string(),
                "vlm_candidate" => return "视觉候选·待确认".to_string(),
                "manual" => return "人工补填".to_string(),
                "none" | "" => {}
                other => return other.to_string(),
            }
        }
    }
    if mode == "offline_ir" {
        return "离线 IR".to_string();
    }
    if mode == "resolve" {
        return "人工裁决".to_string();
    }
    if result.get("ingest").is_some() {
        return "文本提取".to_string();
    }
    "文本提取".to_string()
}

fn derive_validation_status(result: &Value, validate_requested: bool) -> String {
    if let Some(fv) = result.get("format_validate") {
        if fv.get("skipped").and_then(|b| b.as_bool()) == Some(true) {
            return "SKIPPED_NO_CLI".to_string();
        }
        if fv.get("passed").and_then(|b| b.as_bool()) == Some(true) {
            return "PASSED".to_string();
        }
        if fv.get("passed").and_then(|b| b.as_bool()) == Some(false) {
            return "FAILED".to_string();
        }
    }
    if validate_requested {
        "未完成".to_string()
    } else {
        "未运行".to_string()
    }
}

fn finalize_stages(
    offline_ir: bool,
    validate: bool,
    exit_code: i32,
    result: &Value,
) -> Vec<StageState> {
    let mut stages = initial_stages(offline_ir, validate);
    let status = result
        .get("status")
        .and_then(|s| s.as_str())
        .unwrap_or("");
    let has_vlm = result
        .get("vlm_ocr_summary")
        .and_then(|v| v.get("triggered"))
        .and_then(|b| b.as_bool())
        .unwrap_or(false);
    let vlm_src = result
        .get("vlm_ocr_summary")
        .and_then(|v| v.get("source"))
        .and_then(|s| s.as_str())
        .unwrap_or("");

    let set = |stages: &mut Vec<StageState>, key: &str, st: &str, note: &str| {
        if let Some(item) = stages.iter_mut().find(|x| x.key == key) {
            item.status = st.to_string();
            item.note = note.to_string();
        }
    };

    let first_err_code = result
        .get("errors")
        .and_then(|e| e.as_array())
        .and_then(|arr| arr.first())
        .and_then(|item| item.get("code"))
        .and_then(|s| s.as_str())
        .unwrap_or("");
    let first_err_msg = result
        .get("errors")
        .and_then(|e| e.as_array())
        .and_then(|arr| arr.first())
        .and_then(|item| item.get("message"))
        .and_then(|s| s.as_str())
        .unwrap_or("");
    let is_auth_or_cfg = status == "CONFIG_ERROR"
        || exit_code == 1
        || first_err_code == "AUTH_ERROR"
        || first_err_code == "CONFIG_ERROR"
        || first_err_msg.contains("401")
        || first_err_msg.contains("403")
        || first_err_msg.to_lowercase().contains("unauthorized")
        || first_err_msg.to_lowercase().contains("invalid api key");

    if is_auth_or_cfg {
        let note = if first_err_msg.contains("401") || first_err_msg.to_lowercase().contains("unauthorized") {
            "API 鉴权失败 (401)"
        } else {
            "凭据或配置错误"
        };
        if !offline_ir {
            set(&mut stages, "locate", "fail", note);
            set(&mut stages, "extract", "skipped", "");
            set(&mut stages, "reconcile", "skipped", "");
        } else {
            set(&mut stages, "reconcile", "fail", note);
        }
        set(&mut stages, "geometry", "skipped", "");
        set(&mut stages, "rules", "skipped", "");
        set(&mut stages, "validate", "skipped", "");
        return stages;
    }

    if !offline_ir {
        if status == "INGEST_EXTRACTION_ERROR" || first_err_code == "INGEST_EXTRACTION_ERROR" {
            set(&mut stages, "locate", "ok", "");
            set(&mut stages, "extract", "fail", "提取或 Schema 校验失败");
            set(&mut stages, "reconcile", "skipped", "");
            set(&mut stages, "geometry", "skipped", "");
            set(&mut stages, "rules", "skipped", "");
            set(&mut stages, "validate", "skipped", "");
            return stages;
        }
        set(&mut stages, "locate", "ok", "");
        set(&mut stages, "extract", "ok", "");
    }

    match exit_code {
        0 => {
            let rec_note = if has_vlm {
                format!("VLM+OCR ({})", if vlm_src.is_empty() { "已完成" } else { vlm_src })
            } else {
                "交叉校验通过".into()
            };
            set(&mut stages, "reconcile", "ok", &rec_note);
            set(&mut stages, "geometry", "ok", "IPC-7351B/7525");
            if status == "DRY_RUN_PASSED" {
                set(&mut stages, "rules", "skipped", "dry-run");
                set(&mut stages, "validate", "skipped", "dry-run");
            } else {
                set(&mut stages, "rules", "ok", ".eprj3 已生成");
                if validate {
                    let vs = derive_validation_status(result, true);
                    if vs == "PASSED" {
                        set(&mut stages, "validate", "ok", "0 ERR");
                    } else if vs == "SKIPPED_NO_CLI" {
                        set(&mut stages, "validate", "warn", "SKIPPED_NO_CLI");
                    } else {
                        set(&mut stages, "validate", "warn", &vs);
                    }
                }
            }
        }
        3 => {
            let rec_note = if vlm_src == "vlm_candidate" {
                "视觉候选·待签字"
            } else {
                "L2 软熔断待裁决"
            };
            set(&mut stages, "reconcile", "warn", rec_note);
            set(&mut stages, "geometry", "skipped", "待裁决放行");
            set(&mut stages, "rules", "skipped", "未落盘 .eprj3");
            set(&mut stages, "validate", "skipped", "未落盘 .eprj3");
        }
        2 => {
            if status == "FORMAT_VALIDATE_FAILED" {
                set(&mut stages, "reconcile", "ok", "");
                set(&mut stages, "geometry", "ok", "");
                set(&mut stages, "rules", "fail", "校验失败已清脏");
                set(&mut stages, "validate", "fail", "format validate FAIL");
            } else {
                set(&mut stages, "reconcile", "fail", "L1 硬熔断拦截");
                set(&mut stages, "geometry", "skipped", "熔断阻断");
                set(&mut stages, "rules", "skipped", "零脏文件");
                set(&mut stages, "validate", "skipped", "零脏文件");
            }
        }
        _ => {
            set(&mut stages, "reconcile", "fail", &format!("Exit {exit_code}"));
            set(&mut stages, "geometry", "skipped", "");
            set(&mut stages, "rules", "skipped", "");
            set(&mut stages, "validate", "skipped", "");
        }
    }

    stages
}

fn sanitize_slug(raw: &str) -> String {
    let mut s: String = raw
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || c == '-' || c == '_' {
                c
            } else {
                '_'
            }
        })
        .collect();
    while s.contains("__") {
        s = s.replace("__", "_");
    }
    let trimmed = s.trim_matches('_');
    if trimmed.is_empty() {
        "chip".to_string()
    } else {
        trimmed.to_string()
    }
}

fn execute_sidecar_build(
    app: &AppHandle,
    args: Vec<String>,
    secrets: &ResolvedSecrets,
    use_vlm: bool,
    offline_ir: bool,
    validate: bool,
    out_dir: &Path,
    mode: &str,
    parent_id: Option<String>,
    truth_path_in: Option<String>,
    chip: &str,
    package: &str,
    layers: i32,
    density: &str,
) -> Result<BuildOutcome, String> {
    let sidecar = locate_sidecar_exe()?;
    // Also treat configured non-official relay hosts as redactable in logs.
    let mut extra_secrets = secrets.all_secret_values();
    for raw_url in [&secrets.text_base_url, &secrets.vlm_base_url] {
        let trimmed = raw_url.trim();
        if let Some(after_scheme) = trimmed.split("://").nth(1) {
            let host = after_scheme
                .split('/')
                .next()
                .unwrap_or("")
                .split(':')
                .next()
                .unwrap_or("")
                .to_lowercase();
            let official = [
                "api.openai.com",
                "api.deepseek.com",
                "open.bigmodel.cn",
                "generativelanguage.googleapis.com",
                "dashscope.aliyuncs.com",
                "ark.cn-beijing.volces.com",
                "localhost",
                "127.0.0.1",
            ];
            if host.len() >= 5 && !official.contains(&host.as_str()) {
                extra_secrets.push(host);
            }
        }
    }
    let logs: Arc<Mutex<Vec<LogEvent>>> = Arc::new(Mutex::new(Vec::new()));
    let started = Instant::now();

    fs::create_dir_all(out_dir).map_err(|e| format!("创建输出目录失败: {e}"))?;

    let mut cmd = new_clean_command(&sidecar);
    cmd.args(&args);
    inject_channel_env(&mut cmd, secrets, use_vlm);

    // Log redacted command summary (never secrets).
    let safe_cmd = redact_text(&format!("pinseal {}", args.join(" ")), &extra_secrets);
    push_log(app, &logs, "info", format!("启动内核：{safe_cmd}"));

    let init_st = initial_stages(offline_ir, validate);
    emit_stages(app, &init_st);

    let mut child = cmd
        .spawn()
        .map_err(|e| format!("启动 pinseal-sidecar 失败: {e}"))?;

    let stdout_pipe = child.stdout.take().ok_or("无法获取 sidecar stdout")?;
    let stderr_pipe = child.stderr.take().ok_or("无法获取 sidecar stderr")?;

    let stop_watch = Arc::new(AtomicBool::new(false));
    let stop_watch_t = Arc::clone(&stop_watch);
    let out_dir_watch = out_dir.to_path_buf();
    let app_watch = app.clone();
    let watch_handle = thread::spawn(move || {
        let mut cur = initial_stages(offline_ir, validate);
        if offline_ir {
            if let Some(s) = cur.iter_mut().find(|x| x.key == "reconcile") {
                s.status = "active".into();
            }
        } else if let Some(s) = cur.iter_mut().find(|x| x.key == "locate") {
            s.status = "active".into();
        }
        emit_stages(&app_watch, &cur);

        let mut prev_json = String::new();
        while !stop_watch_t.load(Ordering::Relaxed) {
            let vlm_dir = out_dir_watch.join("vlm_evidence");
            let has_vlm_png = vlm_dir.is_dir()
                && fs::read_dir(&vlm_dir)
                    .map(|it| it.flatten().any(|e| e.path().extension().and_then(|x| x.to_str()) == Some("png")))
                    .unwrap_or(false);
            let has_verify_json = out_dir_watch.join("verification_report.json").is_file();
            let has_manifest = out_dir_watch.join("rules_manifest.json").is_file();
            let has_eprj3 = fs::read_dir(&out_dir_watch)
                .map(|it| it.flatten().any(|e| e.path().extension().and_then(|x| x.to_str()) == Some("eprj3")))
                .unwrap_or(false);

            if !offline_ir && has_vlm_png {
                if let Some(s) = cur.iter_mut().find(|x| x.key == "locate") {
                    s.status = "ok".into();
                }
                if let Some(s) = cur.iter_mut().find(|x| x.key == "extract") {
                    s.status = "ok".into();
                }
                if let Some(s) = cur.iter_mut().find(|x| x.key == "reconcile") {
                    if s.status == "pending" {
                        s.status = "active".into();
                        s.note = "VLM+OCR 对账中".into();
                    }
                }
            }
            if has_verify_json {
                if !offline_ir {
                    for k in ["locate", "extract"] {
                        if let Some(s) = cur.iter_mut().find(|x| x.key == k) {
                            s.status = "ok".into();
                        }
                    }
                }
                if let Some(s) = cur.iter_mut().find(|x| x.key == "reconcile") {
                    if s.status == "pending" || s.status == "active" {
                        s.status = "ok".into();
                    }
                }
                if let Some(s) = cur.iter_mut().find(|x| x.key == "geometry") {
                    if s.status == "pending" {
                        s.status = "active".into();
                    }
                }
            }
            if has_manifest || has_eprj3 {
                if let Some(s) = cur.iter_mut().find(|x| x.key == "geometry") {
                    s.status = "ok".into();
                }
                if let Some(s) = cur.iter_mut().find(|x| x.key == "rules") {
                    s.status = "ok".into();
                }
                if validate {
                    if let Some(s) = cur.iter_mut().find(|x| x.key == "validate") {
                        if s.status == "pending" {
                            s.status = "active".into();
                            s.note = "lceda-pro 校验中".into();
                        }
                    }
                }
            }

            if let Ok(encoded) = serde_json::to_string(&cur) {
                if encoded != prev_json {
                    emit_stages(&app_watch, &cur);
                    prev_json = encoded;
                }
            }
            thread::sleep(Duration::from_millis(400));
        }
    });

    let app_err = app.clone();
    let logs_err = Arc::clone(&logs);
    let secrets_err = extra_secrets.clone();
    let stderr_buf = Arc::new(Mutex::new(String::new()));
    let stderr_buf_t = Arc::clone(&stderr_buf);
    let stderr_handle = thread::spawn(move || {
        let reader = BufReader::new(stderr_pipe);
        for line in reader.lines().map_while(Result::ok) {
            let safe = redact_text(&line, &secrets_err);
            if !safe.trim().is_empty() {
                let lvl = if safe.contains("[ERROR]") || safe.contains("CONFIG_ERROR") {
                    "error"
                } else if safe.contains("[WARNING]") || safe.contains("WARN") {
                    "warn"
                } else {
                    "info"
                };
                push_log(&app_err, &logs_err, lvl, safe.clone());
            }
            if let Ok(mut b) = stderr_buf_t.lock() {
                b.push_str(&safe);
                b.push('\n');
            }
        }
    });

    let stdout_buf = Arc::new(Mutex::new(String::new()));
    let stdout_buf_t = Arc::clone(&stdout_buf);
    let secrets_out = extra_secrets.clone();
    let stdout_handle = thread::spawn(move || {
        let reader = BufReader::new(stdout_pipe);
        for line in reader.lines().map_while(Result::ok) {
            // P0-1: preserve real filesystem paths in stdout JSON (strip secrets/relay hosts only).
            let safe = redact_secrets_only(&line, &secrets_out);
            if let Ok(mut b) = stdout_buf_t.lock() {
                b.push_str(&safe);
                b.push('\n');
            }
        }
    });

    let exit_status = child
        .wait()
        .map_err(|e| format!("等待 sidecar 退出失败: {e}"))?;
    stop_watch.store(true, Ordering::Relaxed);
    let _ = watch_handle.join();
    let _ = stderr_handle.join();
    let _ = stdout_handle.join();

    let exit_code = exit_status.code().unwrap_or(1);
    let raw_stdout = stdout_buf.lock().map(|s| s.clone()).unwrap_or_default();
    let raw_stderr = stderr_buf.lock().map(|s| s.clone()).unwrap_or_default();

    let parsed_json = parse_last_json_object(&raw_stdout)
        .or_else(|| parse_last_json_object(&raw_stderr))
        .unwrap_or_else(|| {
            serde_json::json!({
                "status": if exit_code == 0 { "PASSED" } else { "SIDECAR_ERROR" },
                "exit_code": exit_code,
                "error": redact_text(
                    if raw_stderr.trim().is_empty() { raw_stdout.trim() } else { raw_stderr.trim() },
                    &extra_secrets
                ),
            })
        });

    let status = parsed_json
        .get("status")
        .and_then(|s| s.as_str())
        .unwrap_or(match exit_code {
            0 => "PASSED",
            3 => "REVIEW_REQUIRED",
            2 => "HARD_HALTED",
            _ => "ERROR",
        })
        .to_string();

    let summary_text = redact_text(
        parsed_json
            .get("summary")
            .and_then(|s| s.as_str())
            .or_else(|| parsed_json.get("error").and_then(|s| s.as_str()))
            .unwrap_or(&status),
        &extra_secrets,
    );

    let lvl = match exit_code {
        0 => "ok",
        3 => "warn",
        _ => "error",
    };
    push_log(
        app,
        &logs,
        lvl,
        format!("内核退出：Exit {exit_code} · {status} — {summary_text}"),
    );

    let stages = finalize_stages(offline_ir, validate, exit_code, &parsed_json);
    emit_stages(app, &stages);

    let source_label = derive_source_label(&parsed_json, mode);
    let validation_status = derive_validation_status(&parsed_json, validate);
    let channel_b_mode = parsed_json
        .get("channel_b_mode")
        .and_then(|s| s.as_str())
        .unwrap_or("")
        .to_string();
    let channel_b_coverage = parsed_json
        .get("channel_b_coverage")
        .and_then(|v| v.as_f64());

    let get_str = |k: &str| {
        parsed_json
            .get(k)
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .replace('\\', "/")
    };

    let record = HistoryRecord {
        id: Uuid::new_v4().to_string(),
        parent_id,
        chip: chip.trim().to_string(),
        package: package.trim().to_string(),
        layers,
        density: density.trim().to_uppercase(),
        mode: mode.to_string(),
        timestamp: Local::now().format("%Y-%m-%d %H:%M:%S").to_string(),
        duration_ms: started.elapsed().as_millis() as u64,
        exit_code,
        status,
        source_label,
        channel_b_mode,
        channel_b_coverage,
        validation_status,
        output_dir: out_dir.to_string_lossy().replace('\\', "/"),
        eprj3_path: get_str("eprj3"),
        audit_report_path: get_str("audit_report"),
        report_path: get_str("report_path"),
        ir_path: get_str("ir_path"),
        pending_review_path: get_str("pending_review_path"),
        truth_path: truth_path_in
            .unwrap_or_default()
            .replace('\\', "/"),
        summary: redact_text(&summary_text, &extra_secrets),
    };

    // Only record completed runs into history (never store secrets).
    let _ = append_history(record.clone());

    let final_logs = logs.lock().map(|g| g.clone()).unwrap_or_default();
    Ok(BuildOutcome {
        record,
        stages,
        raw_result: parsed_json,
        logs: final_logs,
    })
}

pub fn run_doctor() -> Result<Value, String> {
    let sidecar = locate_sidecar_exe()?;
    let secrets = load_resolved_secrets().ok();
    let extra = secrets
        .as_ref()
        .map(|s| s.all_secret_values())
        .unwrap_or_default();

    let mut cmd = new_clean_command(&sidecar);
    cmd.arg("doctor");
    let out = cmd
        .output()
        .map_err(|e| format!("运行 pinseal doctor 失败: {e}"))?;
    // P0-1: keep real executable paths in doctor JSON (strip secrets only); redact stderr text.
    let stdout = redact_secrets_only(&String::from_utf8_lossy(&out.stdout), &extra);
    let stderr = redact_text(&String::from_utf8_lossy(&out.stderr), &extra);
    parse_last_json_object(&stdout)
        .ok_or_else(|| format!("doctor 输出无法解析为 JSON（exit {:?}）: {stderr}", out.status.code()))
}

pub fn run_build(app: &AppHandle, req: BuildRequest) -> Result<BuildOutcome, String> {
    let secrets = load_resolved_secrets()?;
    let cfg_disk = crate::store::load_config_disk()?;
    let out_root = PathBuf::from(cfg_disk.output_root);
    let ts = Local::now().format("%Y%m%d_%H%M%S").to_string();
    let chip_slug = sanitize_slug(&req.chip);
    let out_dir = req
        .out_dir
        .as_deref()
        .map(|s| s.trim())
        .filter(|s| !s.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| out_root.join(format!("{chip_slug}_{ts}")));

    let offline_ir = req.mode == "offline_ir";
    let mut args: Vec<String> = Vec::new();
    if offline_ir {
        let ir = req
            .ir_path
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .ok_or("离线 IR 模式必须选择 ChipSpecIR JSON 文件")?;
        args.push("build-from-ir".into());
        args.push("--ir".into());
        args.push(ir.replace('\\', "/"));
        args.push("--out".into());
        args.push(out_dir.to_string_lossy().replace('\\', "/"));
        if let Some(ref truth) = req.truth_path {
            if !truth.trim().is_empty() {
                args.push("--truth".into());
                args.push(truth.trim().replace('\\', "/"));
            }
        }
        args.push("--layers".into());
        args.push(req.layers.to_string());
        args.push("--density".into());
        args.push(req.density.to_uppercase());
    } else {
        let pdf = req
            .pdf_path
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .ok_or("请先拖放或选择 Datasheet PDF 文件")?;
        if req.chip.trim().is_empty() {
            return Err("请填写芯片型号（例如 STM32G431CBT6 或 ESP32-S3）".into());
        }
        if req.package.trim().is_empty() {
            return Err("请选择或填写封装类型（例如 LQFP-48 或 QFN-56）".into());
        }
        if secrets.text_api_key.trim().is_empty() {
            return Err("未配置文本通道 API Key。请在「模型配置」中填入后再开始建库（本应用不读取系统环境变量）。".into());
        }
        if req.use_vlm && (secrets.vlm_api_key.trim().is_empty() || secrets.vlm_model.trim().is_empty()) {
            return Err("已启用 VLM+OCR 对账，但 VLM 通道的 API Key 或模型名未填写（零回退：不复用文本通道凭据）。".into());
        }
        args.push("build".into());
        args.push("--pdf".into());
        args.push(pdf.replace('\\', "/"));
        args.push("--chip".into());
        args.push(req.chip.trim().to_string());
        args.push("--package".into());
        args.push(req.package.trim().to_string());
        args.push("--out".into());
        args.push(out_dir.to_string_lossy().replace('\\', "/"));
        if let Some(ref truth) = req.truth_path {
            if !truth.trim().is_empty() {
                args.push("--truth".into());
                args.push(truth.trim().replace('\\', "/"));
            }
        }
        if let Some(ref guides) = req.design_guide_paths {
            for guide in guides {
                let trimmed = guide.trim();
                if !trimmed.is_empty() {
                    args.push("--design-guide".into());
                    args.push(trimmed.replace('\\', "/"));
                }
            }
        }
        args.push("--layers".into());
        args.push(req.layers.to_string());
        args.push("--density".into());
        args.push(req.density.to_uppercase());
        if req.use_vlm {
            args.push("--use-vlm".into());
        }
    }
    if req.dry_run {
        args.push("--dry-run".into());
    }
    if req.validate {
        args.push("--validate".into());
    }

    execute_sidecar_build(
        app,
        args,
        &secrets,
        req.use_vlm && !offline_ir,
        offline_ir,
        req.validate,
        &out_dir,
        if offline_ir { "offline_ir" } else { "pdf" },
        None,
        req.truth_path.clone(),
        &req.chip,
        &req.package,
        req.layers,
        &req.density,
    )
}

pub fn run_resolve(app: &AppHandle, req: ResolveRequest) -> Result<BuildOutcome, String> {
    let pending_path = PathBuf::from(&req.pending_review_path);
    if !pending_path.is_file() {
        return Err(format!("找不到 pending_review.json：{}", pending_path.display()));
    }
    let ir_path = PathBuf::from(&req.ir_path);
    if !ir_path.is_file() {
        return Err(format!("找不到原始 chip_spec_ir.json：{}", ir_path.display()));
    }

    // Read original pending_review.json strictly preserving ir_sha256, context, and context_sha256.
    let raw_text = fs::read_to_string(&pending_path)
        .map_err(|e| format!("读取 pending_review.json 失败: {e}"))?;
    let mut bundle: Value = serde_json::from_str(&raw_text)
        .map_err(|e| format!("解析 pending_review.json 失败: {e}"))?;

    let adj_array = bundle
        .get_mut("adjudications")
        .and_then(|v| v.as_array_mut())
        .ok_or("pending_review.json 缺少 adjudications 数组")?;

    for item_in in &req.items {
        let mut matched = false;
        for entry in adj_array.iter_mut() {
            let pof = entry
                .get("pin_or_field")
                .and_then(|v| v.as_str())
                .unwrap_or("");
            if pof == item_in.pin_or_field {
                if let Some(obj) = entry.as_object_mut() {
                    obj.insert("chosen_value".into(), Value::String(item_in.chosen_value.clone()));
                    obj.insert("reviewer_note".into(), Value::String(item_in.reviewer_note.clone()));
                    obj.insert("allow_custom".into(), Value::Bool(item_in.allow_custom));
                    if let Some(x) = item_in.epad_x {
                        obj.insert("epad_x".into(), serde_json::json!(x));
                    }
                    if let Some(y) = item_in.epad_y {
                        obj.insert("epad_y".into(), serde_json::json!(y));
                    }
                    if let Some(ref rev) = item_in.reviewer {
                        obj.insert("reviewer".into(), Value::String(rev.clone()));
                    }
                    if let Some(ref src) = item_in.source {
                        obj.insert("source".into(), Value::String(src.clone()));
                    }
                }
                matched = true;
                break;
            }
        }
        if !matched {
            return Err(format!("裁决项 {} 不在原始 pending_review.json 清单中", item_in.pin_or_field));
        }
    }

    // Write adjudication file to a new directory so the original pause snapshot remains intact.
    let cfg_disk = crate::store::load_config_disk()?;
    let out_root = PathBuf::from(cfg_disk.output_root);
    let ts = Local::now().format("%Y%m%d_%H%M%S").to_string();
    let chip_slug = sanitize_slug(&req.chip);
    let out_dir = out_root.join(format!("{chip_slug}_resolved_{ts}"));
    fs::create_dir_all(&out_dir).map_err(|e| format!("创建裁决输出目录失败: {e}"))?;

    let submit_path = out_dir.join("adjudications_submit.json");
    let submit_json =
        serde_json::to_string_pretty(&bundle).map_err(|e| format!("序列化裁决提交文件失败: {e}"))?;
    fs::write(&submit_path, submit_json)
        .map_err(|e| format!("写入 adjudications_submit.json 失败: {e}"))?;

    // Omit --layers so the CLI auto-enforces bound context board_layers.
    // Pass --truth only when no sidecar snapshot (`chip_spec_ir.truth.json`) exists next to ir_path.
    let mut args = vec![
        "build-from-ir".to_string(),
        "--ir".to_string(),
        ir_path.to_string_lossy().replace('\\', "/"),
        "--resolve".to_string(),
        submit_path.to_string_lossy().replace('\\', "/"),
        "--out".to_string(),
        out_dir.to_string_lossy().replace('\\', "/"),
    ];
    let has_truth_sidecar = ir_path
        .parent()
        .map(|d| d.join("chip_spec_ir.truth.json").is_file())
        .unwrap_or(false);
    let carried_truth = if !has_truth_sidecar {
        req.truth_path
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty() && Path::new(s).is_file())
            .map(|s| s.replace('\\', "/"))
    } else {
        None
    };
    if let Some(ref tp) = carried_truth {
        args.push("--truth".to_string());
        args.push(tp.clone());
    }
    if req.validate {
        args.push("--validate".to_string());
    }

    let secrets = load_resolved_secrets().unwrap_or(ResolvedSecrets {
        text_base_url: String::new(),
        text_model: String::new(),
        text_api_key: String::new(),
        vlm_base_url: String::new(),
        vlm_model: String::new(),
        vlm_api_key: String::new(),
    });

    execute_sidecar_build(
        app,
        args,
        &secrets,
        false,
        true,
        req.validate,
        &out_dir,
        "resolve",
        req.parent_id,
        carried_truth.or_else(|| req.truth_path.clone()),
        &req.chip,
        &req.package,
        req.layers,
        &req.density,
    )
}

pub fn run_verify(eprj3_or_dir: &str, skip_cli: bool, drc: bool) -> Result<Value, String> {
    let sidecar = locate_sidecar_exe()?;
    let secrets = load_resolved_secrets().ok();
    let extra = secrets
        .as_ref()
        .map(|s| s.all_secret_values())
        .unwrap_or_default();

    let mut cmd = new_clean_command(&sidecar);
    cmd.arg("verify");
    cmd.arg("--eprj3");
    cmd.arg(eprj3_or_dir.replace('\\', "/"));
    if skip_cli {
        cmd.arg("--skip-cli");
    }
    if drc {
        cmd.arg("--drc");
    }
    let out = cmd
        .output()
        .map_err(|e| format!("运行 pinseal verify 失败: {e}"))?;
    let stdout = redact_secrets_only(&String::from_utf8_lossy(&out.stdout), &extra);
    let stderr = redact_text(&String::from_utf8_lossy(&out.stderr), &extra);
    let mut val = parse_last_json_object(&stdout)
        .ok_or_else(|| format!("verify 输出无法解析为 JSON（exit {:?}）: {stderr}", out.status.code()))?;
    if let Some(obj) = val.as_object_mut() {
        obj.entry("exit_code")
            .or_insert_with(|| Value::from(out.status.code().unwrap_or(2)));
    }
    Ok(val)
}
