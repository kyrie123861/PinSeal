import { useEffect, useState } from "react";
import { api, exitBadgeClass, lampClassForExit, verdictText } from "../api";
import type { HistoryRecord } from "../types";

interface Props {
  record: HistoryRecord | null;
  onOpenResolve: (rec: HistoryRecord) => void;
  onGoWorkbench: () => void;
}

function displaySource(label: string): string {
  const s = (label || "").trim();
  if (!s || s === "none" || s === "文本" || s === "—") return "文本提取";
  return s;
}

const EMBED_ENHANCEMENT = `
<style id="pinseal-shell-embed">
  /* UI-5: hide embedded report header/footer to remove duplicate chrome */
  .topbar, .footbar { display: none !important; }
  /* UI-5: give conflict table breathing room so BQ labels don't stack vertically */
  .layout { grid-template-columns: 192px minmax(0, 1fr) 318px !important; max-width: none !important; }
  .appendix { max-width: none !important; }
  .conflicts { font-size: 11px !important; table-layout: auto !important; }
  .conflicts th { font-size: 10px !important; padding: 4px 4px !important; white-space: normal !important; line-height: 1.25 !important; }
  .conflicts td { padding: 5px 4px !important; line-height: 1.35 !important; word-break: break-word !important; }
  .conflicts td.lv .lv-code { white-space: normal !important; overflow: visible !important; text-overflow: clip !important; }
  /* UI-2: collapsible runlog duplicate warning group */
  .runlog .log-group-toggle {
    cursor: pointer; display: flex; align-items: center; gap: 6px;
    padding: 1px 4px; margin: 1px 0; border-radius: 3px;
    background: #fdf3e7; color: #b85600; font-weight: 600;
  }
  .runlog .log-group-toggle:hover { background: #fae7cf; }
  .runlog .log-group-cnt {
    margin-left: auto; font-size: 10px; padding: 0 5px;
    border-radius: 3px; background: #ffffff; border: 1px solid #f2cba0; color: #b85600;
  }
  .runlog .log-group-items { display: none; padding-left: 10px; border-left: 2px solid #f2cba0; margin: 2px 0 4px 4px; }
  .runlog .log-group-items.open { display: block; }
  /* UI-5: keep EPAD pending note strictly inside body plate */
  .fp-svg text.epad-pending-note { font-size: 6.4px !important; }
</style>
<script>
(function() {
  function enhanceEmbeddedReport() {
    // 1. Reposition SVG EPAD pending note strictly inside the white body label plate (never overlapping pads).
    document.querySelectorAll('.fp-svg').forEach(function(svg) {
      var note = svg.querySelector('text.epad-pending-note');
      if (!note) return;
      var plate = svg.querySelector('rect.body-label-plate');
      if (plate) {
        var px = parseFloat(plate.getAttribute('x') || '-40');
        var pw = parseFloat(plate.getAttribute('width') || '80');
        var newH = 44;
        var newY = -20;
        // Clamp plate slightly narrower than inner pad clear zone for small WQFN bodies
        if (pw > 66 && svg.getAttribute('aria-label') && svg.getAttribute('aria-label').indexOf('WQFN-24') !== -1) {
          px = -31; pw = 62;
          plate.setAttribute('x', String(px));
          plate.setAttribute('width', String(pw));
          svg.querySelectorAll('g[data-layer="body"] text').forEach(function(t) {
            if (t !== note) {
              var fs = parseFloat(t.getAttribute('font-size') || '8');
              if (fs > 6.8) t.setAttribute('font-size', '6.8');
            }
          });
        }
        plate.setAttribute('y', String(newY));
        plate.setAttribute('height', String(newH));
        var texts = svg.querySelectorAll('g[data-layer="body"] text');
        if (texts.length >= 2) {
          texts[0].setAttribute('y', '-10');
          texts[1].setAttribute('y', '2');
        }
        note.setAttribute('y', '16');
        note.setAttribute('font-size', '6.2');
        note.textContent = 'EPAD 待补填';
      } else {
        note.setAttribute('y', '20');
        note.setAttribute('font-size', '6.2');
        note.textContent = 'EPAD 待补填';
      }
    });

    // 2. Collapse repeated .runlog warning lines sharing the same code with clickable count.
    var logBox = document.querySelector('.runlog');
    if (logBox) {
      var children = Array.from(logBox.children);
      var byCode = {};
      var order = [];
      children.forEach(function(div) {
        var txt = (div.textContent || '').trim();
        var m = txt.match(/^\\[!!\\]\\s+([A-Z0-9_]+)\\b/);
        if (m && div.classList.contains('log-warn')) {
          var code = m[1];
          if (!byCode[code]) { byCode[code] = []; order.push({ kind: 'group', code: code, first: div }); }
          byCode[code].push(div);
        } else {
          order.push({ kind: 'single', el: div });
        }
      });
      var hasCollapse = Object.keys(byCode).some(function(k) { return byCode[k].length > 1; });
      if (hasCollapse) {
        var frag = document.createDocumentFragment();
        var seen = {};
        order.forEach(function(entry) {
          if (entry.kind === 'single') {
            frag.appendChild(entry.el);
          } else {
            var code = entry.code;
            if (seen[code]) return;
            seen[code] = true;
            var items = byCode[code];
            if (items.length <= 1) {
              frag.appendChild(items[0]);
            } else {
              var header = document.createElement('div');
              header.className = 'log-group-toggle';
              header.title = '点击展开/收起同类警告明细';
              var label = document.createElement('span');
              label.textContent = '[!!] ' + code + '（同类警告已折叠）';
              var cnt = document.createElement('span');
              cnt.className = 'log-group-cnt';
              cnt.textContent = '× ' + items.length;
              header.appendChild(label);
              header.appendChild(cnt);
              var body = document.createElement('div');
              body.className = 'log-group-items';
              items.forEach(function(it) { body.appendChild(it); });
              header.addEventListener('click', function() { body.classList.toggle('open'); });
              frag.appendChild(header);
              frag.appendChild(body);
            }
          }
        });
        logBox.innerHTML = '';
        logBox.appendChild(frag);
      }
    }
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', enhanceEmbeddedReport);
  } else {
    enhanceEmbeddedReport();
  }
})();
</script>
`;

function enhanceReportHtml(raw: string): string {
  if (!raw) return raw;
  const idx = raw.lastIndexOf("</body>");
  if (idx !== -1) {
    return raw.slice(0, idx) + EMBED_ENHANCEMENT + raw.slice(idx);
  }
  return raw + EMBED_ENHANCEMENT;
}

export function AuditBoardView({ record, onOpenResolve, onGoWorkbench }: Props) {
  const [html, setHtml] = useState<string>("");
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState("");
  const [verifying, setVerifying] = useState(false);
  const [verifyInfo, setVerifyInfo] = useState<string>("");
  const [verifyFailed, setVerifyFailed] = useState(false);

  useEffect(() => {
    setVerifyInfo("");
    setVerifyFailed(false);
    setErr("");
    if (!record || !record.audit_report_path) {
      setHtml("");
      return;
    }
    let alive = true;
    setLoading(true);
    api
      .readTextFile(record.audit_report_path)
      .then((content) => {
        if (alive) setHtml(enhanceReportHtml(content));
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

  async function handleVerify() {
    if (!record?.eprj3_path) return;
    setVerifying(true);
    setVerifyInfo("");
    setVerifyFailed(false);
    try {
      const res = await api.runVerify(record.eprj3_path, false, false);
      const status = String(res.status ?? "UNKNOWN");
      const code = Number(res.exit_code ?? 0);
      setVerifyFailed(code !== 0 || status === "FAILED");
      const fv = res.format_validate as Record<string, unknown> | undefined;
      const t3 = res.tier3_audit as Record<string, unknown> | undefined;
      setVerifyInfo(
        `verify Exit ${code} · ${status} | format_validate: ${String(
          fv?.status ?? (fv?.passed === true ? "PASSED" : fv?.passed === false ? "FAILED" : "—"),
        )} | tier3: ${t3?.passed === true ? "PASS" : t3?.passed === false ? "FAIL" : "—"}`,
      );
    } catch (e) {
      setVerifyFailed(true);
      setVerifyInfo(`verify 调用失败：${String(e)}`);
    } finally {
      setVerifying(false);
    }
  }

  if (!record) {
    return (
      <div className="pane-scroll">
        <div className="empty-state" style={{ marginTop: 40 }}>
          <div className="empty-title">尚未选择审查看板记录</div>
          <p style={{ margin: "0 0 14px" }}>
            在「建库台」完成一次建库，或在「历史」中点击任一记录即可内嵌呈现完整 audit_report。
          </p>
          <button type="button" className="btn btn-primary" onClick={onGoWorkbench}>
            前往建库台
          </button>
        </div>
      </div>
    );
  }

  const badgeCls = exitBadgeClass(record.exit_code);

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", minHeight: 0 }}>
      <div className="audit-toolbar">
        <div className="audit-meta">
          <span className={`lamp lamp-lg ${lampClassForExit(record.exit_code)}`} />
          <span className="audit-chip mono">{record.chip}</span>
          <span className="tag">{record.package} · {record.layers}L</span>
          <span className={`code-badge ${badgeCls}`}>
            Exit {record.exit_code} · {verdictText(record.exit_code, record.status)}
          </span>
          <span className={`tag ${record.source_label === "vlm+ocr" ? "ok" : record.source_label === "视觉候选·待确认" ? "accent" : ""}`}>
            来源：{displaySource(record.source_label)}
          </span>
          <span className="tag">
            校验通道：{record.validation_status || "未运行"}
          </span>
          {record.channel_b_coverage !== null && record.channel_b_coverage !== undefined && (
            <span className="tag">
              双通道覆盖：{Math.round(record.channel_b_coverage * 100)}%
            </span>
          )}
        </div>

        <div className="audit-actions">
          {record.exit_code === 3 && record.pending_review_path && (
            <button
              type="button"
              className="btn btn-sm btn-primary"
              onClick={() => onOpenResolve(record)}
            >
              前往黄屏裁决 →
            </button>
          )}
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => api.openInShell(record.output_dir)}
            disabled={!record.output_dir}
          >
            打开输出目录
          </button>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => api.openInShell(record.eprj3_path)}
            disabled={!record.eprj3_path}
            title={record.eprj3_path || "未生成 .eprj3（熔断或预演模式）"}
          >
            打开 .eprj3
          </button>
          <button
            type="button"
            className="btn btn-sm"
            onClick={handleVerify}
            disabled={!record.eprj3_path || verifying}
          >
            {verifying ? "校验中..." : "重新 verify"}
          </button>
        </div>
      </div>

      {verifyInfo && (
        <div
          className="verify-drawer"
          style={{
            background: verifyFailed ? "var(--err-bg)" : "var(--ok-bg)",
            color: verifyFailed ? "var(--err-text)" : "var(--ok-text)",
          }}
        >
          <span>{verifyInfo}</span>
          <button type="button" className="btn btn-sm" onClick={() => setVerifyInfo("")}>
            关闭
          </button>
        </div>
      )}

      {err && (
        <div className="pane-scroll">
          <div className="banner fail">
            <div className="banner-text">
              <span className="lamp lamp-fail" />
              <span>无法加载审查看板 HTML：{err}</span>
            </div>
          </div>
        </div>
      )}

      {!err && loading && (
        <div className="pane-scroll" style={{ color: "var(--txt-3)" }}>
          正在读取 audit_report.html...
        </div>
      )}

      {!err && !loading && html && (
        <iframe
          className="audit-frame"
          title={`audit_report_${record.chip}`}
          srcDoc={html}
          sandbox="allow-scripts allow-same-origin allow-modals"
        />
      )}

      {!err && !loading && !html && (
        <div className="pane-scroll">
          <div className="empty-state">
            <div className="empty-title">本次运行未生成 audit_report.html</div>
            <p className="mono" style={{ fontSize: 12 }}>
              Exit {record.exit_code} · {record.status} — {record.summary}
            </p>
          </div>
        </div>
      )}
    </div>
  );
}
