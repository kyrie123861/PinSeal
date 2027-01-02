export type ViewKey = "workbench" | "audit" | "resolve" | "history" | "settings";

export interface ChannelConfigView {
  base_url: string;
  model: string;
  has_key: boolean;
  key_mask: string;
}

export interface AppConfigView {
  text_channel: ChannelConfigView;
  vlm_channel: ChannelConfigView;
  output_root: string;
  config_path: string;
}

export interface ChannelConfigUpdate {
  base_url: string;
  model: string;
  api_key?: string | null;
  clear_key?: boolean;
}

export interface AppConfigUpdate {
  text_channel: ChannelConfigUpdate;
  vlm_channel: ChannelConfigUpdate;
  output_root: string;
}

export interface HistoryRecord {
  id: string;
  parent_id: string | null;
  chip: string;
  package: string;
  layers: number;
  density: string;
  mode: string;
  timestamp: string;
  duration_ms: number;
  exit_code: number;
  status: string;
  source_label: string;
  channel_b_mode: string;
  channel_b_coverage: number | null;
  validation_status: string;
  output_dir: string;
  eprj3_path: string;
  audit_report_path: string;
  report_path: string;
  ir_path: string;
  pending_review_path: string;
  truth_path?: string;
  summary: string;
}

export interface LogEvent {
  time: string;
  level: "info" | "warn" | "error" | "ok" | string;
  text: string;
}

export interface StageState {
  key: string;
  label: string;
  status: "pending" | "active" | "ok" | "warn" | "fail" | "skipped" | string;
  note: string;
}

export interface BuildOutcome {
  record: HistoryRecord;
  stages: StageState[];
  raw_result: Record<string, unknown>;
  logs: LogEvent[];
}

export interface BuildRequest {
  mode: "pdf" | "offline_ir";
  pdf_path?: string | null;
  ir_path?: string | null;
  truth_path?: string | null;
  design_guide_paths?: string[];
  chip: string;
  package: string;
  layers: number;
  density: string;
  use_vlm: boolean;
  validate: boolean;
  dry_run: boolean;
  out_dir?: string | null;
}

export interface DimensionRangeLike {
  min_mm?: number;
  nom_mm?: number;
  max_mm?: number;
}

export interface PendingAdjudicationItem {
  pin_or_field: string;
  chosen_value: string;
  reviewer_note: string;
  allow_custom?: boolean;
  candidates?: string[];
  code?: string;
  message?: string;
  suggestion?: string;
  epad_x?: number | DimensionRangeLike | null;
  epad_y?: number | DimensionRangeLike | null;
  candidate_label?: string;
  source?: string;
  reviewer?: string;
}

export interface PendingReviewBundle {
  part_number?: string;
  ir_sha256: string;
  context: {
    board_layers?: number;
    channel_b_mode?: string;
    channel_b_coverage?: number | null;
    channel_b_degraded?: boolean;
    vlm_ocr_sha256?: string | null;
  };
  context_sha256: string;
  instructions?: string;
  adjudications: PendingAdjudicationItem[];
}

export interface ResolveItemInput {
  pin_or_field: string;
  chosen_value: string;
  reviewer_note: string;
  allow_custom: boolean;
  epad_x?: number | null;
  epad_y?: number | null;
  reviewer?: string | null;
  source?: string | null;
}

export interface ResolveRequest {
  parent_id?: string | null;
  ir_path: string;
  pending_review_path: string;
  truth_path?: string | null;
  validate: boolean;
  items: ResolveItemInput[];
  chip: string;
  package: string;
  layers: number;
  density: string;
}

export interface DoctorReport {
  python?: string;
  pinseal_version?: string;
  lceda?: {
    executable?: string | null;
    version?: string | null;
    returncode?: number;
    error?: string;
  };
}
