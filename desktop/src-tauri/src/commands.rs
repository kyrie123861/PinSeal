//! Tauri IPC command handlers exposing strictly read-only views and CLI subprocess execution.

use crate::runner::{
    run_build, run_doctor, run_resolve, run_verify, BuildOutcome, BuildRequest, ResolveRequest,
};
use crate::store::{
    delete_history_entry, load_config_view, load_history, save_config, AppConfigUpdate,
    AppConfigView, HistoryRecord,
};
use serde_json::Value;
use std::fs;
use std::path::Path;
use std::process::Command;
use tauri::AppHandle;

#[tauri::command]
pub async fn get_doctor() -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(run_doctor)
        .await
        .map_err(|e| format!("内部线程错误: {e}"))?
}

#[tauri::command]
pub fn get_config() -> Result<AppConfigView, String> {
    load_config_view()
}

#[tauri::command]
pub fn update_config(update: AppConfigUpdate) -> Result<AppConfigView, String> {
    save_config(update)
}

#[tauri::command]
pub fn get_history() -> Result<Vec<HistoryRecord>, String> {
    load_history()
}

#[tauri::command]
pub fn remove_history(id: String) -> Result<Vec<HistoryRecord>, String> {
    delete_history_entry(&id)
}

#[tauri::command]
pub async fn start_build(app: AppHandle, req: BuildRequest) -> Result<BuildOutcome, String> {
    tauri::async_runtime::spawn_blocking(move || run_build(&app, req))
        .await
        .map_err(|e| format!("后台任务失败: {e}"))?
}

#[tauri::command]
pub async fn submit_resolve(app: AppHandle, req: ResolveRequest) -> Result<BuildOutcome, String> {
    tauri::async_runtime::spawn_blocking(move || run_resolve(&app, req))
        .await
        .map_err(|e| format!("后台任务失败: {e}"))?
}

#[tauri::command]
pub async fn run_project_verify(
    eprj3_or_dir: String,
    skip_cli: bool,
    drc: bool,
) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || run_verify(&eprj3_or_dir, skip_cli, drc))
        .await
        .map_err(|e| format!("后台任务失败: {e}"))?
}

#[tauri::command]
pub fn read_text_file(path: String) -> Result<String, String> {
    let p = Path::new(&path);
    if !p.is_file() {
        return Err(format!("文件不存在：{}", path));
    }
    fs::read_to_string(p).map_err(|e| format!("读取文件失败: {e}"))
}

#[tauri::command]
pub fn read_json_file(path: String) -> Result<Value, String> {
    let text = read_text_file(path)?;
    serde_json::from_str(&text).map_err(|e| format!("解析 JSON 失败: {e}"))
}

#[cfg(target_os = "windows")]
fn find_lceda_exe() -> Option<String> {
    let candidates = [
        "D:\\Develop\\Lceda-pro\\lceda-pro.exe",
        "D:\\Develop\\Lceda-pro\\lceda-pro.EXE",
        "C:\\Program Files\\lceda-pro\\lceda-pro.exe",
        "C:\\Program Files (x86)\\lceda-pro\\lceda-pro.exe",
    ];
    for c in candidates {
        if Path::new(c).is_file() {
            return Some(c.to_string());
        }
    }
    if let Ok(local_app) = std::env::var("LOCALAPPDATA") {
        let p = Path::new(&local_app)
            .join("Programs")
            .join("lceda-pro")
            .join("lceda-pro.exe");
        if p.is_file() {
            return Some(p.to_string_lossy().to_string());
        }
    }
    None
}

#[tauri::command]
pub fn open_in_shell(path: String) -> Result<(), String> {
    let p = Path::new(&path);
    if !p.exists() {
        return Err(format!("路径不存在：{path}"));
    }
    #[cfg(target_os = "windows")]
    {
        let win_path = path.replace('/', "\\");
        if p.is_dir() {
            Command::new("explorer")
                .arg(&win_path)
                .spawn()
                .map_err(|e| format!("打开目录失败: {e}"))?;
        } else if win_path.to_lowercase().ends_with(".eprj3") {
            if let Some(lceda_exe) = find_lceda_exe() {
                Command::new(lceda_exe)
                    .args(["open", "--path", &win_path, "--no-headless", "--mode", "offline"])
                    .spawn()
                    .map_err(|e| format!("启动嘉立创离线打开工程失败: {e}"))?;
            } else {
                Command::new("cmd")
                    .args(["/C", "start", "", &win_path])
                    .spawn()
                    .map_err(|e| format!("打开文件失败: {e}"))?;
            }
        } else {
            Command::new("cmd")
                .args(["/C", "start", "", &win_path])
                .spawn()
                .map_err(|e| format!("打开文件失败: {e}"))?;
        }
        return Ok(());
    }
    #[cfg(not(target_os = "windows"))]
    {
        let _ = p;
        Err("当前平台不支持打开路径".into())
    }
}

#[tauri::command]
pub fn reveal_in_folder(path: String) -> Result<(), String> {
    let p = Path::new(&path);
    if !p.exists() {
        return Err(format!("路径不存在：{path}"));
    }
    #[cfg(target_os = "windows")]
    {
        let target = if p.is_dir() {
            path.replace('/', "\\")
        } else {
            format!("/select,{}", path.replace('/', "\\"))
        };
        Command::new("explorer")
            .arg(target)
            .spawn()
            .map_err(|e| format!("打开资源管理器失败: {e}"))?;
        return Ok(());
    }
    #[cfg(not(target_os = "windows"))]
    {
        let _ = p;
        Err("当前平台不支持定位文件".into())
    }
}
