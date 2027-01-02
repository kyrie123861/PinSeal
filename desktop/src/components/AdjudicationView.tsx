import { useEffect, useState } from "react";
import { api } from "../api";
import type {
  HistoryRecord,
  PendingAdjudicationItem,
  PendingReviewBundle,
  ResolveItemInput,
} from "../types";

interface Props {
  record: HistoryRecord | null;
  submitting: boolean;
  onSubmitResolve: (req: {
    parent_id: string | null;
    ir_path: string;
    pending_review_path: string;
    truth_path?: string | null;
    validate: boolean;
    items: ResolveItemInput[];
    chip: string;
    package: string;
    layers: number;
    density: string;
  }) => Promise<void>;
  onGoAudit: () => void;
}

interface ItemDraft {
  pin_or_field: string;
  code: string;
  message: string;
  suggestion: string;
  candidates: string[];
  candidate_label?: string;
  chosen_value: string;
  allow_custom: boolean;
  reviewer_note: string;
  epad_x: string;
  epad_y: string;
  reviewer: string;
  source: string;
  ack_checked: boolean;
}

function formatDimInput(val: PendingAdjudicationItem["epad_x"]): string {
  if (val === null || val === undefined) return "";
  if (typeof val === "number") return Number.isFinite(val) ? String(val) : "";
  if (typeof val === "object" && typeof val.nom_mm === "number" && Number.isFinite(val.nom_mm)) {
    return String(val.nom_mm);
  }
  return "";
}

function toDraft(item: PendingAdjudicationItem): ItemDraft {
  return {
    pin_or_field: item.pin_or_field || "",
    code: item.code || "",
    message: item.message || "",
    suggestion: item.suggestion || "",
    candidates: item.candidates || [],
    candidate_label: item.candidate_label,
    chosen_value: item.chosen_value || (item.candidates?.[0] ?? ""),
    allow_custom: Boolean(item.allow_custom),
    reviewer_note: item.reviewer_note || "",
    epad_x: formatDimInput(item.epad_x),
    epad_y: formatDimInput(item.epad_y),
    reviewer: item.reviewer || "",
    source: item.source || "",
    ack_checked: false,
  };
}

export function AdjudicationView({
  record,
  submitting,
  onSubmitResolve,
  onGoAudit,
}: Props) {
  const [bundle, setBundle] = useState<PendingReviewBundle | null>(null);
  const [drafts, setDrafts] = useState<ItemDraft[]>([]);
  const [validate, setValidate] = useState(true);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState("");

  useEffect(() => {
    setBundle(null);
    setDrafts([]);
    setErr("");
    if (!record || record.exit_code !== 3 || !record.pending_review_path) {
      return;
    }
    let alive = true;
    setLoading(true);
    api
      .readJsonFile<PendingReviewBundle>(record.pending_review_path)
      .then((data) => {
        if (!alive) return;
        setBundle(data);
        setDrafts((data.adjudications || []).map(toDraft));
      })
      .catch((e) => {
        if (alive) setErr(String(e));
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [record]);

  function updateDraft(idx: number, patch: Partial<ItemDraft>) {
    setDrafts((prev) => prev.map((d, i) => (i === idx ? { ...d, ...patch } : d)));
  }

  async function handleSubmit() {
    if (!record || !bundle) return;
    setErr("");
    const items: ResolveItemInput[] = [];

    for (const d of drafts) {
      const isEpad = d.code === "V4_EPAD_DIMS_MISSING" || d.pin_or_field === "EPAD_DIMS";
      const isChannelAck = d.code === "V3_CHANNEL_B_DEGRADED" || d.pin_or_field === "CHANNEL_B_COVERAGE";

      if (isEpad) {
        const x = Number(d.epad_x);
        const y = Number(d.epad_y);
        if (!Number.isFinite(x) || x <= 0 || !Number.isFinite(y) || y <= 0) {
          setErr("EPAD 尺寸 epad_x 与 epad_y 必须为大于 0 的数字（mm）");
          return;
        }
        if (!d.reviewer.trim()) {
          setErr("EPAD 人工裁决必须填写签字人（reviewer）");
          return;
        }
        if (!d.source.trim()) {
          setErr("EPAD 人工裁决必须填写数据来源说明（source）");
          return;
        }
        items.push({
          pin_or_field: d.pin_or_field,
          chosen_value: d.chosen_value.trim() || `${x}x${y}`,
          reviewer_note: d.reviewer_note.trim() || `签字人 ${d.reviewer.trim()} 确认 EPAD ${x}×${y} mm`,
          allow_custom: false,
          epad_x: x,
          epad_y: y,
          reviewer: d.reviewer.trim(),
          source: d.source.trim(),
        });
      } else if (isChannelAck) {
        if (!d.ack_checked) {
          setErr("请先勾选确认接受通道 B 覆盖率降级声明（ACK_CHANNEL_B_DEGRADED）");
          return;
        }
        if (!d.reviewer_note.trim()) {
          setErr("通道 B 降级放行必须填写签字备注（reviewer_note）");
          return;
        }
        items.push({
          pin_or_field: d.pin_or_field,
          chosen_value: "ACK_CHANNEL_B_DEGRADED",
          reviewer_note: d.reviewer_note.trim(),
          allow_custom: false,
        });
      } else {
        if (!d.chosen_value.trim()) {
          setErr(`裁决项 ${d.pin_or_field} 必须选择或填写确认值`);
          return;
        }
        if (!d.reviewer_note.trim()) {
          setErr(`裁决项 ${d.pin_or_field} 必须填写签字备注（reviewer_note）`);
          return;
        }
        items.push({
          pin_or_field: d.pin_or_field,
          chosen_value: d.chosen_value.trim(),
          reviewer_note: d.reviewer_note.trim(),
          allow_custom: d.allow_custom,
        });
      }
    }

    try {
      await onSubmitResolve({
        parent_id: record.id,
        ir_path: record.ir_path,
        pending_review_path: record.pending_review_path,
        truth_path: record.truth_path || null,
        validate,
        items,
        chip: record.chip,
        package: record.package,
        layers: bundle.context.board_layers ?? record.layers,
        density: record.density,
      });
    } catch (e) {
      setErr(String(e));
    }
  }

  if (!record || record.exit_code !== 3 || !record.pending_review_path) {
    return (
      <div className="pane-scroll">
        <div className="empty-state" style={{ marginTop: 40 }}>
          <div className="empty-title">当前没有待裁决的 L2 黄屏任务</div>
          <p style={{ margin: "0 0 14px" }}>
            仅当建库 CLI 返回 <span className="mono">Exit 3 (REVIEW_REQUIRED)</span> 并导出{" "}
            <span className="mono">pending_review.json</span> 时，本页面开放人工签字裁决表单。
            UI 严禁直接修改 <span className="mono">chip_spec_ir.json</span>。
          </p>
          <button type="button" className="btn" onClick={onGoAudit}>
            返回审查看板
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="pane-scroll">
      <div className="pane-header">
        <div>
          <h1 className="pane-title">
            <span className="lamp lamp-lg lamp-review" />
            黄屏裁决 · {record.chip}
          </h1>
          <p className="pane-desc">
            所有改动写入新裁决文件并经 <span className="mono">pinseal build-from-ir --resolve</span> 同一链路重验，原 IR 文件只读保留。
          </p>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <label className="checkbox-row">
            <input
              type="checkbox"
              checked={validate}
              onChange={(e) => setValidate(e.target.checked)}
              disabled={submitting}
            />
            <span>放行后执行真机校验</span>
          </label>
          <button type="button" className="btn" onClick={onGoAudit} disabled={submitting}>
            先看黄屏看板
          </button>
          <button
            type="button"
            className="btn btn-primary"
            onClick={handleSubmit}
            disabled={submitting || loading || !drafts.length}
            id="btn-submit-resolve"
          >
            {submitting ? "提交重验中..." : "签字提交 --resolve"}
          </button>
        </div>
      </div>

      {bundle && (
        <div className="hash-strip">
          <span>
            ir_sha256: <strong>{bundle.ir_sha256.slice(0, 16)}…</strong>
          </span>
          <span>
            context_sha256: <strong>{bundle.context_sha256.slice(0, 16)}…</strong>
          </span>
          <span>板层: <strong>{bundle.context.board_layers ?? record.layers}L</strong></span>
          <span>通道 B: <strong>{bundle.context.channel_b_mode || "—"}</strong></span>
          <span>原始 IR: <strong>只读锁定</strong></span>
        </div>
      )}

      {err && (
        <div className="banner fail">
          <div className="banner-text">
            <span className="lamp lamp-fail" />
            <span>{err}</span>
          </div>
        </div>
      )}

      {loading && <div style={{ color: "var(--txt-3)" }}>正在加载 pending_review.json...</div>}

      {!loading &&
        drafts.map((d, idx) => {
          const isEpad = d.code === "V4_EPAD_DIMS_MISSING" || d.pin_or_field === "EPAD_DIMS";
          const isChannelAck = d.code === "V3_CHANNEL_B_DEGRADED" || d.pin_or_field === "CHANNEL_B_COVERAGE";

          return (
            <div className="adj-card" key={`${d.pin_or_field}-${idx}`}>
              <div className="adj-head">
                <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                  <span className="code-badge warn">{d.code || "L2_REVIEW"}</span>
                  <strong className="mono">{d.pin_or_field}</strong>
                  {d.candidate_label && (
                    <span className="tag accent">{d.candidate_label}</span>
                  )}
                </div>
                <span className="mono" style={{ fontSize: 11, color: "var(--accent-text)" }}>
                  Exit 3 软熔断待签字
                </span>
              </div>

              <div className="adj-body">
                <div className="adj-msg">{d.message}</div>
                {d.suggestion && <div className="adj-hint">建议：{d.suggestion}</div>}

                {isEpad ? (
                  <>
                    <div className="grid-2">
                      <div className="field">
                        <label>
                          epad_x (mm) <span className="req">*</span>
                          {d.candidate_label && (
                            <span className="tag accent" style={{ marginLeft: 6 }}>
                              视觉候选预填
                            </span>
                          )}
                        </label>
                        <input
                          className="input"
                          type="number"
                          step="0.01"
                          min="0.01"
                          value={d.epad_x}
                          onChange={(e) => updateDraft(idx, { epad_x: e.target.value })}
                          placeholder="例如 4.00"
                          disabled={submitting}
                        />
                      </div>
                      <div className="field">
                        <label>
                          epad_y (mm) <span className="req">*</span>
                          {d.candidate_label && (
                            <span className="tag accent" style={{ marginLeft: 6 }}>
                              视觉候选预填
                            </span>
                          )}
                        </label>
                        <input
                          className="input"
                          type="number"
                          step="0.01"
                          min="0.01"
                          value={d.epad_y}
                          onChange={(e) => updateDraft(idx, { epad_y: e.target.value })}
                          placeholder="例如 4.00"
                          disabled={submitting}
                        />
                      </div>
                    </div>

                    <div className="grid-2">
                      <div className="field">
                        <label>
                          签字人 (reviewer) <span className="req">*</span>
                        </label>
                        <input
                          className="input"
                          value={d.reviewer}
                          onChange={(e) => updateDraft(idx, { reviewer: e.target.value })}
                          placeholder="填写真实工程师姓名或工号（≤40 字符）"
                          disabled={submitting}
                        />
                      </div>
                      <div className="field">
                        <label>
                          数据来源说明 (source) <span className="req">*</span>
                        </label>
                        <input
                          className="input"
                          value={d.source}
                          onChange={(e) => updateDraft(idx, { source: e.target.value })}
                          placeholder='例如 "查 Figure 7-1 人工量取"'
                          disabled={submitting}
                        />
                      </div>
                    </div>

                    <div className="field">
                      <label>签字备注（可选）</label>
                      <textarea
                        className="textarea"
                        value={d.reviewer_note}
                        onChange={(e) => updateDraft(idx, { reviewer_note: e.target.value })}
                        placeholder="补充核对说明..."
                        disabled={submitting}
                      />
                    </div>
                  </>
                ) : isChannelAck ? (
                  <>
                    <label className="checkbox-row" style={{ fontWeight: 600, color: "var(--txt)" }}>
                      <input
                        type="checkbox"
                        checked={d.ack_checked}
                        onChange={(e) => updateDraft(idx, { ack_checked: e.target.checked })}
                        disabled={submitting}
                      />
                      <span>
                        我已了解风险并明确签字确认：<span className="mono">ACK_CHANNEL_B_DEGRADED</span>
                      </span>
                    </label>
                    <div className="field">
                      <label>
                        签字备注 (reviewer_note) <span className="req">*</span>
                      </label>
                      <textarea
                        className="textarea"
                        value={d.reviewer_note}
                        onChange={(e) => updateDraft(idx, { reviewer_note: e.target.value })}
                        placeholder="说明降级放行依据..."
                        disabled={submitting}
                      />
                    </div>
                  </>
                ) : (
                  <>
                    <div className="field">
                      <label>
                        确认值 (chosen_value) <span className="req">*</span>
                      </label>
                      {d.candidates.length > 0 && !d.allow_custom ? (
                        <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
                          {d.candidates.map((cand) => (
                            <label
                              key={cand}
                              className="checkbox-row"
                              style={{
                                border: "1px solid var(--border-strong)",
                                borderRadius: 3,
                                padding: "4px 10px",
                                background: d.chosen_value === cand ? "var(--accent-bg)" : "var(--surface)",
                              }}
                            >
                              <input
                                type="radio"
                                name={`cand-${idx}`}
                                checked={d.chosen_value === cand}
                                onChange={() => updateDraft(idx, { chosen_value: cand })}
                                disabled={submitting}
                              />
                              <span className="mono">{cand}</span>
                            </label>
                          ))}
                        </div>
                      ) : (
                        <input
                          className="input"
                          value={d.chosen_value}
                          onChange={(e) => updateDraft(idx, { chosen_value: e.target.value })}
                          placeholder="输入确认值"
                          disabled={submitting}
                        />
                      )}
                      {d.candidates.length > 0 && (
                        <label className="checkbox-row" style={{ marginTop: 4 }}>
                          <input
                            type="checkbox"
                            checked={d.allow_custom}
                            onChange={(e) => updateDraft(idx, { allow_custom: e.target.checked })}
                            disabled={submitting}
                          />
                          <span>双通道皆错，启用自定义第三值（allow_custom）</span>
                        </label>
                      )}
                    </div>

                    <div className="field">
                      <label>
                        签字人 / 核对依据 (reviewer_note) <span className="req">*</span>
                      </label>
                      <textarea
                        className="textarea"
                        value={d.reviewer_note}
                        onChange={(e) => updateDraft(idx, { reviewer_note: e.target.value })}
                        placeholder="例如：硬件工程师核对 DS12589 Table 12 第 51 页确认"
                        disabled={submitting}
                      />
                    </div>
                  </>
                )}
              </div>
            </div>
          );
        })}
    </div>
  );
}
