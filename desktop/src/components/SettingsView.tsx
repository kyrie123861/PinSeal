import { useEffect, useState } from "react";
import { open as openDialog } from "@tauri-apps/plugin-dialog";
import { api } from "../api";
import type { AppConfigView } from "../types";

interface Props {
  config: AppConfigView | null;
  onSaved: (next: AppConfigView) => void;
}

export function SettingsView({ config, onSaved }: Props) {
  const [textBase, setTextBase] = useState("");
  const [textModel, setTextModel] = useState("");
  const [textKey, setTextKey] = useState("");
  const [clearTextKey, setClearTextKey] = useState(false);

  const [vlmBase, setVlmBase] = useState("");
  const [vlmModel, setVlmModel] = useState("");
  const [vlmKey, setVlmKey] = useState("");
  const [clearVlmKey, setClearVlmKey] = useState(false);

  const [outputRoot, setOutputRoot] = useState("");
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  useEffect(() => {
    if (!config) return;
    setTextBase(config.text_channel.base_url);
    setTextModel(config.text_channel.model);
    setVlmBase(config.vlm_channel.base_url);
    setVlmModel(config.vlm_channel.model);
    setOutputRoot(config.output_root);
    setTextKey("");
    setVlmKey("");
    setClearTextKey(false);
    setClearVlmKey(false);
  }, [config]);

  async function handleSave() {
    setSaving(true);
    setMsg(null);
    try {
      const updated = await api.updateConfig({
        text_channel: {
          base_url: textBase,
          model: textModel,
          api_key: textKey.trim() ? textKey.trim() : null,
          clear_key: clearTextKey,
        },
        vlm_channel: {
          base_url: vlmBase,
          model: vlmModel,
          api_key: vlmKey.trim() ? vlmKey.trim() : null,
          clear_key: clearVlmKey,
        },
        output_root: outputRoot,
      });
      setTextKey("");
      setVlmKey("");
      setClearTextKey(false);
      setClearVlmKey(false);
      onSaved(updated);
      setMsg({ kind: "ok", text: "已通过 Windows DPAPI 加密保存（Key 永不落明文、不进日志）" });
    } catch (e) {
      setMsg({ kind: "err", text: String(e) });
    } finally {
      setSaving(false);
    }
  }

  async function pickOutputRoot() {
    const selected = await openDialog({
      directory: true,
      multiple: false,
      title: "选择默认工程输出目录",
    });
    if (typeof selected === "string" && selected) {
      setOutputRoot(selected.replace(/\\/g, "/"));
    }
  }

  const textReady = Boolean(config?.text_channel.has_key);
  const vlmReady = Boolean(config?.vlm_channel.has_key && config?.vlm_channel.model);

  return (
    <div className="pane-scroll">
      <div className="settings-container">
        <div className="pane-header">
          <div>
            <h1 className="pane-title">设置</h1>
            <p className="pane-desc">管理双通道模型凭据、默认工程输出目录与本机 Windows DPAPI 加密策略</p>
          </div>
          <button type="button" className="btn btn-dark" onClick={handleSave} disabled={saving}>
            {saving ? "保存中..." : "加密保存配置"}
          </button>
        </div>

        {msg && (
          <div
            className={`banner ${msg.kind === "ok" ? "ok" : "fail"}`}
            style={{ marginBottom: 18, padding: "9px 14px" }}
          >
            <div className="banner-text">
              <span className={`lamp ${msg.kind === "ok" ? "lamp-ok" : "lamp-fail"}`} />
              <span>{msg.text}</span>
            </div>
            <button type="button" className="btn btn-sm" onClick={() => setMsg(null)}>
              关闭
            </button>
          </div>
        )}

        {/* Section 1: Dual-Channel Model Credentials */}
        <section className="section-block settings-section">
          <div className="section-head settings-section-head">
            <span className="section-label">模型凭据（双通道）</span>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <span className={`tag ${textReady ? "ok" : ""}`}>
                文本 {textReady ? "已配置" : "未配置"}
              </span>
              <span className={`tag ${vlmReady ? "ok" : ""}`}>
                VLM {vlmReady ? "已配置" : "未配置"}
              </span>
            </div>
          </div>
          <div className="section-body settings-section-body">
            <div className="grid-2 settings-channel-grid">
              {/* Text Channel */}
              <div className="settings-channel-card">
                <div className="settings-channel-head">
                  <div>
                    <strong className="settings-channel-title">文本通道（Channel A）</strong>
                    <div className="settings-channel-sub">用于数据手册定位、结构化提取与规则整理</div>
                  </div>
                  <span className={`key-status ${textReady && !clearTextKey ? "" : "empty"}`}>
                    {clearTextKey
                      ? "保存时将清除"
                      : textReady
                        ? "● 已加密保存"
                        : "○ 未设置 Key"}
                  </span>
                </div>
                <div className="field">
                  <label>BaseURL</label>
                  <input
                    className="input"
                    value={textBase}
                    onChange={(e) => setTextBase(e.target.value)}
                    placeholder="https://api.openai.com/v1"
                    spellCheck={false}
                  />
                </div>
                <div className="field">
                  <label>模型名</label>
                  <input
                    className="input"
                    value={textModel}
                    onChange={(e) => setTextModel(e.target.value)}
                    placeholder="例如 gpt-4o / deepseek-chat"
                    spellCheck={false}
                  />
                </div>
                <div className="field">
                  <label>API Key（留空保留已存密钥）</label>
                  <div style={{ display: "flex", gap: 6 }}>
                    <input
                      className="input"
                      type="password"
                      autoComplete="off"
                      value={textKey}
                      onChange={(e) => {
                        setTextKey(e.target.value);
                        if (e.target.value) setClearTextKey(false);
                      }}
                      placeholder={
                        config?.text_channel.has_key && !clearTextKey
                          ? config.text_channel.key_mask
                          : "输入 Key（永不回显明文）"
                      }
                    />
                    {config?.text_channel.has_key && (
                      <button
                        type="button"
                        className="btn btn-sm"
                        style={{ height: 30 }}
                        onClick={() => {
                          setClearTextKey((v) => !v);
                          setTextKey("");
                        }}
                      >
                        {clearTextKey ? "撤销" : "清除"}
                      </button>
                    )}
                  </div>
                </div>
              </div>

              {/* VLM Channel */}
              <div className="settings-channel-card">
                <div className="settings-channel-head">
                  <div>
                    <strong className="settings-channel-title">VLM 视觉通道（独立配置）</strong>
                    <div className="settings-channel-sub">用于启用 --use-vlm 三方对账，零回退不复用文本通道</div>
                  </div>
                  <span className={`key-status ${vlmReady && !clearVlmKey ? "" : "empty"}`}>
                    {clearVlmKey
                      ? "保存时将清除"
                      : config?.vlm_channel.has_key
                        ? "● 已加密保存"
                        : "○ 未设置 Key"}
                  </span>
                </div>
                <div className="field">
                  <label>BaseURL</label>
                  <input
                    className="input"
                    value={vlmBase}
                    onChange={(e) => setVlmBase(e.target.value)}
                    placeholder="https://api.openai.com/v1"
                    spellCheck={false}
                  />
                </div>
                <div className="field">
                  <label>模型名</label>
                  <input
                    className="input"
                    value={vlmModel}
                    onChange={(e) => setVlmModel(e.target.value)}
                    placeholder="例如 gpt-4o / qwen-vl-max"
                    spellCheck={false}
                  />
                </div>
                <div className="field">
                  <label>API Key（留空保留已存密钥）</label>
                  <div style={{ display: "flex", gap: 6 }}>
                    <input
                      className="input"
                      type="password"
                      autoComplete="off"
                      value={vlmKey}
                      onChange={(e) => {
                        setVlmKey(e.target.value);
                        if (e.target.value) setClearVlmKey(false);
                      }}
                      placeholder={
                        config?.vlm_channel.has_key && !clearVlmKey
                          ? config.vlm_channel.key_mask
                          : "输入 VLM Key（永不回显明文）"
                      }
                    />
                    {config?.vlm_channel.has_key && (
                      <button
                        type="button"
                        className="btn btn-sm"
                        style={{ height: 30 }}
                        onClick={() => {
                          setClearVlmKey((v) => !v);
                          setVlmKey("");
                        }}
                      >
                        {clearVlmKey ? "撤销" : "清除"}
                      </button>
                    )}
                  </div>
                </div>
              </div>
            </div>
          </div>
        </section>

        {/* Section 2: Default Output Directory */}
        <section className="section-block settings-section">
          <div className="section-head settings-section-head">
            <span className="section-label">默认输出目录</span>
            <span className="mono" style={{ fontSize: 11, color: "var(--txt-3)" }}>
              支持 [USER_HOME] 脱敏显示
            </span>
          </div>
          <div className="section-body settings-section-body">
            <div style={{ display: "flex", alignItems: "flex-end", gap: 10 }}>
              <div className="field" style={{ flex: 1 }}>
                <label>默认工程输出根目录</label>
                <input
                  className="input"
                  value={outputRoot}
                  onChange={(e) => setOutputRoot(e.target.value)}
                  placeholder="[USER_HOME]/Documents/PinSealProjects"
                  spellCheck={false}
                />
              </div>
              <button type="button" className="btn" onClick={pickOutputRoot}>
                选择目录
              </button>
            </div>
            <p className="hint-note" style={{ marginTop: 10 }}>
              每次建库产物（<span className="mono">.eprj3</span>、<span className="mono">audit_report.html</span>、<span className="mono">chip_spec_ir.json</span>）将按芯片名与时间戳归档于此目录下；保存时保留真实磁盘路径不被占位符覆盖。
            </p>
          </div>
        </section>

        {/* Section 3: DPAPI Security Notice */}
        <section className="section-block settings-section" style={{ marginBottom: 0 }}>
          <div className="section-head settings-section-head">
            <span className="section-label">加密与隐私说明（WINDOWS DPAPI）</span>
            <span className="tag ok">本机用户态绑定</span>
          </div>
          <div className="section-body settings-section-body">
            <div className="settings-dpapi-grid">
              <div className="settings-dpapi-item">
                <div className="settings-dpapi-label">配置文件路径（已脱敏）</div>
                <div className="mono settings-dpapi-val">
                  {config?.config_path || "[USER_HOME]/AppData/Roaming/PinSeal/config.json"}
                </div>
              </div>
              <div className="settings-dpapi-item">
                <div className="settings-dpapi-label">密钥存储与回显</div>
                <div className="settings-dpapi-val">
                  API Key 仅使用本机 Windows DPAPI 加密落盘，界面仅显示掩码，永不回显明文、永不写入日志。
                </div>
              </div>
              <div className="settings-dpapi-item">
                <div className="settings-dpapi-label">Sidecar 环境变量隔离</div>
                <div className="settings-dpapi-val">
                  运行时强制剥离系统环境变量（不读取 <span className="mono">PINSEAL_*</span> 冒充），仅传入当前加密配置解密后的内存凭据。
                </div>
              </div>
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}
