//! Local app storage in `%APPDATA%\PinSeal\`:
//! - `config.json`: BaseURL, model names, output root, and DPAPI-encrypted API keys (never plaintext).
//! - `history.json`: Factory-empty run ledger metadata (no sample data, no secrets).

use crate::dpapi::{decrypt_secret, encrypt_secret};
use crate::redact::{mask_key_indicator, mask_user_home_for_display};
use serde::{Deserialize, Serialize};
use std::fs;
use std::path::PathBuf;

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ChannelConfigDisk {
    #[serde(default)]
    pub base_url: String,
    #[serde(default)]
    pub model: String,
    #[serde(default)]
    pub api_key_dpapi: String,
    #[serde(default)]
    pub key_len: usize,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct AppConfigDisk {
    #[serde(default)]
    pub text_channel: ChannelConfigDisk,
    #[serde(default)]
    pub vlm_channel: ChannelConfigDisk,
    #[serde(default)]
    pub output_root: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct ChannelConfigView {
    pub base_url: String,
    pub model: String,
    pub has_key: bool,
    pub key_mask: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct AppConfigView {
    pub text_channel: ChannelConfigView,
    pub vlm_channel: ChannelConfigView,
    pub output_root: String,
    pub config_path: String,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ChannelConfigUpdate {
    pub base_url: String,
    pub model: String,
    /// `None` keeps the existing encrypted key; `Some("")` clears it; `Some(val)` encrypts & replaces it.
    pub api_key: Option<String>,
    #[serde(default)]
    pub clear_key: bool,
}

#[derive(Debug, Clone, Deserialize)]
pub struct AppConfigUpdate {
    pub text_channel: ChannelConfigUpdate,
    pub vlm_channel: ChannelConfigUpdate,
    pub output_root: String,
}

#[derive(Debug, Clone)]
pub struct ResolvedSecrets {
    pub text_base_url: String,
    pub text_model: String,
    pub text_api_key: String,
    pub vlm_base_url: String,
    pub vlm_model: String,
    pub vlm_api_key: String,
}

impl ResolvedSecrets {
    pub fn all_secret_values(&self) -> Vec<String> {
        let mut v = Vec::new();
        if !self.text_api_key.trim().is_empty() {
            v.push(self.text_api_key.trim().to_string());
        }
        if !self.vlm_api_key.trim().is_empty() {
            v.push(self.vlm_api_key.trim().to_string());
        }
        v
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HistoryRecord {
    pub id: String,
    pub parent_id: Option<String>,
    pub chip: String,
    pub package: String,
    pub layers: i32,
    pub density: String,
    pub mode: String, // "pdf" | "offline_ir" | "resolve"
    pub timestamp: String,
    pub duration_ms: u64,
    pub exit_code: i32,
    pub status: String, // "PASSED" | "DRY_RUN_PASSED" | "REVIEW_REQUIRED" | "HARD_HALTED" | "CONFIG_ERROR" | ...
    pub source_label: String, // "vlm+ocr" | "文本" | "人工补填" | "视觉候选·待确认" | "离线 IR" | "—"
    pub channel_b_mode: String,
    pub channel_b_coverage: Option<f64>,
    pub validation_status: String,
    pub output_dir: String,
    pub eprj3_path: String,
    pub audit_report_path: String,
    pub report_path: String,
    pub ir_path: String,
    pub pending_review_path: String,
    #[serde(default)]
    pub truth_path: String,
    pub summary: String,
}

pub fn app_data_dir() -> Result<PathBuf, String> {
    let base = std::env::var_os("PINSEAL_APP_DATA_DIR")
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("APPDATA").map(|p| PathBuf::from(p).join("PinSeal")))
        .ok_or_else(|| "无法解析 APPDATA 配置目录".to_string())?;
    fs::create_dir_all(&base).map_err(|e| format!("创建配置目录失败: {e}"))?;
    Ok(base)
}

pub fn default_output_root() -> PathBuf {
    if let Some(docs) = std::env::var_os("USERPROFILE") {
        PathBuf::from(docs).join("Documents").join("PinSealProjects")
    } else {
        PathBuf::from("PinSealProjects")
    }
}

pub fn config_path() -> Result<PathBuf, String> {
    Ok(app_data_dir()?.join("config.json"))
}

pub fn history_path() -> Result<PathBuf, String> {
    Ok(app_data_dir()?.join("history.json"))
}

pub fn load_config_disk() -> Result<AppConfigDisk, String> {
    let p = config_path()?;
    if !p.is_file() {
        return Ok(AppConfigDisk {
            output_root: default_output_root().to_string_lossy().replace('\\', "/"),
            ..Default::default()
        });
    }
    let raw = fs::read_to_string(&p).map_err(|e| format!("读取配置失败: {e}"))?;
    let mut cfg: AppConfigDisk =
        serde_json::from_str(&raw).map_err(|e| format!("解析配置文件失败: {e}"))?;
    if cfg.output_root.trim().is_empty() {
        cfg.output_root = default_output_root().to_string_lossy().replace('\\', "/");
    }
    Ok(cfg)
}

pub fn load_config_view() -> Result<AppConfigView, String> {
    let disk = load_config_disk()?;
    let p = config_path()?;
    let text_has = !disk.text_channel.api_key_dpapi.trim().is_empty();
    let vlm_has = !disk.vlm_channel.api_key_dpapi.trim().is_empty();
    let real_out = disk.output_root.replace('\\', "/");
    let real_cfg = p.to_string_lossy().replace('\\', "/");
    Ok(AppConfigView {
        text_channel: ChannelConfigView {
            base_url: disk.text_channel.base_url,
            model: disk.text_channel.model,
            has_key: text_has,
            key_mask: mask_key_indicator(text_has, disk.text_channel.key_len),
        },
        vlm_channel: ChannelConfigView {
            base_url: disk.vlm_channel.base_url,
            model: disk.vlm_channel.model,
            has_key: vlm_has,
            key_mask: mask_key_indicator(vlm_has, disk.vlm_channel.key_len),
        },
        // UI-3: never expose full personal home path in settings view.
        output_root: mask_user_home_for_display(&real_out),
        config_path: mask_user_home_for_display(&real_cfg),
    })
}

fn update_channel(
    existing: &ChannelConfigDisk,
    upd: &ChannelConfigUpdate,
) -> Result<ChannelConfigDisk, String> {
    let mut next = ChannelConfigDisk {
        base_url: upd.base_url.trim().to_string(),
        model: upd.model.trim().to_string(),
        api_key_dpapi: existing.api_key_dpapi.clone(),
        key_len: existing.key_len,
    };
    if upd.clear_key {
        next.api_key_dpapi.clear();
        next.key_len = 0;
    } else if let Some(ref new_key) = upd.api_key {
        let trimmed = new_key.trim();
        if !trimmed.is_empty() {
            next.api_key_dpapi = encrypt_secret(trimmed)?;
            next.key_len = trimmed.len();
        }
    }
    Ok(next)
}

pub fn save_config(upd: AppConfigUpdate) -> Result<AppConfigView, String> {
    let existing = load_config_disk()?;
    let trimmed_root = upd.output_root.trim().replace('\\', "/");
    let next_root = if trimmed_root.is_empty() || trimmed_root.contains("[USER_HOME]") {
        // Preserve existing real output_root when user did not replace the masked display string.
        if existing.output_root.trim().is_empty() {
            default_output_root().to_string_lossy().replace('\\', "/")
        } else {
            existing.output_root.clone()
        }
    } else {
        trimmed_root
    };
    let next = AppConfigDisk {
        text_channel: update_channel(&existing.text_channel, &upd.text_channel)?,
        vlm_channel: update_channel(&existing.vlm_channel, &upd.vlm_channel)?,
        output_root: next_root,
    };
    let p = config_path()?;
    let json = serde_json::to_string_pretty(&next).map_err(|e| format!("序列化配置失败: {e}"))?;
    fs::write(&p, json).map_err(|e| format!("写入配置失败: {e}"))?;
    load_config_view()
}

pub fn load_resolved_secrets() -> Result<ResolvedSecrets, String> {
    let disk = load_config_disk()?;
    let text_api_key = if disk.text_channel.api_key_dpapi.trim().is_empty() {
        String::new()
    } else {
        decrypt_secret(&disk.text_channel.api_key_dpapi)?
    };
    let vlm_api_key = if disk.vlm_channel.api_key_dpapi.trim().is_empty() {
        String::new()
    } else {
        decrypt_secret(&disk.vlm_channel.api_key_dpapi)?
    };
    Ok(ResolvedSecrets {
        text_base_url: disk.text_channel.base_url.trim().to_string(),
        text_model: disk.text_channel.model.trim().to_string(),
        text_api_key,
        vlm_base_url: disk.vlm_channel.base_url.trim().to_string(),
        vlm_model: disk.vlm_channel.model.trim().to_string(),
        vlm_api_key,
    })
}

pub fn load_history() -> Result<Vec<HistoryRecord>, String> {
    let p = history_path()?;
    if !p.is_file() {
        // Clean factory default: zero sample data.
        return Ok(Vec::new());
    }
    let raw = fs::read_to_string(&p).map_err(|e| format!("读取历史记录失败: {e}"))?;
    if raw.trim().is_empty() {
        return Ok(Vec::new());
    }
    serde_json::from_str(&raw).map_err(|e| format!("解析历史记录失败: {e}"))
}

pub fn save_history(records: &[HistoryRecord]) -> Result<(), String> {
    let p = history_path()?;
    let json = serde_json::to_string_pretty(records).map_err(|e| format!("序列化历史失败: {e}"))?;
    fs::write(&p, json).map_err(|e| format!("写入历史失败: {e}"))?;
    Ok(())
}

pub fn append_history(record: HistoryRecord) -> Result<(), String> {
    let mut records = load_history().unwrap_or_default();
    records.insert(0, record);
    save_history(&records)
}

pub fn delete_history_entry(id: &str) -> Result<Vec<HistoryRecord>, String> {
    let mut records = load_history().unwrap_or_default();
    records.retain(|r| r.id != id);
    save_history(&records)?;
    Ok(records)
}
