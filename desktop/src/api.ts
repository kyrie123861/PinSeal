import { invoke } from "@tauri-apps/api/core";
import type {
  AppConfigUpdate,
  AppConfigView,
  BuildOutcome,
  BuildRequest,
  DoctorReport,
  HistoryRecord,
  PendingReviewBundle,
  ResolveRequest,
} from "./types";

export const api = {
  getDoctor: () => invoke<DoctorReport>("get_doctor"),
  getConfig: () => invoke<AppConfigView>("get_config"),
  updateConfig: (update: AppConfigUpdate) => invoke<AppConfigView>("update_config", { update }),
  getHistory: () => invoke<HistoryRecord[]>("get_history"),
  removeHistory: (id: string) => invoke<HistoryRecord[]>("remove_history", { id }),
  startBuild: (req: BuildRequest) => invoke<BuildOutcome>("start_build", { req }),
  submitResolve: (req: ResolveRequest) => invoke<BuildOutcome>("submit_resolve", { req }),
  runVerify: (eprj3OrDir: string, skipCli = false, drc = false) =>
    invoke<Record<string, unknown>>("run_project_verify", { eprj3OrDir, skipCli, drc }),
  readTextFile: (path: string) => invoke<string>("read_text_file", { path }),
  readJsonFile: <T = PendingReviewBundle>(path: string) =>
    invoke<T>("read_json_file", { path }),
  openInShell: (path: string) => invoke<void>("open_in_shell", { path }),
  revealInFolder: (path: string) => invoke<void>("reveal_in_folder", { path }),
};

export function exitBadgeClass(exitCode: number): "ok" | "warn" | "fail" {
  if (exitCode === 0) return "ok";
  if (exitCode === 3) return "warn";
  return "fail";
}

export function lampClassForExit(exitCode: number): string {
  if (exitCode === 0) return "lamp-ok";
  if (exitCode === 3) return "lamp-review";
  return "lamp-fail";
}

export function verdictText(exitCode: number, status: string): string {
  if (exitCode === 0) return status === "DRY_RUN_PASSED" ? "预演通过" : "绿屏通过";
  if (exitCode === 3) return "黄屏待裁决";
  if (exitCode === 1) return "配置错误";
  return "红屏熔断";
}
