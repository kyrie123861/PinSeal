import { useEffect, useRef, useState } from "react";
import { open as openDialog } from "@tauri-apps/plugin-dialog";
import { getCurrentWebviewWindow } from "@tauri-apps/api/webviewWindow";
import { exitBadgeClass, lampClassForExit, verdictText } from "../api";
import type {
  AppConfigView,
  BuildOutcome,
  HistoryRecord,
  LogEvent,
  StageState,
} from "../types";
import { DEFAULT_STAGES, PipelineBar } from "./PipelineBar";

interface Props {
  config: AppConfigView | null;
  onGoSettings: () => void;
  running: boolean;
  stages: StageState[];
  logs: LogEvent[];
  lastOutcome: BuildOutcome | null;
  onStartBuild: (req: {
    mode: "pdf" | "offline_ir";
    pdf_path: string | null;
    ir_path: string | null;
    truth_path: string | null;
    design_guide_paths?: string[];
    chip: string;
    package: string;
    layers: number;
    density: string;
    use_vlm: boolean;
    validate: boolean;
    dry_run: boolean;
  }) => void;
  onOpenAudit: (rec: HistoryRecord) => void;
  onOpenResolve: (rec: HistoryRecord) => void;
  onClearLogs: () => void;
}

const PACKAGE_PRESETS = [
  "LQFP-48",
  "QFN-56",
  "WQFN-24",
  "LQFP-64",
  "LQFP-100",
  "QFN-32",
  "QFN-48",
  "TSSOP-20",
  "SOIC-8",
];

export function WorkbenchView({
  config,
  onGoSettings,
  running,
  stages,
  logs,
  lastOutcome,
  onStartBuild,
  onOpenAudit,
  onOpenResolve,
  onClearLogs,
}: Props) {
  const [mode, setMode] = useState<"pdf" | "offline_ir">("pdf");
  const [pdfPath, setPdfPath] = useState("");
  const [irPath, setIrPath] = useState("");
  const [truthPath, setTruthPath] = useState("");
  const [designGuidePaths, setDesignGuidePaths] = useState<string[]>([]);
  const [chip, setChip] = useState("");
  const [pkg, setPkg] = useState("");
  const [layers, setLayers] = useState<number>(4);
  const [density, setDensity] = useState("B");
  const [useVlm, setUseVlm] = useState(false);
  const [validate, setValidate] = useState(true);
  const [dryRun, setDryRun] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [formError, setFormError] = useState("");
  const logEndRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (logEndRef.current) {
      logEndRef.current.scrollIntoView({ block: "end" });
    }
  }, [logs.length]);

  useEffect(() => {
    let unlisten: (() => void) | null = null;
    (async () => {
      try {
        const win = getCurrentWebviewWindow();
        unlisten = await win.onDragDropEvent((event) => {
          if (event.payload.type === "over" || event.payload.type === "enter") {
            setDragging(true);
          } else if (event.payload.type === "leave") {
            setDragging(false);
          } else if (event.payload.type === "drop") {
            setDragging(false);
            const first = event.payload.paths?.[0];
            if (!first) return;
            const norm = first.replace(/\\/g, "/");
            const lower = norm.toLowerCase();
            if (lower.endsWith(".pdf")) {
              setMode("pdf");
              setPdfPath(norm);
              setFormError("");
              const name = (norm.split("/").pop() || "").toLowerCase();
              if (name.includes("stm32g431")) {
                setChip("STM32G431CBT6");
                setPkg("LQFP-48");
              } else if (name.includes("esp32-s3") || name.includes("esp32s3")) {
                setChip("ESP32-S3");
                setPkg("QFN-56");
              } else if (name.includes("bq25895")) {
                setChip("BQ25895");
                setPkg("WQFN-24");
              }
            } else if (lower.endsWith(".json")) {
              setMode("offline_ir");
              setIrPath(norm);
              setFormError("");
              const base = norm.split("/").pop() || "offline_chip";
              setChip(base.replace(/\.json$/i, ""));
            } else {
              setFormError("仅支持拖放 .pdf 数据手册或 .json 离线 IR 文件");
            }
          }
        });
      } catch {
        // Ignore when running outside Tauri webview (e.g. browser preview).
      }
    })();
    return () => {
      if (unlisten) unlisten();
    };
  }, []);

  async function pickPdf() {
    const selected = await openDialog({
      multiple: false,
      title: "选择原厂芯片 Datasheet PDF",
      filters: [{ name: "PDF 数据手册", extensions: ["pdf"] }],
    });
    if (typeof selected === "string" && selected) {
      const norm = selected.replace(/\\/g, "/");
      setPdfPath(norm);
      setFormError("");
      const name = (norm.split("/").pop() || "").toLowerCase();
      if (name.includes("stm32g431")) {
        setChip("STM32G431CBT6");
        setPkg("LQFP-48");
      } else if (name.includes("esp32-s3") || name.includes("esp32s3")) {
        setChip("ESP32-S3");
        setPkg("QFN-56");
      } else if (name.includes("bq25895")) {
        setChip("BQ25895");
        setPkg("WQFN-24");
      }
    }
  }

  async function pickIr() {
    const selected = await openDialog({
      multiple: false,
      title: "选择离线 ChipSpecIR JSON",
      filters: [{ name: "JSON", extensions: ["json"] }],
    });
    if (typeof selected === "string" && selected) {
      setIrPath(selected.replace(/\\/g, "/"));
      setFormError("");
      const base = selected.replace(/\\/g, "/").split("/").pop() || "offline_chip";
      setChip(base.replace(/\.json$/i, ""));
    }
  }

  async function pickTruth() {
    const selected = await openDialog({
      multiple: false,
      title: "选择可选原厂真值 JSON / CubeMX XML",
      filters: [{ name: "真值文件", extensions: ["json", "xml"] }],
    });
    if (typeof selected === "string" && selected) {
      setTruthPath(selected.replace(/\\/g, "/"));
    }
  }

  async function pickDesignGuides() {
    const selected = await openDialog({
      multiple: true,
      title: "选择可选配套设计指南 PDF（支持多选）",
      filters: [{ name: "设计指南 PDF", extensions: ["pdf"] }],
    });
    if (!selected) return;
    const items = (Array.isArray(selected) ? selected : [selected])
      .map((s) => s.replace(/\\/g, "/"))
      .filter(Boolean);
    if (items.length) {
      setDesignGuidePaths((prev) => Array.from(new Set([...prev, ...items])));
    }
  }

  function removeDesignGuide(target: string) {
    setDesignGuidePaths((prev) => prev.filter((p) => p !== target));
  }

  function handleSubmit() {
    setFormError("");
    if (mode === "pdf") {
      if (!pdfPath.trim()) {
        setFormError("请先拖放或选择 Datasheet PDF 文件");
        return;
      }
      if (!chip.trim()) {
        setFormError("请填写芯片型号");
        return;
      }
      if (!pkg.trim()) {
        setFormError("请选择封装类型");
        return;
      }
      if (!config?.text_channel.has_key) {
        setFormError("未配置文本通道 API Key，请先前往左侧「设置」页面填写并加密保存");
        return;
      }
      if (useVlm && (!config?.vlm_channel.has_key || !config?.vlm_channel.model)) {
        setFormError("已勾选 VLM+OCR 对账，请先前往左侧「设置」页面补齐 VLM 通道的 API Key 与模型名");
        return;
      }
    } else if (!irPath.trim()) {
      setFormError("请选择 ChipSpecIR JSON 文件");
      return;
    }

    onStartBuild({
      mode,
      pdf_path: mode === "pdf" ? pdfPath.trim() : null,
      ir_path: mode === "offline_ir" ? irPath.trim() : null,
      truth_path: truthPath.trim() || null,
      design_guide_paths: mode === "pdf" ? designGuidePaths : [],
      chip: chip.trim() || "offline_chip",
      package: pkg.trim() || "AUTO",
      layers,
      density,
      use_vlm: mode === "pdf" && useVlm,
      validate,
      dry_run: dryRun,
    });
  }

  async function copyLogs() {
    const text = logs.map((l) => `[${l.time}] ${l.text}`).join("\n");
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      // ignore clipboard error
    }
  }

  const activeStages = stages.length ? stages : DEFAULT_STAGES;
  const lastRec = lastOutcome?.record ?? null;
  const textReady = Boolean(config?.text_channel.has_key);
  const vlmReady = Boolean(config?.vlm_channel.has_key && config?.vlm_channel.model);

  return (
    <div className="pane-scroll">
      <div className="pane-header">
        <div>
          <h1 className="pane-title">建库台</h1>
          <p className="pane-desc">拖放数据手册 PDF，经内核 CLI 同一审计链完成定位、提取、对账、求解与校验</p>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <div className="seg-group" role="tablist" aria-label="输入模式">
            <button
              type="button"
              className={`seg-btn ${mode === "pdf" ? "active" : ""}`}
              onClick={() => setMode("pdf")}
              disabled={running}
            >
              PDF 建库
            </button>
            <button
              type="button"
              className={`seg-btn ${mode === "offline_ir" ? "active" : ""}`}
              onClick={() => setMode("offline_ir")}
              disabled={running}
            >
              离线 IR
            </button>
          </div>
          <button
            type="button"
            className="btn btn-primary"
            onClick={handleSubmit}
            disabled={running}
            id="btn-start-build"
          >
            {running ? "建库运行中..." : "开始建库"}
          </button>
        </div>
      </div>

      {/* Stage Pipeline */}
      <div style={{ marginBottom: 14 }}>
        <PipelineBar stages={activeStages} />
      </div>

      {lastRec && !running && (
        <div className={`banner ${exitBadgeClass(lastRec.exit_code)}`}>
          <div className="banner-text">
            <span className={`lamp ${lampClassForExit(lastRec.exit_code)}`} />
            <strong>{lastRec.chip}</strong>
            <span className={`code-badge ${exitBadgeClass(lastRec.exit_code)}`}>
              Exit {lastRec.exit_code} · {verdictText(lastRec.exit_code, lastRec.status)}
            </span>
            <span className="tag">{lastRec.source_label}</span>
            <span style={{ color: "var(--txt-2)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
              {lastRec.summary}
            </span>
          </div>
          <div className="banner-actions">
            {lastRec.audit_report_path && (
              <button type="button" className="btn btn-sm" onClick={() => onOpenAudit(lastRec)}>
                查看审查看板
              </button>
            )}
            {lastRec.exit_code === 3 && lastRec.pending_review_path && (
              <button type="button" className="btn btn-sm btn-primary" onClick={() => onOpenResolve(lastRec)}>
                前往黄屏裁决 →
              </button>
            )}
          </div>
        </div>
      )}

      {formError && (
        <div className="banner fail">
          <div className="banner-text">
            <span className="lamp lamp-fail" />
            <span>{formError}</span>
          </div>
          <button type="button" className="btn btn-sm" onClick={() => setFormError("")}>
            知道了
          </button>
        </div>
      )}

      <div className="wb-grid">
        {/* Left column: Input + Parameters + Credentials */}
        <div style={{ minWidth: 0 }}>
          <div className="section-block">
            <div className="section-head">
              <span className="section-label">
                {mode === "pdf" ? "输入数据手册 (DATASHEET PDF)" : "离线 IR 输入 (build-from-ir)"}
              </span>
              <span className="mono" style={{ fontSize: 11, color: "var(--txt-3)" }}>
                支持拖放文件
              </span>
            </div>
            <div className="section-body" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              {mode === "pdf" ? (
                <div className={`dropzone ${dragging ? "dragging" : ""} ${pdfPath ? "filled" : ""}`}>
                  <div className="dropzone-main">
                    <div className="dropzone-title">
                      {pdfPath ? pdfPath.split("/").pop() : "将 Datasheet PDF 拖放到此处"}
                    </div>
                    <div className="dropzone-sub" title={pdfPath}>
                      {pdfPath || "未选择文件 · 点击右侧按钮浏览本地 PDF"}
                    </div>
                  </div>
                  <button type="button" className="btn" onClick={pickPdf} disabled={running}>
                    选择 PDF
                  </button>
                </div>
              ) : (
                <div className={`dropzone ${dragging ? "dragging" : ""} ${irPath ? "filled" : ""}`}>
                  <div className="dropzone-main">
                    <div className="dropzone-title">
                      {irPath ? irPath.split("/").pop() : "选择或拖放 ChipSpecIR JSON 文件"}
                    </div>
                    <div className="dropzone-sub" title={irPath}>
                      {irPath || "离线零费用复现模式，直连 pinseal build-from-ir"}
                    </div>
                  </div>
                  <button type="button" className="btn" onClick={pickIr} disabled={running}>
                    选择 IR JSON
                  </button>
                </div>
              )}

              {mode === "pdf" && (
                <div className="field">
                  <label>可选设计指南 PDF（可多选 · <span className="mono">--design-guide</span>）</label>
                  <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
                    <button type="button" className="btn btn-sm" style={{ height: 30 }} onClick={pickDesignGuides} disabled={running}>
                      + 添加设计指南
                    </button>
                    {designGuidePaths.length === 0 ? (
                      <span style={{ fontSize: 12, color: "var(--txt-3)" }}>
                        未挂载（与无指南行为完全一致）；可挂载硬件设计指南 / 应用笔记以提升布局、电源与热设计规则召回
                      </span>
                    ) : (
                      designGuidePaths.map((gp) => (
                        <span key={gp} className="tag" title={gp} style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                          <span>{gp.split("/").pop()}</span>
                          <button
                            type="button"
                            onClick={() => removeDesignGuide(gp)}
                            disabled={running}
                            style={{ border: "none", background: "transparent", cursor: "pointer", padding: 0, color: "var(--txt-2)" }}
                            aria-label={`移除 ${gp}`}
                          >
                            ×
                          </button>
                        </span>
                      ))
                    )}
                    {designGuidePaths.length > 0 && (
                      <button type="button" className="btn btn-sm" style={{ height: 26 }} onClick={() => setDesignGuidePaths([])} disabled={running}>
                        清空
                      </button>
                    )}
                  </div>
                </div>
              )}

              <div className="grid-2">
                <div className="field">
                  <label>
                    芯片型号 {mode === "pdf" && <span className="req">*</span>}
                  </label>
                  <input
                    className="input"
                    value={chip}
                    onChange={(e) => setChip(e.target.value)}
                    placeholder="输入芯片型号"
                    disabled={running}
                  />
                </div>
                <div className="field">
                  <label>
                    封装类型 {mode === "pdf" && <span className="req">*</span>}
                  </label>
                  <input
                    className="input"
                    list="package-presets"
                    value={pkg}
                    onChange={(e) => setPkg(e.target.value)}
                    placeholder="选择或输入封装类型"
                    disabled={running}
                  />
                  <datalist id="package-presets">
                    {PACKAGE_PRESETS.map((p) => (
                      <option key={p} value={p} />
                    ))}
                  </datalist>
                </div>
              </div>

              <div className="grid-3">
                <div className="field">
                  <label>目标板层</label>
                  <div className="seg-group">
                    {[2, 4, 6].map((l) => (
                      <button
                        key={l}
                        type="button"
                        className={`seg-btn ${layers === l ? "active" : ""}`}
                        onClick={() => setLayers(l)}
                        disabled={running}
                      >
                        {l}L
                      </button>
                    ))}
                  </div>
                </div>
                <div className="field">
                  <label>IPC 密度等级</label>
                  <div className="seg-group">
                    {["A", "B", "C"].map((d) => (
                      <button
                        key={d}
                        type="button"
                        className={`seg-btn ${density === d ? "active" : ""}`}
                        onClick={() => setDensity(d)}
                        disabled={running}
                      >
                        {d}
                      </button>
                    ))}
                  </div>
                </div>
                <div className="field">
                  <label>可选真值表</label>
                  <div style={{ display: "flex", gap: 6 }}>
                    <input
                      className="input"
                      value={truthPath ? truthPath.split("/").pop() : ""}
                      placeholder="无（可选）"
                      readOnly
                      title={truthPath}
                    />
                    <button type="button" className="btn btn-sm" style={{ height: 30 }} onClick={pickTruth} disabled={running}>
                      选文件
                    </button>
                    {truthPath && (
                      <button type="button" className="btn btn-sm" style={{ height: 30 }} onClick={() => setTruthPath("")} disabled={running}>
                        清
                      </button>
                    )}
                  </div>
                </div>
              </div>

              <div style={{ display: "flex", flexWrap: "wrap", gap: 18, paddingTop: 2 }}>
                {mode === "pdf" && (
                  <label className="checkbox-row">
                    <input
                      type="checkbox"
                      checked={useVlm}
                      onChange={(e) => setUseVlm(e.target.checked)}
                      disabled={running}
                    />
                    <span>启用 VLM+OCR 三方对账（<span className="mono">--use-vlm</span>）</span>
                  </label>
                )}
                <label className="checkbox-row">
                  <input
                    type="checkbox"
                    checked={validate}
                    onChange={(e) => setValidate(e.target.checked)}
                    disabled={running}
                  />
                  <span>生成后执行真机校验（<span className="mono">--validate</span>）</span>
                </label>
                <label className="checkbox-row">
                  <input
                    type="checkbox"
                    checked={dryRun}
                    onChange={(e) => setDryRun(e.target.checked)}
                    disabled={running}
                  />
                  <span>仅校验预演（<span className="mono">--dry-run</span>）</span>
                </label>
              </div>
            </div>
          </div>

          <div className="section-block" style={{ marginBottom: 0 }}>
            <div className="section-head" style={{ borderBottom: "none" }}>
              <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                <span className="section-label">模型凭据</span>
                <span className={`tag ${textReady ? "ok" : ""}`}>
                  文本 {textReady ? "已配置" : "未配置"}
                </span>
                <span className={`tag ${vlmReady ? "ok" : ""}`}>
                  VLM {vlmReady ? "已配置" : "未配置"}
                </span>
              </div>
              <button type="button" className="btn btn-sm" onClick={onGoSettings}>
                前往设置 →
              </button>
            </div>
          </div>
        </div>

        {/* Right column: Real-time log stream */}
        <div className="section-block" style={{ marginBottom: 0 }}>
          <div className="section-head">
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <span className="section-label">实时日志流（已脱敏）</span>
              <span className="tag">{logs.length} 行</span>
            </div>
            <div style={{ display: "flex", gap: 6 }}>
              <button type="button" className="btn btn-sm" onClick={copyLogs} disabled={!logs.length}>
                复制
              </button>
              <button type="button" className="btn btn-sm" onClick={onClearLogs} disabled={running || !logs.length}>
                清空
              </button>
            </div>
          </div>
          <div className="section-body">
            <div className="log-box" role="log" aria-live="polite">
              {logs.length === 0 ? (
                <div style={{ color: "var(--txt-3)" }}>
                  等待任务启动。sidecar 的 stdout / stderr 将经密钥脱敏后实时输出于此。
                </div>
              ) : (
                logs.map((line, idx) => (
                  <div key={idx} className={`log-line ${line.level}`}>
                    <span className="log-time">{line.time}</span>
                    {line.text}
                  </div>
                ))
              )}
              <div ref={logEndRef} />
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
