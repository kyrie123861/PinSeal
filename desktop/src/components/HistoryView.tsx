import { useState } from "react";
import { api, exitBadgeClass, lampClassForExit, verdictText } from "../api";
import type { HistoryRecord } from "../types";

interface Props {
  records: HistoryRecord[];
  onOpenAudit: (rec: HistoryRecord) => void;
  onOpenResolve: (rec: HistoryRecord) => void;
  onDelete: (id: string) => void;
  onGoWorkbench: () => void;
}

function displaySource(label: string): string {
  const s = (label || "").trim();
  if (!s || s === "none" || s === "文本" || s === "—") return "文本提取";
  return s;
}

export function HistoryView({
  records,
  onOpenAudit,
  onOpenResolve,
  onDelete,
  onGoWorkbench,
}: Props) {
  const [filter, setFilter] = useState<"all" | "0" | "3" | "2">("all");
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

  const filtered = records.filter((r) => {
    if (filter === "all") return true;
    if (filter === "0") return r.exit_code === 0;
    if (filter === "3") return r.exit_code === 3;
    return r.exit_code !== 0 && r.exit_code !== 3;
  });

  return (
    <div className="pane-scroll">
      <div className="pane-header">
        <div>
          <h1 className="pane-title">历史记录</h1>
          <p className="pane-desc">干净出厂无示例数据；仅保存运行元数据与产物路径，不含任何 API Key</p>
        </div>
        <div className="seg-group" role="tablist" aria-label="状态筛选">
          {[
            { k: "all", label: `全部 (${records.length})` },
            { k: "0", label: "绿 Exit 0" },
            { k: "3", label: "黄 Exit 3" },
            { k: "2", label: "红 Exit 2/1" },
          ].map((item) => (
            <button
              key={item.k}
              type="button"
              className={`seg-btn ${filter === item.k ? "active" : ""}`}
              onClick={() => setFilter(item.k as "all" | "0" | "3" | "2")}
            >
              {item.label}
            </button>
          ))}
        </div>
      </div>

      {filtered.length === 0 ? (
        <div className="empty-state">
          <div className="empty-title">
            {records.length === 0 ? "暂无建库记录" : "当前筛选条件下无记录"}
          </div>
          <p style={{ margin: "0 0 14px" }}>
            {records.length === 0
              ? "在「建库台」完成首次建库或裁决后，记录会自动沉淀于此，点击即可回看审查看板。"
              : "尝试切换上方状态筛选条件查看其他运行记录。"}
          </p>
          {records.length === 0 && (
            <button type="button" className="btn btn-primary" onClick={onGoWorkbench}>
              前往建库台
            </button>
          )}
        </div>
      ) : (
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>芯片型号</th>
                <th>封装 / 层数</th>
                <th>时间</th>
                <th>Exit 码</th>
                <th>来源</th>
                <th>校验通道</th>
                <th style={{ textAlign: "right" }}>操作</th>
              </tr>
            </thead>
            <tbody>
              {filtered.map((rec) => (
                <tr key={rec.id} className="clickable" onClick={() => onOpenAudit(rec)}>
                  <td className="mono">
                    <div style={{ display: "flex", alignItems: "center", gap: 7 }}>
                      <span className={`lamp ${lampClassForExit(rec.exit_code)}`} />
                      <strong>{rec.chip}</strong>
                      {rec.parent_id && <span className="tag">裁决续跑</span>}
                    </div>
                  </td>
                  <td className="mono" style={{ color: "var(--txt-2)" }}>
                    {rec.package} · {rec.layers}L
                  </td>
                  <td className="mono" style={{ color: "var(--txt-3)", fontSize: 11.5 }}>
                    {rec.timestamp}
                  </td>
                  <td>
                    <span className={`code-badge ${exitBadgeClass(rec.exit_code)}`}>
                      Exit {rec.exit_code} · {verdictText(rec.exit_code, rec.status)}
                    </span>
                  </td>
                  <td>
                    <span className={`tag ${rec.source_label === "vlm+ocr" ? "ok" : rec.source_label === "视觉候选·待确认" ? "accent" : ""}`}>
                      {displaySource(rec.source_label)}
                    </span>
                  </td>
                  <td className="mono" style={{ color: "var(--txt-2)", fontSize: 11.5 }}>
                    {rec.validation_status || "—"}
                  </td>
                  <td
                    style={{ textAlign: "right", whiteSpace: "nowrap" }}
                    onClick={(e) => e.stopPropagation()}
                  >
                    {rec.exit_code === 3 && rec.pending_review_path && (
                      <button
                        type="button"
                        className="btn btn-sm btn-primary"
                        style={{ marginRight: 6 }}
                        onClick={() => onOpenResolve(rec)}
                      >
                        裁决
                      </button>
                    )}
                    <button
                      type="button"
                      className="btn btn-sm"
                      style={{ marginRight: 4 }}
                      onClick={() => api.openInShell(rec.output_dir)}
                    >
                      目录
                    </button>
                    {confirmDeleteId === rec.id ? (
                      <>
                        <button
                          type="button"
                          className="btn btn-sm"
                          style={{
                            marginRight: 4,
                            color: "var(--err-text)",
                            borderColor: "#ebb5b3",
                            background: "var(--err-bg)",
                          }}
                          onClick={() => {
                            setConfirmDeleteId(null);
                            onDelete(rec.id);
                          }}
                        >
                          确认删除
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => setConfirmDeleteId(null)}
                        >
                          取消
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        className="btn btn-sm btn-danger-ghost"
                        onClick={() => setConfirmDeleteId(rec.id)}
                      >
                        删除
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
