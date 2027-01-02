import type { StageState } from "../types";

export const DEFAULT_STAGES: StageState[] = [
  { key: "locate", label: "定位", status: "pending", note: "" },
  { key: "extract", label: "提取", status: "pending", note: "" },
  { key: "reconcile", label: "对账", status: "pending", note: "" },
  { key: "geometry", label: "几何", status: "pending", note: "" },
  { key: "rules", label: "规则", status: "pending", note: "" },
  { key: "validate", label: "真机校验", status: "pending", note: "" },
];

export function PipelineBar({ stages }: { stages: StageState[] }) {
  const list = stages.length ? stages : DEFAULT_STAGES;
  return (
    <div className="pipeline" role="status" aria-label="建库阶段进度">
      {list.map((s) => (
        <div key={s.key} className={`stage-step ${s.status}`}>
          <div className="stage-top">
            <span className={`lamp lamp-${s.status}`} />
            <span>{s.label}</span>
          </div>
          <div className="stage-note" title={s.note}>
            {s.note ||
              (s.status === "pending"
                ? "待执行"
                : s.status === "active"
                  ? "执行中..."
                  : s.status === "ok"
                    ? "完成"
                    : s.status === "skipped"
                      ? "跳过"
                      : s.status === "fail"
                        ? "拦截"
                        : "待处理")}
          </div>
        </div>
      ))}
    </div>
  );
}
