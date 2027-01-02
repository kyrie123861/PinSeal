import { useEffect, useState } from "react";
import { open as openDialog } from "@tauri-apps/plugin-dialog";
import { api } from "../api";
import type { AppConfigView } from "../types";

interface Props {
  config: AppConfigView | null;
  onSaved: (next: AppConfigView) => void;
  expanded: boolean;
  onToggle: () => void;
}

export function ModelConfigPanel({ config, onSaved, expanded, onToggle }: Props) {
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
    const selected = await openDialog({ directory: true, multiple: false, title: "选择默认工程输出目录" });
    if (typeof selected === "string" && selected) {
      setOutputRoot(selected.replace(/\\/g, "/"));
    }
  }

  const textReady = Boolean(config?.text_channel.has_key);
  const vlmReady = Boolean(config?.vlm_channel.has_key && config?.vlm_channel.model);

  return (
    <div className="section-block">
      <div className="section-head">
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <span className="section-label">模型凭据配置</span>
          <span className={`tag ${textReady ? "ok" : ""}`}>
            文本 {textReady ? "已保存" : "未配置"}
          </span>
          <span className={`tag ${vlmReady ? "ok" : ""}`}>
            VLM {vlmReady ? "已保存" : "未配置"}
          </span>
        </div>
        <button type="button" className="btn btn-sm" onClick={onToggle}>
          {expanded ? "收起设置" : "展开设置"}
        </button>
      </div>

      {expanded && (
        <div className="section-body" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          <p className="hint-note">
            凭据仅使用本机 Windows DPAPI 加密保存于 <span className="mono">{config?.config_path || "[USER_HOME]/AppData/Roaming/PinSeal/config.json"}</span>。
            运行 sidecar 时强制剥离系统环境变量（不读 <span className="mono">PINSEAL_*</span> 冒充）；界面仅显示掩码与脱敏目录（<span className="mono">[USER_HOME]</span>），永不回显明文、永不写入日志。
          </p>

          <div className="grid-2">
            {/* Text Channel */}
            <div style={{ border: "1px solid var(--border)", borderRadius: 3, padding: 10, background: "var(--bg)", display: "flex", flexDirection: "column", gap: 8 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <strong style={{ fontSize: 12 }}>文本通道（Channel A）</strong>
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
            <div style={{ border: "1px solid var(--border)", borderRadius: 3, padding: 10, background: "var(--bg)", display: "flex", flexDirection: "column", gap: 8 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <strong style={{ fontSize: 12 }}>VLM 视觉通道（零回退独立配置）</strong>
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

          <div style={{ display: "flex", alignItems: "flex-end", gap: 8 }}>
            <div className="field" style={{ flex: 1 }}>
              <label>默认工程输出根目录</label>
              <input
                className="input"
                value={outputRoot}
                onChange={(e) => setOutputRoot(e.target.value)}
                spellCheck={false}
              />
            </div>
            <button type="button" className="btn" onClick={pickOutputRoot}>
              选择目录
            </button>
            <button type="button" className="btn btn-dark" onClick={handleSave} disabled={saving}>
              {saving ? "保存中..." : "加密保存配置"}
            </button>
          </div>

          {msg && (
            <div
              className={`banner ${msg.kind === "ok" ? "ok" : "fail"}`}
              style={{ marginBottom: 0, padding: "7px 10px" }}
            >
              <div className="banner-text">
                <span className={`lamp ${msg.kind === "ok" ? "lamp-ok" : "lamp-fail"}`} />
                <span>{msg.text}</span>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
