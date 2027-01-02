import { useEffect, useState } from "react";
import { listen } from "@tauri-apps/api/event";
import { api } from "./api";
import { AdjudicationView } from "./components/AdjudicationView";
import { AuditBoardView } from "./components/AuditBoardView";
import { HistoryView } from "./components/HistoryView";
import { DEFAULT_STAGES } from "./components/PipelineBar";
import { SettingsView } from "./components/SettingsView";
import { WorkbenchView } from "./components/WorkbenchView";
import type {
  AppConfigView,
  BuildOutcome,
  BuildRequest,
  DoctorReport,
  HistoryRecord,
  LogEvent,
  ResolveRequest,
  StageState,
  ViewKey,
} from "./types";

export default function App() {
  const [view, setView] = useState<ViewKey>("workbench");
  const [doctor, setDoctor] = useState<DoctorReport | null>(null);
  const [doctorErr, setDoctorErr] = useState("");
  const [config, setConfig] = useState<AppConfigView | null>(null);
  const [history, setHistory] = useState<HistoryRecord[]>([]);
  const [selectedRecord, setSelectedRecord] = useState<HistoryRecord | null>(null);

  const [running, setRunning] = useState(false);
  const [resolving, setResolving] = useState(false);
  const [stages, setStages] = useState<StageState[]>(DEFAULT_STAGES);
  const [logs, setLogs] = useState<LogEvent[]>([]);
  const [lastOutcome, setLastOutcome] = useState<BuildOutcome | null>(null);

  useEffect(() => {
    api
      .getConfig()
      .then(setConfig)
      .catch(() => {});
    api
      .getHistory()
      .then(setHistory)
      .catch(() => {});
    api
      .getDoctor()
      .then((res) => {
        setDoctor(res);
        setDoctorErr("");
      })
      .catch((e) => setDoctorErr(String(e)));

    let unLog: (() => void) | null = null;
    let unStage: (() => void) | null = null;
    listen<LogEvent>("build-log", (event) => {
      setLogs((prev) => [...prev, event.payload]);
    }).then((fn) => {
      unLog = fn;
    });
    listen<StageState[]>("build-stage", (event) => {
      setStages(event.payload);
    }).then((fn) => {
      unStage = fn;
    });

    return () => {
      if (unLog) unLog();
      if (unStage) unStage();
    };
  }, []);

  async function refreshHistory() {
    try {
      const list = await api.getHistory();
      setHistory(list);
    } catch {
      // ignore
    }
  }

  async function handleStartBuild(req: BuildRequest) {
    setRunning(true);
    setLogs([]);
    setLastOutcome(null);
    setStages(DEFAULT_STAGES);
    try {
      const outcome = await api.startBuild(req);
      setLastOutcome(outcome);
      setStages(outcome.stages);
      setLogs(outcome.logs);
      setSelectedRecord(outcome.record);
      await refreshHistory();
      const isAuthFailure =
        outcome.stages.some(
          (s) => s.status === "fail" && /401|403|鉴权|unauthorized|api\s*key/i.test(s.note),
        ) || /401|403|鉴权|unauthorized|invalid api key/i.test(outcome.record.summary || "");
      if (isAuthFailure) {
        // P1: 401/鉴权失败停留在建库台展示错误，不跳转到红屏审查看板。
        setView("workbench");
      } else if (outcome.record.exit_code === 0) {
        setView("audit");
      } else if (outcome.record.exit_code === 3 && outcome.record.pending_review_path) {
        setView("resolve");
      } else if (outcome.record.audit_report_path) {
        setView("audit");
      }
    } catch (e) {
      setLogs((prev) => [
        ...prev,
        {
          time: new Date().toTimeString().slice(0, 8),
          level: "error",
          text: String(e),
        },
      ]);
      setStages((prev) =>
        prev.map((s) => (s.key === "locate" ? { ...s, status: "fail", note: "启动失败" } : s)),
      );
    } finally {
      setRunning(false);
    }
  }

  async function handleSubmitResolve(req: ResolveRequest) {
    setResolving(true);
    try {
      const outcome = await api.submitResolve(req);
      setLastOutcome(outcome);
      setStages(outcome.stages);
      setLogs(outcome.logs);
      setSelectedRecord(outcome.record);
      await refreshHistory();
      if (outcome.record.exit_code === 3 && outcome.record.pending_review_path) {
        setView("resolve");
      } else {
        setView("audit");
      }
    } finally {
      setResolving(false);
    }
  }

  async function handleDeleteHistory(id: string) {
    const next = await api.removeHistory(id);
    setHistory(next);
    if (selectedRecord?.id === id) {
      setSelectedRecord(null);
    }
  }

  const lcedaOk = Boolean(doctor?.lceda?.executable && doctor?.lceda?.version);
  // P2-2: exclude L2 records that already have a successful (exit_code === 0) resolve child.
  const resolvedParentIds = new Set(
    history.filter((h) => h.parent_id && h.exit_code === 0).map((h) => h.parent_id as string),
  );
  const pendingCount = history.filter((h) => h.exit_code === 3 && !resolvedParentIds.has(h.id)).length;
  const activePending = selectedRecord?.exit_code === 3 && Boolean(selectedRecord?.pending_review_path);
  const textKeyReady = Boolean(config?.text_channel.has_key);

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand-group">
          <div className="brand">
            PinSeal <span className="brand-cn">芯印</span>
          </div>
          <span className="brand-sub">DESKTOP WORKBENCH · V0.1.0</span>
        </div>
        <div className="topbar-right">
          <span className="env-pill" title={doctorErr || doctor?.lceda?.executable || "探测中"}>
            <span className={`lamp ${doctorErr ? "lamp-fail" : lcedaOk ? "lamp-ok" : "lamp-warn"}`} />
            {doctorErr
              ? "Sidecar 异常"
              : doctor
                ? lcedaOk
                  ? `JLCEDA ${doctor.lceda?.version}`
                  : "未检测到 JLCEDA（可离线建库）"
                : "探测环境中..."}
          </span>
        </div>
      </header>

      <div className="workspace-body">
        <nav className="nav-rail" aria-label="主导航">
          <div>
            <div className="nav-section-title">工作台</div>
            <button
              type="button"
              className={`nav-btn ${view === "workbench" ? "active" : ""}`}
              onClick={() => setView("workbench")}
            >
              <span className={`lamp ${running ? "lamp-active" : "lamp-off"}`} />
              <span>建库台</span>
            </button>
            <button
              type="button"
              className={`nav-btn ${view === "audit" ? "active" : ""}`}
              onClick={() => setView("audit")}
            >
              <span
                className={`lamp ${
                  selectedRecord
                    ? selectedRecord.exit_code === 0
                      ? "lamp-ok"
                      : selectedRecord.exit_code === 3
                        ? "lamp-review"
                        : "lamp-fail"
                    : "lamp-off"
                }`}
              />
              <span>审查看板</span>
            </button>
            <button
              type="button"
              className={`nav-btn ${view === "resolve" ? "active" : ""}`}
              onClick={() => setView("resolve")}
            >
              <span className={`lamp ${activePending ? "lamp-review" : "lamp-off"}`} />
              <span>黄屏裁决</span>
              {pendingCount > 0 && <span className="nav-badge">{pendingCount}</span>}
            </button>
            <button
              type="button"
              className={`nav-btn ${view === "history" ? "active" : ""}`}
              onClick={() => setView("history")}
            >
              <span className="lamp lamp-off" />
              <span>历史</span>
              {history.length > 0 && <span className="nav-badge muted">{history.length}</span>}
            </button>

            <div className="nav-divider" />
            <div className="nav-section-title">系统</div>
            <button
              type="button"
              className={`nav-btn ${view === "settings" ? "active" : ""}`}
              onClick={() => setView("settings")}
            >
              <span className={`lamp ${textKeyReady ? "lamp-ok" : "lamp-off"}`} />
              <span>设置</span>
            </button>
          </div>

          <div className="nav-foot">
            <div>内核：{doctor?.pinseal_version ? `pinseal ${doctor.pinseal_version}` : "sidecar"}</div>
            <div>CLI · SKILL · EXE 同链审计</div>
          </div>
        </nav>

        <main className="main-pane">
          <div
            style={{
              display: view === "workbench" ? "flex" : "none",
              flexDirection: "column",
              flex: 1,
              minHeight: 0,
            }}
          >
            <WorkbenchView
              config={config}
              onGoSettings={() => setView("settings")}
              running={running}
              stages={stages}
              logs={logs}
              lastOutcome={lastOutcome}
              onStartBuild={handleStartBuild}
              onOpenAudit={(rec) => {
                setSelectedRecord(rec);
                setView("audit");
              }}
              onOpenResolve={(rec) => {
                setSelectedRecord(rec);
                setView("resolve");
              }}
              onClearLogs={() => setLogs([])}
            />
          </div>
          {view === "audit" && (
            <AuditBoardView
              record={selectedRecord}
              onOpenResolve={(rec) => {
                setSelectedRecord(rec);
                setView("resolve");
              }}
              onGoWorkbench={() => setView("workbench")}
            />
          )}
          {view === "resolve" && (
            <AdjudicationView
              record={selectedRecord}
              submitting={resolving}
              onSubmitResolve={handleSubmitResolve}
              onGoAudit={() => setView("audit")}
            />
          )}
          {view === "history" && (
            <HistoryView
              records={history}
              onOpenAudit={(rec) => {
                setSelectedRecord(rec);
                setView("audit");
              }}
              onOpenResolve={(rec) => {
                setSelectedRecord(rec);
                setView("resolve");
              }}
              onDelete={handleDeleteHistory}
              onGoWorkbench={() => setView("workbench")}
            />
          )}
          {view === "settings" && (
            <SettingsView config={config} onSaved={setConfig} />
          )}
        </main>
      </div>

      <footer className="footer-bar">
        <span>数据手册进，嘉立创工程出；建错，当场拦下。</span>
        <span className="mono">PinSeal 芯印 · Exit 0 通过 / Exit 3 黄屏待裁决 / Exit 2 硬熔断拦截</span>
      </footer>
    </div>
  );
}
