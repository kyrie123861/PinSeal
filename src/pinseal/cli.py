"""PinSeal 统一命令行入口（Phase 0 + Phase 4 端到端 CLI）。

子命令：
- ``pinseal doctor``：环境与 lceda-pro 探测自检；
- ``pinseal build``：真实原厂 Datasheet PDF → 定位 → 异构双通道提取 → 三级熔断 → .eprj3 工程；
- ``pinseal build-from-ir``：离线零费用复现模式（ChipSpecIR JSON → 求解 → 三级熔断 → .eprj3 工程）；
- ``pinseal verify``：lceda-pro format validate + Tier 3（去耦距离/Strapping）坐标与元属性补充审计。

退出码硬契约（PROJECT_STATE Phase 4）：
- ``0`` = 全部通过并生成 .eprj3（或 --dry-run 校验通过）；
- ``2`` = L1 硬熔断 / Schema 校验失败 / format validate 失败（严禁残留脏 .eprj3/.esch2/.epcb2 文件）；
- ``3`` = L2 软熔断（导出 pending_review.json，待 --resolve 人工签字放行）。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Annotated, Literal

import typer
from pydantic import ValidationError

from pinseal.eda.emitter_device import (
    TIER3_DECOUPLING_KEY,
    TIER3_NOTE_KEY,
    TIER3_STRAPPING_KEY,
)
from pinseal.eda.lceda_cli import (
    detect_lceda_executable,
    expected_from_inject,
    format_validate,
    get_version_info,
    run_headless_drc,
)
from pinseal.eda.project_builder import build_project
from pinseal.eda.units import mil_to_mm
from pinseal.ingest import (
    LLMConfig,
    MissingApiKeyError,
    OpenAICompatibleClient,
    VlmCoarsePinCheck,
    extract_chip_spec_from_pdf,
    load_ground_truth,
    load_vlm_only_config,
    normalize_chip_pin_conventions,
    normalize_rule_pin_refs,
)
from pinseal.ingest.vector_render import compute_file_sha256
from pinseal.models import (
    AdjudicationItem,
    AuditContextIR,
    CheckIssue,
    ChipSpecIR,
    DecouplingRule,
    DesignGuideRecord,
    DiffPairRule,
    FootprintGeom,
    IngestMetricsAudit,
    KeepoutRule,
    ManualEpadFillAudit,
    PowerTrackRule,
    RuleConflictRecord,
    StrappingRule,
    ThermalViaRule,
    VerificationReport,
    VlmOcrAudit,
    is_dim_missing_or_nonpositive,
)
from pinseal.models.ir import DensityLevel
from pinseal.report import write_audit_report_html, write_validation_halt_html
from pinseal.security import redact_text
from pinseal.solvers.ipc7351 import solve_footprint
from pinseal.solvers.stencil_thermal import (
    StencilViolationError,
    solve_stencil,
    solve_thermal_vias,
)
from pinseal.solvers.symbol_partition import build_symbol_layout
from pinseal.verifier.cross_check import (
    apply_adjudications,
    cross_check,
    is_epad_adjudication_item,
    validate_epad_adjudication,
)
from pinseal.verifier.truth_adapters import TruthPin, TruthTable

app = typer.Typer(
    help="PinSeal 芯印：芯片手册零容错建库与规则 Agent",
    no_args_is_help=True,
)

KEY_DEPENDENCIES = (
    "pydantic",
    "pymupdf",
    "jinja2",
    "openai",
    "httpx",
    "jsonschema",
    "typer",
    "pyyaml",
)

BoardLayerOption = Literal[2, 4, 6]


@app.callback()
def main() -> None:
    """PinSeal 根命令（保留 callback 使 typer 保持多命令模式）。"""


# ---------------------------------------------------------------- 辅助函数


def _parse_layers(layers: int) -> BoardLayerOption:
    if layers not in (2, 4, 6):
        raise typer.BadParameter("layers 仅支持 2、4 或 6 层板")
    return layers  # type: ignore[return-value]


def _parse_density(density: str) -> DensityLevel:
    val = density.strip().upper()
    if val not in ("A", "B", "C"):
        raise typer.BadParameter("density 仅支持 A、B 或 C（IPC-7351B 密度等级）")
    return val  # type: ignore[return-value]


_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _strip_empty_rule_provenance(rules_dict: dict) -> None:
    """剔除值为 None/空串的可选设计指南溯源键与空 layout_guidelines，确保无指南 IR 的哈希与历史 100% 一致。"""
    opt_keys = ("source_file", "source_kind", "quote_sha256")
    for list_key in (
        "decoupling_rules",
        "diff_pair_rules",
        "power_track_rules",
        "keepout_rules",
        "strapping_rules",
        "layout_guidelines",
    ):
        entries = rules_dict.get(list_key)
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict):
                    for k in opt_keys:
                        if entry.get(k) in (None, ""):
                            entry.pop(k, None)
                    if list_key == "power_track_rules":
                        for k in ("spec_scope", "net_match_status"):
                            if entry.get(k) in (None, ""):
                                entry.pop(k, None)
    if rules_dict.get("layout_guidelines") in (None, []):
        rules_dict.pop("layout_guidelines", None)
    tv = rules_dict.get("thermal_via_rule")
    if isinstance(tv, dict):
        for k in (*opt_keys, "quote"):
            if tv.get(k) in (None, ""):
                tv.pop(k, None)


def compute_chip_ir_sha256(chip: ChipSpecIR) -> str:
    """计算规范化工程核心 ChipSpecIR（不含 audit_context 审计锚点）JSON 字节的 SHA-256。"""
    dump = chip.model_dump(mode="json")
    dump.pop("audit_context", None)
    if isinstance(dump.get("rules"), dict):
        _strip_empty_rule_provenance(dump["rules"])
    canonical = json.dumps(
        dump,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def extract_ingest_audit(ingest_metrics: dict | None) -> IngestMetricsAudit | None:
    """从 ingest_metrics 提取确定性审计摘要（排除墙钟 elapsed_ms，覆盖模型名/页码/Token）。"""
    if ingest_metrics is None:
        return None
    if not isinstance(ingest_metrics, dict):
        raise TypeError("ingest_metrics 必须为 JSON 对象")
    located = ingest_metrics.get("located")
    if located is not None and not isinstance(located, dict):
        raise TypeError("ingest_metrics.located 必须为 JSON 对象")
    loc = located or {}
    raw_models = ingest_metrics.get("models")
    if raw_models is None:
        models: list[str] = []
    elif isinstance(raw_models, list) and all(isinstance(m, str) for m in raw_models):
        models = sorted(raw_models)
    else:
        raise TypeError("ingest_metrics.models 必须为字符串数组")

    def _int_list(key: str) -> list[int]:
        raw_vals = loc.get(key)
        if raw_vals is None:
            return []
        if not isinstance(raw_vals, list) or any(
            isinstance(v, bool) or not isinstance(v, int) for v in raw_vals
        ):
            raise TypeError(f"ingest_metrics.located.{key} 必须为整数数组")
        return list(raw_vals)

    return IngestMetricsAudit(
        models=models,
        vector_only_package_pages=_int_list("vector_only_package_pages"),
        pinout_pages=_int_list("pinout_pages"),
        package_pages=_int_list("package_pages"),
        rule_pages=_int_list("rule_pages"),
        llm_calls=ingest_metrics.get("llm_calls"),
        prompt_tokens=ingest_metrics.get("prompt_tokens"),
        completion_tokens=ingest_metrics.get("completion_tokens"),
        total_tokens=ingest_metrics.get("total_tokens"),
    )


def extract_manual_epad_audit(manual_epad_info: dict | None) -> ManualEpadFillAudit | None:
    """从 manual_epad_fill 字典提取并严格校验人工补填审计结构。"""
    if manual_epad_info is None:
        return None
    if not isinstance(manual_epad_info, dict):
        raise TypeError("manual_epad_fill 必须为 JSON 对象")
    return ManualEpadFillAudit.model_validate(manual_epad_info)


def compute_ingest_audit_sha256(ingest_audit: IngestMetricsAudit | None) -> str | None:
    """计算规范化 IngestMetricsAudit 的 SHA-256（无在线提取摘要时返回 None）。"""
    if ingest_audit is None:
        return None
    canonical = json.dumps(
        ingest_audit.model_dump(mode="json"),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def compute_manual_epad_sha256(manual_audit: ManualEpadFillAudit | None) -> str | None:
    """计算规范化 ManualEpadFillAudit 的 SHA-256（无人工补填留痕时返回 None）。"""
    if manual_audit is None:
        return None
    canonical = json.dumps(
        manual_audit.model_dump(mode="json"),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def extract_vlm_ocr_audit(raw: object) -> VlmOcrAudit | None:
    """从字典或模型提取并严格校验 VLM+OCR 三方对账审计对象。"""
    if raw is None:
        return None
    if isinstance(raw, VlmOcrAudit):
        return raw
    if not isinstance(raw, dict):
        raise TypeError("vlm_ocr_audit 必须为 JSON 对象")
    return VlmOcrAudit.model_validate(raw)


def compute_vlm_ocr_audit_sha256(vlm_audit: VlmOcrAudit | None) -> str | None:
    """计算规范化 VlmOcrAudit 的 SHA-256（无记录时返回 None，兼容既有上下文哈希）。"""
    if vlm_audit is None:
        return None
    canonical = json.dumps(
        vlm_audit.model_dump(mode="json"),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def extract_design_guides(raw: object) -> list[DesignGuideRecord]:
    if not raw:
        return []
    if not isinstance(raw, list):
        raise TypeError("design_guides 必须为数组")
    return [
        r if isinstance(r, DesignGuideRecord) else DesignGuideRecord.model_validate(r)
        for r in raw
    ]


def compute_design_guides_sha256(guides: list[DesignGuideRecord] | None) -> str | None:
    """计算挂载的设计指南清单 SHA-256（无指南时返回 None，保持历史哈希兼容）。"""
    if not guides:
        return None
    normalized = sorted(
        (
            {
                "filename": g.filename,
                "sha256": g.sha256.strip().lower(),
                "size_bytes": int(g.size_bytes),
                "total_pages": int(g.total_pages),
                "located_pages": sorted(int(p) for p in g.located_pages),
            }
            for g in guides
        ),
        key=lambda item: (item["filename"], item["sha256"]),
    )
    canonical = json.dumps(
        normalized,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def extract_rule_conflicts(raw: object) -> list[RuleConflictRecord]:
    if not raw:
        return []
    if not isinstance(raw, list):
        raise TypeError("rule_conflicts 必须为数组")
    return [
        r if isinstance(r, RuleConflictRecord) else RuleConflictRecord.model_validate(r)
        for r in raw
    ]


def compute_rule_conflicts_sha256(conflicts: list[RuleConflictRecord] | None) -> str | None:
    """计算规范化规则冲突清单 SHA-256（空列表返回 None，保历史哈希兼容）。"""
    if not conflicts:
        return None
    normalized = sorted(
        (c.model_dump(mode="json") for c in conflicts),
        key=lambda item: (item["category"], item["subject"], item["guide_source"], item["main_source"]),
    )
    canonical = json.dumps(
        normalized,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


_RULE_MODEL_BY_CATEGORY = {
    "decoupling_rules": DecouplingRule,
    "diff_pair_rules": DiffPairRule,
    "power_track_rules": PowerTrackRule,
    "thermal_via_rule": ThermalViaRule,
    "keepout_rules": KeepoutRule,
    "strapping_rules": StrappingRule,
}


def _apply_resolved_rule_conflicts(
    chip: ChipSpecIR,
    conflicts: list[RuleConflictRecord],
    adjudications: list[AdjudicationItem],
) -> tuple[ChipSpecIR, list[RuleConflictRecord], list[CheckIssue]]:
    """P0②：--resolve 对 V3_RULE_SOURCE_CONFLICT/CHANNEL_DIFF 真回写替换规则并清已裁决项留痕。"""
    if not conflicts or not adjudications:
        return chip, list(conflicts), []
    adj_by_subj = {
        a.pin_or_field.strip(): a
        for a in adjudications
        if not is_epad_adjudication_item(a) and a.pin_or_field.strip()
    }
    remaining: list[RuleConflictRecord] = []
    trace_issues: list[CheckIssue] = []
    rules = chip.rules
    pending_deletes: dict[str, set[int]] = {}
    delete_thermal = False

    for c in conflicts:
        adj = adj_by_subj.get(c.subject)
        if adj is None:
            remaining.append(c)
            continue
        chosen = adj.chosen_value.strip()
        picked_guide = chosen == c.guide_value.strip()
        picked_main = chosen == c.main_value.strip()
        if not picked_guide and not picked_main:
            remaining.append(c)
            continue

        replaced = False
        deleted = False
        if chosen == "<absent>" and c.conflict_kind == "channel_diff":
            if c.category == "thermal_via_rule":
                if rules.thermal_via_rule is not None:
                    delete_thermal = True
                    deleted = True
            else:
                lst = list(getattr(rules, c.category))
                idx = c.rule_index
                if idx is not None and 0 <= idx < len(lst):
                    pending_deletes.setdefault(c.category, set()).add(idx)
                    deleted = True
        elif picked_guide and c.guide_rule_payload is not None:
            model_cls = _RULE_MODEL_BY_CATEGORY.get(c.category)
            if model_cls is not None:
                new_rule = model_cls.model_validate(c.guide_rule_payload)
                if c.category == "thermal_via_rule":
                    rules = rules.model_copy(update={"thermal_via_rule": new_rule})
                    replaced = True
                else:
                    lst = list(getattr(rules, c.category))
                    idx = c.rule_index
                    if idx is not None and 0 <= idx < len(lst):
                        lst[idx] = new_rule
                        rules = rules.model_copy(update={c.category: lst})
                        replaced = True
                    else:
                        lst.append(new_rule)
                        rules = rules.model_copy(update={c.category: lst})
                        replaced = True
        side_label = "设计指南/通道B" if picked_guide else "主手册/通道A"
        src_label = c.guide_source if picked_guide else c.main_source
        code = (
            "V3_RULE_CHANNEL_DIFF_RESOLVED"
            if c.conflict_kind == "channel_diff"
            else "V3_RULE_SOURCE_CONFLICT_RESOLVED"
        )
        action_note = (
            "（已真删单边幻觉规则）" if deleted
            else ("（已回写替换 IR 规则）" if replaced else "（保留原规则）")
        )
        trace_issues.append(CheckIssue(
            severity="INFO",
            code=code,
            category="rules",
            subject=c.subject,
            evidence_page=c.evidence_page,
            message=(
                f"规则冲突已人工裁决放行（{c.subject}）：采纳{side_label} {src_label}=「{chosen}」"
                f"{action_note}"
            ),
            detail=(
                f"reviewer_note={adj.reviewer_note.strip() or '—'}; "
                f"replaced={replaced}; deleted={deleted}; guide_quote_sha256={c.guide_quote_sha256[:12]}"
            ),
        ))

    # 统一按原下标集合过滤删除，杜绝同类别多条 <absent> 删除时下标左移误删
    if delete_thermal:
        rules = rules.model_copy(update={"thermal_via_rule": None})
    if pending_deletes:
        updates = {
            cat: [item for i, item in enumerate(getattr(rules, cat)) if i not in idxs]
            for cat, idxs in pending_deletes.items()
        }
        rules = rules.model_copy(update=updates)

    return chip.model_copy(update={"rules": rules}), remaining, trace_issues


def _verify_design_guide_files(
    guides: list[DesignGuideRecord] | None,
    ir_path: Path | None,
) -> str | None:
    """核验盘上设计指南 PDF 与审计链记录的 SHA-256 是否一致（篡改/缺失 fail-closed）。"""
    if not guides:
        return None
    for g in guides:
        candidates: list[Path] = []
        if g.path:
            candidates.append(Path(g.path))
        if ir_path is not None:
            candidates.append(Path(ir_path).parent / "design_guides" / g.filename)
        found = next((p for p in candidates if p.is_file()), None)
        if found is None:
            tried = ", ".join(str(p).replace("\\", "/") for p in candidates) or g.filename
            return (
                f"设计指南 PDF 缺失：{g.filename}（期望 SHA-256={g.sha256[:12]}…；"
                f"已查找：{tried}），审计链破坏已 fail-closed 拦截"
            )
        actual = compute_file_sha256(found)
        if actual != g.sha256.strip().lower():
            return (
                f"设计指南 PDF 哈希不匹配：{g.filename}"
                f"（盘上 {actual[:12]}… vs 审计链 {g.sha256[:12]}…），疑似被篡改已拦截"
            )
    return None


# 渲染存档文件名后缀与 RenderedImageRecord.kind 的映射（与 vector_render 命名约定一致）
_VLM_EVIDENCE_PNG_SUFFIX = {"full_page": "full", "mech_crop": "mech_crop"}


def vlm_evidence_png_path(ir_path: Path, img) -> Path:
    """按渲染存档命名约定还原盘上 PNG 路径（``<ir 目录>/vlm_evidence/page_NNN_<kind>.png``）。"""
    suffix = _VLM_EVIDENCE_PNG_SUFFIX.get(getattr(img, "kind", ""), str(getattr(img, "kind", "")))
    return (
        Path(ir_path).parent / "vlm_evidence" / f"page_{int(img.page_number):03d}_{suffix}.png"
    )


def _verify_vlm_evidence_pngs(
    vlm_audit: VlmOcrAudit | None,
    ir_path: Path,
) -> str | None:
    """P2/复测：build-from-ir 复核盘上 vlm_evidence 渲染 PNG 与 IR 内嵌 SHA-256 是否一致（fail-closed）。

    - IR 未内嵌 VLM 审计或无渲染图记录 → 无可复核，返回 None；
    - 审计含渲染图记录但 ``vlm_evidence/`` 目录不存在 → 证据链被破坏，返回错误（L1 Exit 2，不再放行）；
    - 记录的 PNG 缺失或哈希不一致 → 视为篡改/损毁，返回错误描述（L1 拦截）。
    多步 --resolve 的下游目录由 ``_sync_vlm_evidence_to_out`` 在落盘时同步携带证据，不会被误杀。
    """
    if vlm_audit is None or not vlm_audit.rendered_images:
        return None
    evidence_dir = Path(ir_path).parent / "vlm_evidence"
    if not evidence_dir.is_dir():
        return (
            f"IR 内嵌 VLM+OCR 审计含 {len(vlm_audit.rendered_images)} 张渲染图记录，"
            f"但证据目录缺失：{evidence_dir}（证据链被破坏，疑似删改），已拒绝复核放行"
        )
    for img in vlm_audit.rendered_images:
        png_path = vlm_evidence_png_path(ir_path, img)
        if not png_path.is_file():
            return (
                f"vlm_evidence 渲染图缺失：{png_path.name}"
                f"（IR 内嵌 SHA-256={img.sha256[:12]}…），证据链被破坏"
            )
        actual = compute_file_sha256(png_path)
        if actual != img.sha256:
            return (
                f"vlm_evidence 渲染图哈希不匹配：{png_path.name}"
                f"（盘上 {actual[:12]}… vs IR 内嵌 {img.sha256[:12]}…），疑似被篡改"
            )
    return None


def _sync_vlm_evidence_to_out(
    ir_source_path: Path | None,
    out_dir: Path,
    vlm_audit: VlmOcrAudit | None,
) -> None:
    """复测整改：落盘 IR/meta（L2 暂停与通过两处）时，源目录已验渲染 PNG 同步携带到 out_dir。

    源目录无证据、无审计记录或目标同目录时跳过；确保多步 ``--resolve`` 换目录续跑
    在证据目录 fail-closed 复核下不被误杀。
    """
    if ir_source_path is None or vlm_audit is None or not vlm_audit.rendered_images:
        return
    src_dir = Path(ir_source_path).parent / "vlm_evidence"
    dst_dir = Path(out_dir) / "vlm_evidence"
    if not src_dir.is_dir():
        return
    try:
        if src_dir.resolve() == dst_dir.resolve():
            return
    except OSError:
        if src_dir.absolute() == dst_dir.absolute():
            return
    dst_dir.mkdir(parents=True, exist_ok=True)
    for img in vlm_audit.rendered_images:
        src_png = vlm_evidence_png_path(ir_source_path, img)
        if src_png.is_file():
            shutil.copy2(src_png, dst_dir / src_png.name)


def _sidecar_meta_path(ir_path: Path) -> Path:
    return Path(ir_path).with_suffix(".meta.json")


def _truth_snapshot_path(ir_path: Path) -> Path:
    return Path(ir_path).with_suffix(".truth.json")


def _serialize_truth_table(truth: TruthTable) -> dict:
    """将 TruthTable 规范化为确定性只读快照结构（按引脚号排序、复用功能排序）。"""
    pins = [
        {
            "number": pin.number.strip(),
            "name": pin.name.strip(),
            "alt_functions": sorted(a.strip() for a in pin.alt_functions if a.strip()),
        }
        for _, pin in sorted(truth.items(), key=lambda kv: kv[0].strip())
    ]
    return {"pins": pins}


def _deserialize_truth_table(raw: dict) -> TruthTable:
    if not isinstance(raw, dict) or not isinstance(raw.get("pins"), list):
        raise TypeError("truth_table 快照旁车缺少合法 pins 数组")
    table: TruthTable = {}
    for entry in raw["pins"]:
        if not isinstance(entry, dict):
            raise TypeError("truth_table 快照引脚项必须为对象")
        number = str(entry.get("number", "")).strip()
        if not number:
            continue
        alts = entry.get("alt_functions") or []
        if not isinstance(alts, list):
            raise TypeError("truth_table 快照 alt_functions 必须为数组")
        table[number] = TruthPin(
            number=number,
            name=str(entry.get("name", "")).strip(),
            alt_functions=frozenset(str(a).strip() for a in alts if str(a).strip()),
        )
    return table


def compute_truth_table_sha256(truth: TruthTable | None) -> str | None:
    """计算规范化 TruthTable 的 SHA-256（空表或 None 返回 None）。"""
    if not truth:
        return None
    canonical = json.dumps(
        _serialize_truth_table(truth),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


@dataclass(frozen=True)
class ResolveContext:
    """pending_review.json、旁车与 IR 审计段统一绑定的完整上下文摘要（三审 P1/P2-1）。"""

    board_layers: BoardLayerOption
    channel_b_mode: str
    channel_b_verified_pins: int | None
    channel_b_total_pins: int | None
    channel_b_coverage: float | None
    channel_b_degraded: bool
    truth_table_sha256: str | None
    sidecar_required: bool
    ingest_metrics_sha256: str | None = None
    manual_epad_fill_sha256: str | None = None
    vlm_ocr_sha256: str | None = None
    design_guides_sha256: str | None = None
    rule_conflicts_sha256: str | None = None

    def to_dict(self) -> dict:
        data = {
            "board_layers": int(self.board_layers),
            "channel_b_mode": self.channel_b_mode,
            "channel_b_verified_pins": self.channel_b_verified_pins,
            "channel_b_total_pins": self.channel_b_total_pins,
            "channel_b_coverage": (
                float(self.channel_b_coverage)
                if self.channel_b_coverage is not None
                else None
            ),
            "channel_b_degraded": bool(self.channel_b_degraded),
            "truth_table_sha256": self.truth_table_sha256,
            "sidecar_required": bool(self.sidecar_required),
            "ingest_metrics_sha256": self.ingest_metrics_sha256,
            "manual_epad_fill_sha256": self.manual_epad_fill_sha256,
        }
        # 仅在存在 VLM+OCR / 设计指南 / 规则冲突审计记录时写入哈希键，保持既有 case04 l2_adjudications.json 哈希完全兼容
        if self.vlm_ocr_sha256 is not None:
            data["vlm_ocr_sha256"] = self.vlm_ocr_sha256
        if self.design_guides_sha256 is not None:
            data["design_guides_sha256"] = self.design_guides_sha256
        if self.rule_conflicts_sha256 is not None:
            data["rule_conflicts_sha256"] = self.rule_conflicts_sha256
        return data


def compute_context_sha256(ir_sha256: str, ctx: ResolveContext) -> str:
    """计算 (ir_sha256 + 完整上下文摘要) 的规范化 SHA-256。"""
    payload = {"ir_sha256": ir_sha256, **ctx.to_dict()}
    canonical = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _should_write_sidecar(
    *,
    channel_b_mode: str,
    ingest_metrics: dict | None,
    manual_epad_info: dict | None,
    vlm_ocr_audit: VlmOcrAudit | None = None,
    design_guides: list[DesignGuideRecord] | None = None,
    rule_conflicts: list[RuleConflictRecord] | None = None,
) -> bool:
    return (
        channel_b_mode not in ("offline_ir", "none", "")
        or ingest_metrics is not None
        or manual_epad_info is not None
        or (vlm_ocr_audit is not None and vlm_ocr_audit.triggered)
        or bool(design_guides)
        or bool(rule_conflicts)
    )


def _write_truth_snapshot(ir_path: Path, truth: TruthTable) -> tuple[Path, str]:
    """落盘只读 truth_table 快照旁车并返回 (路径, SHA-256)。"""
    snap_path = _truth_snapshot_path(ir_path)
    truth_sha256 = compute_truth_table_sha256(truth)
    assert truth_sha256 is not None
    payload = {
        "schema": "pinseal.truth_snapshot.v1",
        "readonly": True,
        "truth_table_sha256": truth_sha256,
        **_serialize_truth_table(truth),
    }
    snap_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
        newline="\n",
    )
    return snap_path, truth_sha256


def _load_truth_snapshot(ir_path: Path) -> tuple[TruthTable | None, str | None]:
    """读取只读 truth_table 旁车快照，返回 (TruthTable, 错误信息)。"""
    snap_path = _truth_snapshot_path(ir_path)
    if not snap_path.is_file():
        return None, f"旁车真值快照缺失：{snap_path.name}"
    try:
        raw = json.loads(snap_path.read_text(encoding="utf-8"))
        table = _deserialize_truth_table(raw)
        return table, None
    except (OSError, json.JSONDecodeError, ValueError, TypeError) as exc:
        return None, f"旁车真值快照损坏或格式非法（{snap_path.name}）：{exc}"


def _write_ir_sidecar(
    ir_path: Path,
    chip: ChipSpecIR,
    *,
    ctx: ResolveContext,
    truth: TruthTable | None,
    ingest_metrics: dict | None,
    manual_epad_info: dict | None,
    vlm_ocr_audit: VlmOcrAudit | None = None,
    design_guides: list[DesignGuideRecord] | None = None,
    rule_conflicts: list[RuleConflictRecord] | None = None,
) -> Path | None:
    """随 chip_spec_ir.json 持久化完整旁车审计元数据与只读 truth_table 快照（复审 P1 + P2#6 + P3#8）。"""
    meta_path = _sidecar_meta_path(ir_path)
    snap_path = _truth_snapshot_path(ir_path)
    if not ctx.sidecar_required:
        # 纯离线无旁车场景清理目标目录中可能遗留的旧旁车，防止跨次污染
        for stale in (meta_path, snap_path):
            if stale.is_file():
                try:
                    stale.unlink()
                except OSError:
                    pass
        return None

    ir_sha256 = compute_chip_ir_sha256(chip)
    truth_snapshot_name: str | None = None
    if truth:
        written_snap, _ = _write_truth_snapshot(ir_path, truth)
        truth_snapshot_name = written_snap.name
    elif snap_path.is_file():
        try:
            snap_path.unlink()
        except OSError:
            pass

    payload: dict = {
        "ir_sha256": ir_sha256,
        **ctx.to_dict(),
        "context_sha256": compute_context_sha256(ir_sha256, ctx),
    }
    if truth_snapshot_name is not None:
        payload["truth_snapshot_file"] = truth_snapshot_name
    if ingest_metrics is not None:
        payload["ingest_metrics"] = ingest_metrics
    if manual_epad_info is not None:
        payload["manual_epad_fill"] = manual_epad_info
    if vlm_ocr_audit is not None:
        payload["vlm_ocr_audit"] = vlm_ocr_audit.model_dump(mode="json")
    if design_guides:
        payload["design_guides"] = [g.model_dump(mode="json") for g in design_guides]
    if rule_conflicts:
        payload["rule_conflicts"] = [c.model_dump(mode="json") for c in rule_conflicts]
    meta_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
    return meta_path


def _load_ir_sidecar(ir_path: Path) -> tuple[dict | None, str | None]:
    """加载旁车元数据；文件不存在返回 (None, None)，文件损坏返回 (None, error)。"""
    meta_path = _sidecar_meta_path(ir_path)
    if not meta_path.is_file():
        return None, None
    try:
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None, f"旁车元数据格式非法（需为 JSON 对象）：{meta_path.name}"
        return raw, None
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"旁车元数据损坏或无法解析（{meta_path.name}）：{exc}"


def _parse_optional_sha256(raw_val: object, field_name: str) -> tuple[str | None, str | None]:
    if raw_val is None:
        return None, None
    if isinstance(raw_val, str) and _SHA256_HEX_RE.match(raw_val.strip().lower()):
        return raw_val.strip().lower(), None
    return None, f"{field_name} 非法（需为 null 或 64 位小写 hex）：{raw_val!r}"


def _parse_resolve_context(raw_ctx: object) -> tuple[ResolveContext | None, str | None]:
    if not isinstance(raw_ctx, dict):
        return None, "缺少完整上下文对象 context"
    bl = raw_ctx.get("board_layers")
    if isinstance(bl, bool) or bl not in (2, 4, 6):
        return None, f"context.board_layers 非法（需为 2/4/6）：{bl!r}"
    mode = raw_ctx.get("channel_b_mode")
    if not isinstance(mode, str) or not mode.strip():
        return None, f"context.channel_b_mode 非法：{mode!r}"
    vp = raw_ctx.get("channel_b_verified_pins")
    if vp is not None and (isinstance(vp, bool) or not isinstance(vp, int) or vp < 0):
        return None, f"context.channel_b_verified_pins 非法：{vp!r}"
    tp = raw_ctx.get("channel_b_total_pins")
    if tp is not None and (isinstance(tp, bool) or not isinstance(tp, int) or tp < 0):
        return None, f"context.channel_b_total_pins 非法：{tp!r}"
    cov_raw = raw_ctx.get("channel_b_coverage")
    cov: float | None
    if cov_raw is None:
        cov = None
    elif (
        isinstance(cov_raw, bool)
        or not isinstance(cov_raw, (int, float))
        or not math.isfinite(float(cov_raw))
        or not (0.0 <= float(cov_raw) <= 1.0)
    ):
        return None, f"context.channel_b_coverage 非法：{cov_raw!r}"
    else:
        cov = float(cov_raw)
    deg = raw_ctx.get("channel_b_degraded")
    if not isinstance(deg, bool):
        return None, f"context.channel_b_degraded 非法（需为布尔值）：{deg!r}"
    t_hash, t_err = _parse_optional_sha256(raw_ctx.get("truth_table_sha256"), "context.truth_table_sha256")
    if t_err is not None:
        return None, t_err
    sc_req = raw_ctx.get("sidecar_required")
    if not isinstance(sc_req, bool):
        return None, f"context.sidecar_required 非法（需为布尔值）：{sc_req!r}"
    if "ingest_metrics_sha256" not in raw_ctx:
        return None, "缺少 context.ingest_metrics_sha256 字段"
    ing_hash, ing_err = _parse_optional_sha256(
        raw_ctx.get("ingest_metrics_sha256"), "context.ingest_metrics_sha256",
    )
    if ing_err is not None:
        return None, ing_err
    if "manual_epad_fill_sha256" not in raw_ctx:
        return None, "缺少 context.manual_epad_fill_sha256 字段"
    man_hash, man_err = _parse_optional_sha256(
        raw_ctx.get("manual_epad_fill_sha256"), "context.manual_epad_fill_sha256",
    )
    if man_err is not None:
        return None, man_err
    vlm_hash: str | None = None
    if "vlm_ocr_sha256" in raw_ctx:
        vlm_hash, vlm_err = _parse_optional_sha256(
            raw_ctx.get("vlm_ocr_sha256"), "context.vlm_ocr_sha256",
        )
        if vlm_err is not None:
            return None, vlm_err
    dg_hash: str | None = None
    if "design_guides_sha256" in raw_ctx:
        dg_hash, dg_err = _parse_optional_sha256(
            raw_ctx.get("design_guides_sha256"), "context.design_guides_sha256",
        )
        if dg_err is not None:
            return None, dg_err
    rc_hash: str | None = None
    if "rule_conflicts_sha256" in raw_ctx:
        rc_hash, rc_err = _parse_optional_sha256(
            raw_ctx.get("rule_conflicts_sha256"), "context.rule_conflicts_sha256",
        )
        if rc_err is not None:
            return None, rc_err
    return (
        ResolveContext(
            board_layers=bl,  # type: ignore[arg-type]
            channel_b_mode=mode.strip(),
            channel_b_verified_pins=vp,
            channel_b_total_pins=tp,
            channel_b_coverage=cov,
            channel_b_degraded=deg,
            truth_table_sha256=t_hash,
            sidecar_required=sc_req,
            ingest_metrics_sha256=ing_hash,
            manual_epad_fill_sha256=man_hash,
            vlm_ocr_sha256=vlm_hash,
            design_guides_sha256=dg_hash,
            rule_conflicts_sha256=rc_hash,
        ),
        None,
    )


def _float_opt_eq(a: object, b: float | None) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None or isinstance(a, bool) or not isinstance(a, (int, float)):
        return False
    return math.isclose(float(a), float(b), rel_tol=0.0, abs_tol=1e-6)


def _audit_context_requires_sidecar(audit_ctx: AuditContextIR) -> bool:
    return (
        audit_ctx.channel_b_mode not in ("offline_ir", "none", "")
        or audit_ctx.ingest_summary is not None
        or audit_ctx.manual_epad_fill is not None
        or (audit_ctx.vlm_ocr_audit is not None and audit_ctx.vlm_ocr_audit.triggered)
        or bool(audit_ctx.design_guides)
        or bool(audit_ctx.rule_conflicts)
    )


def _verify_embedded_audit_against_context(
    embedded: AuditContextIR,
    expected_ctx: ResolveContext,
    *,
    label: str = "裁决上下文",
) -> str | None:
    """逐项核对 IR 内嵌 audit_context 锚点与目标上下文（pending / 旁车）完全一致（三审 P1-3 + P2-1）。"""
    if embedded.board_layers != expected_ctx.board_layers:
        return (
            f"IR 内嵌 audit_context.board_layers({embedded.board_layers}) 与{label}"
            f"({expected_ctx.board_layers})不一致"
        )
    if embedded.channel_b_mode != expected_ctx.channel_b_mode:
        return (
            f"IR 内嵌 audit_context.channel_b_mode({embedded.channel_b_mode!r}) 与{label}"
            f"({expected_ctx.channel_b_mode!r})不一致"
        )
    if embedded.channel_b_verified_pins != expected_ctx.channel_b_verified_pins:
        return (
            f"IR 内嵌 audit_context.channel_b_verified_pins({embedded.channel_b_verified_pins}) "
            f"与{label}({expected_ctx.channel_b_verified_pins})不一致"
        )
    if embedded.channel_b_total_pins != expected_ctx.channel_b_total_pins:
        return (
            f"IR 内嵌 audit_context.channel_b_total_pins({embedded.channel_b_total_pins}) "
            f"与{label}({expected_ctx.channel_b_total_pins})不一致"
        )
    if not _float_opt_eq(embedded.channel_b_coverage, expected_ctx.channel_b_coverage):
        return (
            f"IR 内嵌 audit_context.channel_b_coverage({embedded.channel_b_coverage}) "
            f"与{label}({expected_ctx.channel_b_coverage})不一致"
        )
    if embedded.channel_b_degraded is not expected_ctx.channel_b_degraded:
        return (
            f"IR 内嵌 audit_context.channel_b_degraded({embedded.channel_b_degraded}) "
            f"与{label}({expected_ctx.channel_b_degraded})不一致"
        )
    if embedded.truth_table_sha256 != expected_ctx.truth_table_sha256:
        return (
            f"IR 内嵌 audit_context.truth_table_sha256({embedded.truth_table_sha256!r}) "
            f"与{label}({expected_ctx.truth_table_sha256!r})不一致"
        )
    emb_ing_hash = compute_ingest_audit_sha256(embedded.ingest_summary)
    if emb_ing_hash != expected_ctx.ingest_metrics_sha256:
        return (
            f"IR 内嵌 audit_context.ingest_summary 哈希({emb_ing_hash!r}) "
            f"与{label} ingest_metrics_sha256({expected_ctx.ingest_metrics_sha256!r})不一致"
        )
    emb_man_hash = compute_manual_epad_sha256(embedded.manual_epad_fill)
    if emb_man_hash != expected_ctx.manual_epad_fill_sha256:
        return (
            f"IR 内嵌 audit_context.manual_epad_fill 哈希({emb_man_hash!r}) "
            f"与{label} manual_epad_fill_sha256({expected_ctx.manual_epad_fill_sha256!r})不一致"
        )
    emb_vlm_hash = compute_vlm_ocr_audit_sha256(embedded.vlm_ocr_audit)
    if emb_vlm_hash != expected_ctx.vlm_ocr_sha256:
        return (
            f"IR 内嵌 audit_context.vlm_ocr_audit 哈希({emb_vlm_hash!r}) "
            f"与{label} vlm_ocr_sha256({expected_ctx.vlm_ocr_sha256!r})不一致"
        )
    emb_dg_hash = compute_design_guides_sha256(embedded.design_guides)
    if emb_dg_hash != expected_ctx.design_guides_sha256:
        return (
            f"IR 内嵌 audit_context.design_guides 哈希({emb_dg_hash!r}) "
            f"与{label} design_guides_sha256({expected_ctx.design_guides_sha256!r})不一致"
        )
    emb_rc_hash = compute_rule_conflicts_sha256(embedded.rule_conflicts)
    if emb_rc_hash != expected_ctx.rule_conflicts_sha256:
        return (
            f"IR 内嵌 audit_context.rule_conflicts 哈希({emb_rc_hash!r}) "
            f"与{label} rule_conflicts_sha256({expected_ctx.rule_conflicts_sha256!r})不一致"
        )
    return None


def _verify_sidecar_self_and_context(
    sidecar: dict,
    *,
    expected_ir_sha256: str,
    bound_ctx: ResolveContext | None,
    embedded_audit: AuditContextIR | None,
) -> tuple[ResolveContext | None, str | None]:
    """统一完整校验旁车 .meta.json 的自洽性、与 IR 内嵌锚点及 pending 上下文的一致性（三审 P1-1 / P1-3 / P2-1）。"""
    if sidecar.get("ir_sha256") != expected_ir_sha256:
        return None, (
            f"旁车元数据 ir_sha256 不匹配（sidecar={sidecar.get('ir_sha256')!r} "
            f"vs expected={expected_ir_sha256!r}）"
        )
    sc_ctx, parse_err = _parse_resolve_context(sidecar)
    if parse_err is not None or sc_ctx is None:
        return None, f"旁车元数据上下文结构不完整或非法：{parse_err}"
    expected_ctx_hash = compute_context_sha256(expected_ir_sha256, sc_ctx)
    if sidecar.get("context_sha256") != expected_ctx_hash:
        return None, (
            f"旁车元数据 context_sha256 校验失败（sidecar={sidecar.get('context_sha256')!r} "
            f"vs expected={expected_ctx_hash!r}）"
        )

    # P2-1：校验旁车内 ingest_metrics 与 manual_epad_fill 载荷严格匹配其绑定的 SHA-256（拦截伪造模型名/签字人）
    raw_ingest = sidecar.get("ingest_metrics")
    try:
        sc_ingest_audit = extract_ingest_audit(raw_ingest)
    except (ValidationError, TypeError, ValueError) as exc:
        return None, f"旁车元数据 ingest_metrics 格式非法：{exc}"
    actual_ing_hash = compute_ingest_audit_sha256(sc_ingest_audit)
    if actual_ing_hash != sc_ctx.ingest_metrics_sha256:
        return None, (
            "旁车元数据 ingest_metrics 与 ingest_metrics_sha256 不匹配"
            "（模型名/页码/Token 摘要可能被篡改）"
        )
    if (
        isinstance(raw_ingest, dict)
        and "channel_b_mode" in raw_ingest
        and raw_ingest.get("channel_b_mode") != sc_ctx.channel_b_mode
    ):
        return None, (
            f"旁车元数据 ingest_metrics.channel_b_mode({raw_ingest.get('channel_b_mode')!r}) "
            f"与 channel_b_mode({sc_ctx.channel_b_mode!r}) 不一致"
        )

    raw_manual = sidecar.get("manual_epad_fill")
    try:
        sc_manual_audit = extract_manual_epad_audit(raw_manual)
    except (ValidationError, TypeError, ValueError) as exc:
        return None, f"旁车元数据 manual_epad_fill 格式非法：{exc}"
    actual_man_hash = compute_manual_epad_sha256(sc_manual_audit)
    if actual_man_hash != sc_ctx.manual_epad_fill_sha256:
        return None, (
            "旁车元数据 manual_epad_fill 与 manual_epad_fill_sha256 不匹配"
            "（人工补填签字人/来源/尺寸可能被篡改）"
        )

    raw_vlm_ocr = sidecar.get("vlm_ocr_audit")
    try:
        sc_vlm_audit = extract_vlm_ocr_audit(raw_vlm_ocr)
    except (ValidationError, TypeError, ValueError) as exc:
        return None, f"旁车元数据 vlm_ocr_audit 格式非法：{exc}"
    actual_vlm_hash = compute_vlm_ocr_audit_sha256(sc_vlm_audit)
    if actual_vlm_hash != sc_ctx.vlm_ocr_sha256:
        return None, (
            "旁车元数据 vlm_ocr_audit 与 vlm_ocr_sha256 不匹配"
            "（VLM 读数/OCR 原文/渲染图哈希可能被篡改）"
        )

    try:
        sc_guides = extract_design_guides(sidecar.get("design_guides"))
    except (ValidationError, TypeError, ValueError) as exc:
        return None, f"旁车元数据 design_guides 格式非法：{exc}"
    actual_dg_hash = compute_design_guides_sha256(sc_guides)
    if actual_dg_hash != sc_ctx.design_guides_sha256:
        return None, (
            "旁车元数据 design_guides 与 design_guides_sha256 不匹配"
            "（设计指南文件哈希可能被篡改）"
        )

    try:
        sc_conflicts = extract_rule_conflicts(sidecar.get("rule_conflicts"))
    except (ValidationError, TypeError, ValueError) as exc:
        return None, f"旁车元数据 rule_conflicts 格式非法：{exc}"
    actual_rc_hash = compute_rule_conflicts_sha256(sc_conflicts)
    if actual_rc_hash != sc_ctx.rule_conflicts_sha256:
        return None, (
            "旁车元数据 rule_conflicts 与 rule_conflicts_sha256 不匹配"
            "（规则冲突清单可能被篡改）"
        )

    # 四审拦截伪造旁车：只要 .meta.json 存在，必须同时满足 sidecar_required is True、
    # 与 _should_write_sidecar(...) 一致、且 IR 存在内嵌 audit_context 并与旁车逐项匹配
    if not sc_ctx.sidecar_required:
        return None, "旁车元数据（.meta.json）存在但声明 sidecar_required=False，疑似伪造旁车"
    expected_sidecar_req = _should_write_sidecar(
        channel_b_mode=sc_ctx.channel_b_mode,
        ingest_metrics=raw_ingest if isinstance(raw_ingest, dict) else None,
        manual_epad_info=raw_manual if isinstance(raw_manual, dict) else None,
        vlm_ocr_audit=sc_vlm_audit,
        design_guides=sc_guides,
        rule_conflicts=sc_conflicts,
    )
    if not expected_sidecar_req or sc_ctx.sidecar_required is not expected_sidecar_req:
        return None, (
            "旁车元数据 sidecar_required 与 _should_write_sidecar(...) 判定不一致"
            f"（sidecar_required={sc_ctx.sidecar_required}, expected={expected_sidecar_req}），疑似伪造旁车"
        )

    # 与 pending_review.json 绑定上下文逐项核对
    if bound_ctx is not None and sc_ctx != bound_ctx:
        return None, (
            f"旁车元数据上下文与 pending_review.json 不一致"
            f"（sidecar.mode={sc_ctx.channel_b_mode!r} vs pending.mode={bound_ctx.channel_b_mode!r}，"
            f"禁止静默回退 offline_ir）"
        )

    # 与 IR 内嵌 audit_context 锚点逐项核对（只要存在旁车，IR 必须内嵌 audit_context）
    if embedded_audit is None:
        return None, "旁车元数据存在但当前 IR 缺少内嵌 audit_context 锚点（疑似伪造旁车或剥离审计锚点）"
    emb_err = _verify_embedded_audit_against_context(embedded_audit, sc_ctx, label="旁车元数据")
    if emb_err is not None:
        return None, emb_err

    return sc_ctx, None


@dataclass
class AdjudicationBundle:
    """裁决文件解析结果（含 P1#3 ir_sha256 + 复审 P1 完整上下文摘要与 context_sha256 绑定）。"""

    items: list[AdjudicationItem]
    ir_sha256: str | None = None
    context: ResolveContext | None = None
    context_sha256: str | None = None
    missing_hash_reason: str | None = None


def _load_adjudications(path: Path | None) -> AdjudicationBundle | None:
    if path is None:
        return None
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    ctx: ResolveContext | None = None
    ctx_hash: str | None = None
    if isinstance(raw, list):
        # P1#3：旧格式裸数组无 ir_sha256，明确拒绝，不许静默兼容
        items_raw = raw
        ir_sha256: str | None = None
        missing_reason: str | None = (
            "裁决文件为旧格式（JSON 数组，缺少必需的 ir_sha256 与上下文绑定哈希），"
            "已明确拒绝且禁止静默兼容；请使用本次 L2 暂停导出的 pending_review.json 填写后重试"
        )
    elif isinstance(raw, dict):
        items_raw = raw.get("adjudications")
        if not isinstance(items_raw, list):
            raise TypeError(f"裁决文件格式非法（需含 adjudications 数组）: {path}")
        raw_hash = raw.get("ir_sha256")
        if isinstance(raw_hash, str) and _SHA256_HEX_RE.match(raw_hash.strip().lower()):
            ir_sha256 = raw_hash.strip().lower()
            missing_reason = None
        else:
            ir_sha256 = None
            missing_reason = (
                "裁决文件缺少有效的 64 位 ir_sha256 绑定哈希（旧格式无哈希文件已明确拒绝，禁止静默兼容）；"
                "请使用本次 L2 暂停导出的 pending_review.json 填写后重试"
            )
        if missing_reason is None and ir_sha256 is not None:
            parsed_ctx, ctx_err = _parse_resolve_context(raw.get("context"))
            raw_ctx_hash = raw.get("context_sha256")
            if ctx_err is not None or parsed_ctx is None:
                missing_reason = (
                    f"裁决文件为旧格式或上下文不完整（{ctx_err}），已明确拒绝且禁止静默兼容；"
                    "请使用本次 L2 暂停导出的 pending_review.json 填写后重试"
                )
            elif not (isinstance(raw_ctx_hash, str) and _SHA256_HEX_RE.match(raw_ctx_hash.strip().lower())):
                missing_reason = (
                    "裁决文件缺少有效的 64 位 context_sha256 上下文绑定哈希（旧格式或已被剥离，禁止静默兼容）；"
                    "请使用本次 L2 暂停导出的 pending_review.json 填写后重试"
                )
            else:
                ctx_hash = raw_ctx_hash.strip().lower()
                expected_ctx_hash = compute_context_sha256(ir_sha256, parsed_ctx)
                if ctx_hash != expected_ctx_hash:
                    missing_reason = (
                        "裁决文件 context_sha256 与上下文摘要不匹配"
                        "（pending_review.json 上下文可能已被篡改），已硬熔断拦截"
                    )
                else:
                    ctx = parsed_ctx
    else:
        raise TypeError(f"裁决文件格式非法（需为含 ir_sha256 与 adjudications 的 JSON 对象）: {path}")

    result: list[AdjudicationItem] = []
    for entry in items_raw:
        if not isinstance(entry, dict):
            raise TypeError(f"裁决项必须为对象: {entry}")
        # 兼容直接编辑 pending_review.json（忽略辅助提示字段 message/suggestion/candidates/code）
        cleaned = {
            k: entry[k]
            for k in (
                "pin_or_field", "chosen_value", "reviewer_note", "allow_custom",
                "epad_x", "epad_y", "reviewer", "source",
            )
            if k in entry
        }
        result.append(AdjudicationItem.model_validate(cleaned))
    return AdjudicationBundle(
        items=result,
        ir_sha256=ir_sha256,
        context=ctx,
        context_sha256=ctx_hash,
        missing_hash_reason=missing_reason,
    )


def _write_pending_review(
    path: Path,
    report: VerificationReport,
    *,
    ir_sha256: str,
    ctx: ResolveContext,
    vlm_ocr_audit: VlmOcrAudit | None = None,
) -> Path:
    items: list[dict] = []
    prefill = (
        dict(vlm_ocr_audit.visual_candidate_prefill)
        if vlm_ocr_audit is not None and vlm_ocr_audit.visual_candidate_prefill
        else {}
    )
    for issue in report.issues:
        if issue.severity != "REVIEW_REQUIRED":
            continue
        entry: dict = {
            "pin_or_field": issue.subject or "",
            "chosen_value": "",
            "reviewer_note": "",
            "allow_custom": False,
            "candidates": list(issue.candidates),
            "code": issue.code,
            "message": issue.message,
            "suggestion": issue.suggestion or "",
        }
        if issue.code == "V4_EPAD_DIMS_MISSING":
            if prefill and ("epad_x" in prefill or "epad_y" in prefill):
                entry["epad_x"] = prefill.get("epad_x")
                entry["epad_y"] = prefill.get("epad_y")
                entry["candidate_label"] = prefill.get("candidate_label", "视觉候选·待确认")
                short_hashes = ", ".join(str(h)[:12] for h in (prefill.get("image_sha256s") or [])[:2])
                entry["source"] = (
                    f"视觉候选·待确认（VLM={prefill.get('vlm_model') or '—'}"
                    f"{'；图哈希=' + short_hashes if short_hashes else ''}"
                    f"；原因={str(prefill.get('reason') or '')[:60]}）"
                )[:200]
            else:
                entry["epad_x"] = None
                entry["epad_y"] = None
                entry["source"] = ""
            # 无论是否预填视觉候选，reviewer 必须留空由人类工程师明确签字确认！
            entry["reviewer"] = ""
        items.append(entry)
    ack_note = ""
    if any(i["code"] == "V3_CHANNEL_B_DEGRADED" for i in items):
        # 四审 #7（用户拍板）：通道 B 覆盖率降级项的签字值必须精确为固定字符串
        ack_note = (
            "通道 B 覆盖率降级项（CHANNEL_B_COVERAGE）的 chosen_value 必须逐字符填写 "
            "\"ACK_CHANNEL_B_DEGRADED\"——其他任何值一律拒绝，且该项不允许 "
            "allow_custom 自定义第三值；签字放行后报告仍永久保留 degraded 标注与覆盖率数值。"
        )
    epad_note = ""
    if any(i["code"] == "V4_EPAD_DIMS_MISSING" for i in items):
        epad_note = (
            "EPAD 尺寸缺失项（EPAD_DIMS）须填写 epad_x、epad_y（mm，> 0 且 max_mm 严格小于封装本体 min_mm）、"
            "reviewer（签字人，≤40 字符，不含控制符）与 source（数据来源说明，≤200 字符，如 \"查 Figure 7-1 人工量取\"），"
            "缺一或越界一律拒绝；放行后系统将全量重跑几何求解与 V1–V5 校验。"
        )
    context_sha256 = compute_context_sha256(ir_sha256, ctx)
    payload = {
        "part_number": report.subject,
        "ir_sha256": ir_sha256,
        "context": ctx.to_dict(),
        "context_sha256": context_sha256,
        "instructions": (
            "填写每条记录的 chosen_value 与 reviewer_note 后，使用 "
            "`--resolve pending_review.json` 重新运行即可签字放行 L2 软熔断。"
            "请保留顶层 ir_sha256、context、context_sha256 及同目录旁车文件（.meta.json / .truth.json）不变"
            "（--resolve 时强制做双向完整性校验，篡改 IR、旁车或上下文将硬熔断拦截；续跑时省略 --layers 将自动沿用原板层）。"
            "chosen_value 必须从 candidates 候选值白名单中选取；若双通道皆错需自定义第三值，"
            "须同时置 \"allow_custom\": true 并填写非空 reviewer_note"
            "（禁止电源/地保留名与非法字符，裁决后系统会重跑交叉校验复验）。"
            + ack_note
            + epad_note
        ),
        "adjudications": items,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8", newline="\n")
    return path


def _apply_resolved_pin_names(
    chip: ChipSpecIR,
    adjudications: list[AdjudicationItem],
) -> ChipSpecIR:
    """将人工签字裁决的非空引脚名回写到工作副本，确保落盘符号与裁决一致。"""
    if not adjudications:
        return chip
    by_pin = {
        a.pin_or_field.strip(): a.chosen_value.strip()
        for a in adjudications
        if not is_epad_adjudication_item(a)
        and a.pin_or_field.strip()
        and a.chosen_value.strip()
    }
    if not by_pin:
        return chip
    new_pins = [
        p.model_copy(update={"name": by_pin[p.number]}) if p.number in by_pin else p
        for p in chip.pin_table.pins
    ]
    new_table = chip.pin_table.model_copy(update={"pins": new_pins})
    return chip.model_copy(update={"pin_table": new_table})


def _apply_resolved_epad_dims(
    chip: ChipSpecIR,
    adjudications: list[AdjudicationItem],
) -> tuple[ChipSpecIR, dict | None]:
    """将白名单/边界校验放行的 L2 EPAD 人工补填尺寸回写到工作副本，并返回看板审计元数据。"""
    epad_hit = next((a for a in adjudications if is_epad_adjudication_item(a)), None)
    if epad_hit is None:
        return chip, None
    rx, ry, err = validate_epad_adjudication(epad_hit, chip.package)
    if err is not None or rx is None or ry is None:
        return chip, None
    updated_pkg = chip.package.model_copy(update={"epad_x": rx, "epad_y": ry})
    updated_chip = chip.model_copy(update={"package": updated_pkg})
    meta = {
        "epad_x_mm": rx.nom_mm,
        "epad_y_mm": ry.nom_mm,
        "reviewer": epad_hit.reviewer.strip(),
        "source": epad_hit.source.strip(),
        "reviewer_note": epad_hit.reviewer_note.strip(),
    }
    return updated_chip, meta


def _sync_layer_policy(chip: ChipSpecIR, board_layers: BoardLayerOption) -> ChipSpecIR:
    """按目标板层同步散热过孔工艺策略（6 层免费树脂塞孔，2/4 层筋位+盖孔安全兜底）。"""
    thermal = chip.rules.thermal_via_rule
    if thermal is None:
        return chip
    mode = thermal.via_in_pad_mode
    if mode != "none":
        mode = "resin_plugged_6l" if board_layers == 6 else "web_placed_or_tented_2l4l"
    new_thermal = thermal.model_copy(update={
        "board_layers": board_layers,
        "via_in_pad_mode": mode,
    })
    return chip.model_copy(update={
        "rules": chip.rules.model_copy(update={"thermal_via_rule": new_thermal}),
    })


def _solve_geometry(
    chip: ChipSpecIR,
    *,
    board_layers: BoardLayerOption,
) -> tuple[FootprintGeom | None, list[CheckIssue]]:
    """运行 Stage 4 封装/钢网/散热过孔求解，将工艺违规转为 L1 ERROR 而非未捕获崩溃。"""
    extra_issues: list[CheckIssue] = []
    try:
        footprint = solve_footprint(chip.package)
    except (ValueError, NotImplementedError) as exc:
        extra_issues.append(CheckIssue(
            severity="ERROR",
            code="V4_PACKAGE_DIM_INCONSISTENT",
            category="package",
            message=f"封装几何求解失败：{exc}",
            subject=chip.package.package_name,
            evidence_page=chip.package.evidence_page,
        ))
        return None, extra_issues

    thermal = chip.rules.thermal_via_rule
    via_mode = (
        thermal.via_in_pad_mode
        if thermal is not None
        else ("resin_plugged_6l" if board_layers == 6 else "web_placed_or_tented_2l4l")
    )
    footprint = footprint.model_copy(update={
        "board_layers": board_layers,
        "via_in_pad_mode": via_mode,
    })

    if (
        chip.package.has_exposed_pad
        and not is_dim_missing_or_nonpositive(chip.package.epad_x)
        and not is_dim_missing_or_nonpositive(chip.package.epad_y)
    ):
        # 零值/缺失 EPAD 与 None 同口径：跳过钢网/过孔求解（防 0×0 触发钢网违规 L1 误伤），
        # 留待 V4_EPAD_DIMS_MISSING L2 人工补填后重解。
        ex, ey = chip.package.epad_x.nom_mm, chip.package.epad_y.nom_mm
        try:
            stencil = solve_stencil(ex, ey)
            footprint.stencil_apertures = stencil.apertures
            footprint.stencil_summary = stencil.summary
            if thermal is not None:
                footprint.thermal_vias = solve_thermal_vias(ex, ey, thermal, stencil=stencil)
        except StencilViolationError as exc:
            extra_issues.append(CheckIssue(
                severity="ERROR",
                code="V5_IPC_PROCESS_VIOLATION",
                category="geometry",
                message=f"IPC-7525 钢网分块求解不达标：{exc}",
                subject=chip.package.package_name,
                evidence_page=chip.package.evidence_page,
            ))

    return footprint, extra_issues


_STALE_EDA_SUFFIXES = (".eprj3", ".esch2", ".epcb2", ".ecfg")


def _purge_stale_eda_files(out_dir: Path) -> list[str]:
    """四审 #6：熔断时清除输出目录中本次与**历史遗留**的全部 EDA 工程文件。

    零脏文件契约（Exit 2/3）必须在非空复用目录同样成立：递归删除 ``*.eprj3`` /
    ``*.esch2`` / ``*.epcb2`` / ``*.ecfg`` 与 ``rules_manifest.json``；报告类产物
    （``audit_report.html`` / ``verification_report.json`` / ``pending_review.json`` /
    ``chip_spec_ir.json``）保留供排障。返回被删除文件的相对路径列表。
    """
    out_dir = Path(out_dir)
    removed: list[str] = []
    if not out_dir.is_dir():
        return removed
    targets: list[Path] = []
    for suffix in _STALE_EDA_SUFFIXES:
        targets.extend(out_dir.rglob(f"*{suffix}"))
    targets.extend(out_dir.rglob("rules_manifest.json"))
    for p in sorted(set(targets)):
        if not p.is_file():
            continue
        try:
            p.unlink()
            removed.append(p.relative_to(out_dir).as_posix())
        except OSError:
            continue
    return removed


def _format_validation_error(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        parts = [
            f"{'.'.join(str(p) for p in err.get('loc', ())) or '<root>'}: {err.get('msg', '')}"
            for err in exc.errors(include_url=False)
        ]
        return "; ".join(parts) if parts else "Schema validation error"
    return redact_text(str(exc))


def _emit_validation_halt(out_dir: Path, message: str, *, code: str = "IR_VALIDATION_ERROR") -> None:
    """将 Schema / 提取解析错误统一收敛为结构化 JSON + 红牌 audit_report.html + Exit Code 2。"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    # 四审 #6：Validation 熔断同样清空输出目录中历史遗留的 EDA 工程文件
    _purge_stale_eda_files(out_dir)
    report = VerificationReport(
        subject="input",
        issues=[CheckIssue(severity="ERROR", code=code, category="schema", message=message)],
    )
    report_path = out_dir / "verification_report.json"
    report_path.write_text(report.model_dump_json(indent=2), encoding="utf-8", newline="\n")
    audit_html = write_validation_halt_html(out_dir / "audit_report.html", report, code=code)
    typer.echo(json.dumps({
        "status": "HARD_HALTED",
        "exit_code": 2,
        "summary": report.summary(),
        "report_path": str(report_path).replace("\\", "/"),
        "audit_report": str(audit_html).replace("\\", "/"),
        "errors": [i.model_dump() for i in report.issues],
    }, ensure_ascii=False, indent=2))
    raise typer.Exit(code=2)


def _run_verified_build(
    chip: ChipSpecIR,
    out_dir: Path,
    *,
    layers_override: BoardLayerOption | None = None,
    density_level: DensityLevel | None = None,
    truth: TruthTable | None = None,
    adjudication_bundle: AdjudicationBundle | None = None,
    dry_run: bool = False,
    validate: bool = False,
    channel_b_mode: str = "none",
    ingest_metrics: dict | None = None,
    vlm_coarse: VlmCoarsePinCheck | None = None,
    vlm_ocr_audit: VlmOcrAudit | None = None,
    design_guides: list[DesignGuideRecord] | None = None,
    rule_conflicts: list[RuleConflictRecord] | None = None,
    ir_source_path: Path | None = None,
    from_live_ingest: bool = False,
) -> None:
    """共享确定性构建管线：EPAD 别名归一 → 规则引脚归一 → 上下文/哈希完整性校验 → 求解 → V1~V5 → 三级熔断 → .eprj3。"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # P1#2：唯一 EPAD 别名归一贯穿 build 与 build-from-ir（57+EP 共存保持原样交 cross_check 触发 L1）
    chip = normalize_chip_pin_conventions(chip)
    chip = normalize_rule_pin_refs(chip)

    # 复审 P2：先对原始规范化 IR（任何 CLI --layers/--density 覆写之前）计算哈希；
    # 在线 build 目标板层在未发生 --layers 冲突时按构建目标同步。
    bound_ctx = adjudication_bundle.context if adjudication_bundle is not None else None
    sidecar_meta, sidecar_corrupt_err = (
        _load_ir_sidecar(ir_source_path) if ir_source_path is not None else (None, None)
    )

    param_mismatch_issues: list[CheckIssue] = []
    if layers_override is not None:
        if bound_ctx is not None and layers_override != bound_ctx.board_layers:
            param_mismatch_issues.append(CheckIssue(
                severity="ERROR",
                code="RESOLVE_LAYERS_MISMATCH",
                category="adjudication",
                message=(
                    f"--resolve 续跑不支持显式更改 --layers（L2 暂停绑定为 {bound_ctx.board_layers} 层板，"
                    f"本次显式传入 {layers_override} 层板）；请省略 --layers 沿用原板层，"
                    "或去掉 --resolve 按新板层重新建库"
                ),
                subject="BOARD_LAYERS",
                detail=f"bound.board_layers={bound_ctx.board_layers} vs cli.layers={layers_override}",
            ))
        effective_layers: BoardLayerOption = layers_override
    else:
        if chip.rules.thermal_via_rule is not None:
            effective_layers = chip.rules.thermal_via_rule.board_layers
        elif bound_ctx is not None:
            effective_layers = bound_ctx.board_layers
        elif chip.audit_context is not None:
            effective_layers = chip.audit_context.board_layers
        else:
            effective_layers = 4

    if (
        not from_live_ingest
        and adjudication_bundle is not None
        and density_level is not None
        and density_level != chip.package.density_level
    ):
        param_mismatch_issues.append(CheckIssue(
            severity="ERROR",
            code="RESOLVE_PARAM_MISMATCH",
            category="adjudication",
            message=(
                f"--resolve 续跑不支持显式更改 --density（原 IR 为 {chip.package.density_level} 档，"
                f"本次显式传入 {density_level} 档）；请省略 --density 沿用原配置，或去掉 --resolve 重新建库"
            ),
            subject="DENSITY_LEVEL",
            detail=f"ir.density_level={chip.package.density_level} vs cli.density={density_level}",
        ))

    if from_live_ingest and not param_mismatch_issues:
        if density_level is not None and chip.package.density_level != density_level:
            chip = chip.model_copy(
                update={"package": chip.package.model_copy(update={"density_level": density_level})},
            )
        chip = _sync_layer_policy(chip, effective_layers)

    # 原始规范化 IR 哈希（build-from-ir 严格在任何 --layers/--density 覆写前计算！）
    raw_ir_sha256 = compute_chip_ir_sha256(chip)

    # 三审 P1-1 / P1-2 / P1-3 / P2-1：三方一致性校验（IR 内嵌 audit_context ↔ pending ↔ 旁车 .meta.json）
    integrity_issues: list[CheckIssue] = []
    carried_manual_epad_info: dict | None = None
    carried_vlm_ocr_audit: VlmOcrAudit | None = vlm_ocr_audit
    embedded_audit = chip.audit_context
    carried_design_guides: list[DesignGuideRecord] = (
        list(design_guides)
        if design_guides
        else (list(embedded_audit.design_guides) if embedded_audit is not None else [])
    )
    carried_rule_conflicts: list[RuleConflictRecord] = (
        list(rule_conflicts)
        if rule_conflicts
        else (list(embedded_audit.rule_conflicts) if embedded_audit is not None else [])
    )

    if adjudication_bundle is not None:
        if adjudication_bundle.missing_hash_reason is not None:
            integrity_issues.append(CheckIssue(
                severity="ERROR",
                code="IR_INTEGRITY_MISMATCH",
                category="integrity",
                message=adjudication_bundle.missing_hash_reason,
                subject="IR_SHA256",
                detail=f"当前规范化 IR SHA-256={raw_ir_sha256}",
            ))
        elif (
            not (from_live_ingest and param_mismatch_issues)
            and adjudication_bundle.ir_sha256 != raw_ir_sha256
        ):
            integrity_issues.append(CheckIssue(
                severity="ERROR",
                code="IR_INTEGRITY_MISMATCH",
                category="integrity",
                message=(
                    "裁决文件绑定的 ir_sha256 与当前待构建 ChipSpecIR 不匹配"
                    "（IR 可能已被篡改本体/删规则/改引脚名或版本漂移），已硬熔断拦截"
                ),
                subject="IR_SHA256",
                detail=(
                    f"resolve.ir_sha256={adjudication_bundle.ir_sha256} vs "
                    f"current.ir_sha256={raw_ir_sha256}"
                ),
            ))
        elif bound_ctx is not None and not param_mismatch_issues:
            # P1-2：无论是否传 --layers，--resolve 时强制核对 bound_ctx.board_layers == IR thermal_via_rule.board_layers
            if (
                chip.rules.thermal_via_rule is not None
                and chip.rules.thermal_via_rule.board_layers != bound_ctx.board_layers
            ):
                integrity_issues.append(CheckIssue(
                    severity="ERROR",
                    code="IR_INTEGRITY_MISMATCH",
                    category="integrity",
                    message=(
                        f"裁决上下文绑定的 board_layers({bound_ctx.board_layers}) 与 IR "
                        f"thermal_via_rule.board_layers({chip.rules.thermal_via_rule.board_layers}) 不一致，已硬熔断拦截"
                    ),
                    subject="BOARD_LAYERS",
                ))

            # 三审上下文锚点：若 IR 内嵌了 audit_context，必须与 pending.context 逐项一致（拦截只改 pending 重算哈希！）
            if embedded_audit is not None:
                emb_err = _verify_embedded_audit_against_context(
                    embedded_audit, bound_ctx, label="pending_review.json 上下文",
                )
                if emb_err is not None:
                    integrity_issues.append(CheckIssue(
                        severity="ERROR",
                        code="IR_INTEGRITY_MISMATCH",
                        category="integrity",
                        message=f"IR 内嵌审计锚点与裁决上下文不一致（疑似单文件篡改），已硬熔断拦截：{emb_err}",
                        subject="IR_AUDIT_CONTEXT",
                    ))
            elif not from_live_ingest and (
                bound_ctx.sidecar_required
                or bound_ctx.channel_b_mode not in ("offline_ir", "none", "")
            ):
                integrity_issues.append(CheckIssue(
                    severity="ERROR",
                    code="IR_INTEGRITY_MISMATCH",
                    category="integrity",
                    message=(
                        "裁决上下文要求 IR 内嵌 audit_context 审计锚点，但当前 IR 缺少 audit_context"
                        "（疑似剥离审计锚点或替换 IR 文件），已硬熔断拦截"
                    ),
                    subject="IR_AUDIT_CONTEXT",
                ))

            if sidecar_corrupt_err is not None:
                integrity_issues.append(CheckIssue(
                    severity="ERROR",
                    code="IR_INTEGRITY_MISMATCH",
                    category="integrity",
                    message=f"旁车元数据损坏，无法完成上下文完整性校验：{sidecar_corrupt_err}",
                    subject="SIDECAR_CONTEXT",
                ))
            elif not from_live_ingest and not integrity_issues:
                needs_sidecar = (
                    bound_ctx.sidecar_required
                    or (bound_ctx.channel_b_mode not in ("offline_ir", "none", ""))
                    or (embedded_audit is not None and _audit_context_requires_sidecar(embedded_audit))
                )
                if needs_sidecar:
                    if sidecar_meta is None:
                        integrity_issues.append(CheckIssue(
                            severity="ERROR",
                            code="IR_INTEGRITY_MISMATCH",
                            category="integrity",
                            message=(
                                "裁决上下文要求旁车元数据（chip_spec_ir.meta.json），但旁车缺失"
                                "（可能已被删除或仅复制了 IR 与 pending_review.json 到他处）；"
                                "禁止静默回退 offline_ir，已硬熔断拦截"
                            ),
                            subject="SIDECAR_CONTEXT",
                            detail=f"bound.channel_b_mode={bound_ctx.channel_b_mode}, sidecar_required=True",
                        ))
                    else:
                        _, sc_err = _verify_sidecar_self_and_context(
                            sidecar_meta,
                            expected_ir_sha256=raw_ir_sha256,
                            bound_ctx=bound_ctx,
                            embedded_audit=embedded_audit,
                        )
                        if sc_err is not None:
                            integrity_issues.append(CheckIssue(
                                severity="ERROR",
                                code="IR_INTEGRITY_MISMATCH",
                                category="integrity",
                                message=f"旁车元数据与裁决上下文不一致，已硬熔断拦截：{sc_err}",
                                subject="SIDECAR_CONTEXT",
                            ))
                        else:
                            channel_b_mode = bound_ctx.channel_b_mode
                            if ingest_metrics is None and isinstance(sidecar_meta.get("ingest_metrics"), dict):
                                ingest_metrics = sidecar_meta["ingest_metrics"]
                            if isinstance(sidecar_meta.get("manual_epad_fill"), dict):
                                carried_manual_epad_info = sidecar_meta["manual_epad_fill"]
                            if carried_vlm_ocr_audit is None and sidecar_meta.get("vlm_ocr_audit") is not None:
                                carried_vlm_ocr_audit = extract_vlm_ocr_audit(sidecar_meta.get("vlm_ocr_audit"))
                elif sidecar_meta is not None:
                    # 即使 pending 声称 offline_ir/无需旁车，若同目录存在旁车仍须做完整自洽与三方核对，防伪造降级
                    _, sc_err = _verify_sidecar_self_and_context(
                        sidecar_meta,
                        expected_ir_sha256=raw_ir_sha256,
                        bound_ctx=bound_ctx,
                        embedded_audit=embedded_audit,
                    )
                    if sc_err is not None:
                        integrity_issues.append(CheckIssue(
                            severity="ERROR",
                            code="IR_INTEGRITY_MISMATCH",
                            category="integrity",
                            message=f"旁车元数据与裁决上下文不一致，已硬熔断拦截：{sc_err}",
                            subject="SIDECAR_CONTEXT",
                        ))
                    elif isinstance(sidecar_meta.get("manual_epad_fill"), dict):
                        carried_manual_epad_info = sidecar_meta["manual_epad_fill"]
                    if not sc_err and carried_vlm_ocr_audit is None and sidecar_meta.get("vlm_ocr_audit") is not None:
                        carried_vlm_ocr_audit = extract_vlm_ocr_audit(sidecar_meta.get("vlm_ocr_audit"))
            elif from_live_ingest and not integrity_issues:
                # 在线 build --resolve：校验实时提取模式与 ingest_metrics 摘要未漂移
                if channel_b_mode != bound_ctx.channel_b_mode:
                    integrity_issues.append(CheckIssue(
                        severity="ERROR",
                        code="IR_INTEGRITY_MISMATCH",
                        category="integrity",
                        message=(
                            f"实时通道 B 模式（{channel_b_mode}）与裁决上下文绑定模式"
                            f"（{bound_ctx.channel_b_mode}）不一致，已硬熔断拦截"
                        ),
                        subject="SIDECAR_CONTEXT",
                    ))
                live_ing_hash = compute_ingest_audit_sha256(extract_ingest_audit(ingest_metrics))
                if live_ing_hash != bound_ctx.ingest_metrics_sha256:
                    integrity_issues.append(CheckIssue(
                        severity="ERROR",
                        code="IR_INTEGRITY_MISMATCH",
                        category="integrity",
                        message=(
                            "实时提取摘要（ingest_metrics）与裁决上下文绑定的 ingest_metrics_sha256 不匹配，"
                            "已硬熔断拦截"
                        ),
                        subject="SIDECAR_CONTEXT",
                    ))
                # P2：在线 --resolve 补 vlm_ocr_sha256 / design_guides_sha256 / rule_conflicts_sha256 校验
                if bound_ctx.vlm_ocr_sha256 is not None:
                    live_vlm_hash = compute_vlm_ocr_audit_sha256(carried_vlm_ocr_audit)
                    if live_vlm_hash != bound_ctx.vlm_ocr_sha256:
                        integrity_issues.append(CheckIssue(
                            severity="ERROR",
                            code="IR_INTEGRITY_MISMATCH",
                            category="integrity",
                            message=(
                                "实时 VLM+OCR 三方对账审计哈希与裁决上下文绑定的 vlm_ocr_sha256 不匹配"
                                "（VLM 读数/OCR 原文/渲染图可能已漂移或被篡改），已硬熔断拦截"
                            ),
                            subject="VLM_OCR_CONTEXT",
                            detail=(
                                f"bound.vlm_ocr_sha256={bound_ctx.vlm_ocr_sha256} vs "
                                f"live={live_vlm_hash}"
                            ),
                        ))
                # P0②：在线 --resolve 无条件比对 design_guides_sha256 与 rule_conflicts_sha256（None 也比，防反向注入）
                live_dg_hash = compute_design_guides_sha256(carried_design_guides)
                if live_dg_hash != bound_ctx.design_guides_sha256:
                    integrity_issues.append(CheckIssue(
                        severity="ERROR",
                        code="IR_INTEGRITY_MISMATCH",
                        category="integrity",
                        message=(
                            "实时设计指南清单哈希与裁决上下文绑定的 design_guides_sha256 不匹配"
                            "（设计指南 PDF 可能已替换、篡改或反向注入），已硬熔断拦截"
                        ),
                        subject="DESIGN_GUIDE_SHA256",
                        detail=(
                            f"bound.design_guides_sha256={bound_ctx.design_guides_sha256} vs "
                            f"live={live_dg_hash}"
                        ),
                    ))
                live_rc_hash = compute_rule_conflicts_sha256(carried_rule_conflicts)
                if live_rc_hash != bound_ctx.rule_conflicts_sha256:
                    integrity_issues.append(CheckIssue(
                        severity="ERROR",
                        code="IR_INTEGRITY_MISMATCH",
                        category="integrity",
                        message=(
                            "实时规则冲突清单哈希与裁决上下文绑定的 rule_conflicts_sha256 不匹配"
                            "（冲突清单可能已漂移、篡改或反向注入），已硬熔断拦截"
                        ),
                        subject="RULE_CONFLICTS_SHA256",
                        detail=(
                            f"bound.rule_conflicts_sha256={bound_ctx.rule_conflicts_sha256} vs "
                            f"live={live_rc_hash}"
                        ),
                    ))

            # truth_table 快照校验与无损恢复（deterministic_table / cross_model / ground_truth 无 --truth 续跑）
            if not integrity_issues:
                if truth:
                    actual_truth_hash = compute_truth_table_sha256(truth)
                    if actual_truth_hash != bound_ctx.truth_table_sha256:
                        integrity_issues.append(CheckIssue(
                            severity="ERROR",
                            code="IR_INTEGRITY_MISMATCH",
                            category="integrity",
                            message=(
                                "本次传入的真值表哈希与裁决上下文绑定的 truth_table_sha256 不匹配"
                                "（真值文件可能已被替换或篡改），已硬熔断拦截"
                            ),
                            subject="TRUTH_SNAPSHOT",
                            detail=(
                                f"bound.truth_table_sha256={bound_ctx.truth_table_sha256} vs "
                                f"actual={actual_truth_hash}"
                            ),
                        ))
                elif bound_ctx.truth_table_sha256 is not None:
                    if ir_source_path is None:
                        integrity_issues.append(CheckIssue(
                            severity="ERROR",
                            code="IR_INTEGRITY_MISMATCH",
                            category="integrity",
                            message="裁决上下文绑定了 truth_table 快照，但本次运行无真值表输入，已硬熔断拦截",
                            subject="TRUTH_SNAPSHOT",
                        ))
                    else:
                        restored_truth, snap_err = _load_truth_snapshot(ir_source_path)
                        if snap_err is not None or not restored_truth:
                            integrity_issues.append(CheckIssue(
                                severity="ERROR",
                                code="IR_INTEGRITY_MISMATCH",
                                category="integrity",
                                message=(
                                    f"裁决上下文绑定了 truth_table 快照但未提供 --truth，"
                                    f"且无法加载旁车真值快照（{snap_err or '空表'}）；"
                                    "禁止降级续跑，已硬熔断拦截"
                                ),
                                subject="TRUTH_SNAPSHOT",
                            ))
                        else:
                            snap_hash = compute_truth_table_sha256(restored_truth)
                            if snap_hash != bound_ctx.truth_table_sha256:
                                integrity_issues.append(CheckIssue(
                                    severity="ERROR",
                                    code="IR_INTEGRITY_MISMATCH",
                                    category="integrity",
                                    message=(
                                        "旁车真值快照（chip_spec_ir.truth.json）SHA-256 与裁决上下文不匹配"
                                        "（快照可能已被篡改），已硬熔断拦截"
                                    ),
                                    subject="TRUTH_SNAPSHOT",
                                    detail=(
                                        f"bound.truth_table_sha256={bound_ctx.truth_table_sha256} vs "
                                        f"snapshot={snap_hash}"
                                    ),
                                ))
                            else:
                                truth = restored_truth
    else:
        # 三审 P1-1：无 --resolve 路径若存在 .meta.json，必须完整校验 context_sha256/ir_sha256/channel_b_mode/
        # ingest_metrics_sha256/manual_epad_fill_sha256 及与 IR 内嵌 audit_context 的一致性；
        # 失败一律 IR_INTEGRITY_MISMATCH Exit 2 清脏，绝不采信损坏旁车的 ingest_metrics！
        if sidecar_corrupt_err is not None:
            integrity_issues.append(CheckIssue(
                severity="ERROR",
                code="IR_INTEGRITY_MISMATCH",
                category="integrity",
                message=f"旁车元数据损坏（绝不采信损坏旁车）：{sidecar_corrupt_err}",
                subject="SIDECAR_CONTEXT",
            ))
        elif sidecar_meta is not None:
            sc_ctx, sc_err = _verify_sidecar_self_and_context(
                sidecar_meta,
                expected_ir_sha256=raw_ir_sha256,
                bound_ctx=None,
                embedded_audit=embedded_audit,
            )
            if sc_err is not None or sc_ctx is None:
                integrity_issues.append(CheckIssue(
                    severity="ERROR",
                    code="IR_INTEGRITY_MISMATCH",
                    category="integrity",
                    message=f"旁车元数据完整性校验失败（绝不采信损坏旁车）：{sc_err}",
                    subject="SIDECAR_CONTEXT",
                ))
            else:
                if ingest_metrics is None and isinstance(sidecar_meta.get("ingest_metrics"), dict):
                    ingest_metrics = sidecar_meta["ingest_metrics"]
                if channel_b_mode == "offline_ir" and sc_ctx.channel_b_mode not in ("offline_ir", "none", ""):
                    channel_b_mode = sc_ctx.channel_b_mode
                if isinstance(sidecar_meta.get("manual_epad_fill"), dict):
                    carried_manual_epad_info = sidecar_meta["manual_epad_fill"]
                if carried_vlm_ocr_audit is None and sidecar_meta.get("vlm_ocr_audit") is not None:
                    carried_vlm_ocr_audit = extract_vlm_ocr_audit(sidecar_meta.get("vlm_ocr_audit"))
                if sc_ctx.truth_table_sha256 is not None:
                    if truth:
                        if compute_truth_table_sha256(truth) != sc_ctx.truth_table_sha256:
                            integrity_issues.append(CheckIssue(
                                severity="ERROR",
                                code="IR_INTEGRITY_MISMATCH",
                                category="integrity",
                                message="本次传入的真值表哈希与旁车元数据绑定的 truth_table_sha256 不匹配",
                                subject="TRUTH_SNAPSHOT",
                            ))
                    elif ir_source_path is not None:
                        restored_truth, snap_err = _load_truth_snapshot(ir_source_path)
                        if snap_err is not None or not restored_truth:
                            integrity_issues.append(CheckIssue(
                                severity="ERROR",
                                code="IR_INTEGRITY_MISMATCH",
                                category="integrity",
                                message=f"旁车元数据声明了 truth_table 快照但快照不可用（{snap_err or '空表'}）",
                                subject="TRUTH_SNAPSHOT",
                            ))
                        elif compute_truth_table_sha256(restored_truth) != sc_ctx.truth_table_sha256:
                            integrity_issues.append(CheckIssue(
                                severity="ERROR",
                                code="IR_INTEGRITY_MISMATCH",
                                category="integrity",
                                message="旁车真值快照 SHA-256 与旁车元数据不匹配（快照可能已被篡改）",
                                subject="TRUTH_SNAPSHOT",
                            ))
                        else:
                            truth = restored_truth
        elif not from_live_ingest and embedded_audit is not None and _audit_context_requires_sidecar(embedded_audit):
            # IR 内嵌审计锚点表明存在在线上下文/人工补填旁车，但旁车已被删除 → 拒绝静默回退 offline_ir
            integrity_issues.append(CheckIssue(
                severity="ERROR",
                code="IR_INTEGRITY_MISMATCH",
                category="integrity",
                message=(
                    "IR 内嵌 audit_context 要求同目录旁车元数据（chip_spec_ir.meta.json），"
                    "但旁车缺失（禁止静默回退 offline_ir），已硬熔断拦截"
                ),
                subject="SIDECAR_CONTEXT",
            ))

    # P2：build-from-ir 复核盘上 vlm_evidence 渲染 PNG 与 IR 内嵌哈希一致（篡改/缺失即 L1 Exit 2）
    if ir_source_path is not None and not from_live_ingest:
        png_err = _verify_vlm_evidence_pngs(
            embedded_audit.vlm_ocr_audit if embedded_audit is not None else None,
            ir_source_path,
        )
        if png_err is not None:
            integrity_issues.append(CheckIssue(
                severity="ERROR",
                code="IR_INTEGRITY_MISMATCH",
                category="integrity",
                message=f"vlm_evidence 渲染图复核失败，已硬熔断拦截：{png_err}",
                subject="VLM_EVIDENCE_PNG",
            ))
        # 设计指南 PDF 文件 SHA-256 复核（篡改/缺失 fail-closed）
        dg_err = _verify_design_guide_files(carried_design_guides, ir_source_path)
        if dg_err is not None:
            integrity_issues.append(CheckIssue(
                severity="ERROR",
                code="IR_INTEGRITY_MISMATCH",
                category="integrity",
                message=f"设计指南审计链复核失败，已硬熔断拦截：{dg_err}",
                subject="DESIGN_GUIDE_SHA256",
            ))

    # 仅在未触发参数冲突或完整性错误时应用 CLI 覆写
    if not from_live_ingest and not param_mismatch_issues and not integrity_issues:
        if density_level is not None and chip.package.density_level != density_level:
            chip = chip.model_copy(
                update={"package": chip.package.model_copy(update={"density_level": density_level})},
            )
        chip = _sync_layer_policy(chip, effective_layers)

    footprint, solver_issues = _solve_geometry(chip, board_layers=effective_layers)
    # 四审 #8：先产出原始问题清单（V3_IO_NAME_DIFF 携带双通道候选值 candidates），
    # 再前置所有 L1 错误（solver_issues / vlm_coarse / 参数冲突 / P1 完整性校验），
    # 最后执行原子批裁决 apply_adjudications。
    report = cross_check(
        chip,
        footprint=footprint,
        truth=truth,
        channel_b_mode=channel_b_mode,
        rule_conflicts=carried_rule_conflicts,
    )
    for issue in solver_issues:
        report.add_issue(issue)

    # P2#6 + 强审①：vlm_coarse 总脚数 L1 判定前置到 apply_adjudications 之前；
    # 分开比对外围脚数与含 EPAD 总脚数——56 外围 + EPAD = 57 不判冲突。
    if vlm_coarse is not None and vlm_coarse.total_pin_count > 0:
        actual_total = len(chip.pin_table.pins)
        peripheral_count = chip.package.pin_count
        matches_total = vlm_coarse.total_pin_count == actual_total
        matches_peripheral = (
            chip.package.has_exposed_pad
            and vlm_coarse.total_pin_count == peripheral_count
            and actual_total == peripheral_count + 1
        )
        if not (matches_total or matches_peripheral):
            epad_note = "+EPAD" if chip.package.has_exposed_pad else ""
            report.add_issue(CheckIssue(
                severity="ERROR",
                code="V1_PIN_COUNT_MISMATCH",
                category="pin_table",
                message=(
                    f"VLM 粗粒度总脚数核对冲突：通道 A 提取 {actual_total} 脚"
                    f"（外围 {peripheral_count}{epad_note}） "
                    f"vs VLM 图示识别 {vlm_coarse.total_pin_count} 脚"
                ),
                subject=chip.part_number,
            ))

    # 复审 P1：复核当前计算出的通道 B 覆盖结果与裁决上下文绑定值一致
    if bound_ctx is not None and not integrity_issues and not param_mismatch_issues:
        cov_mismatches: list[str] = []
        if report.channel_b_mode != bound_ctx.channel_b_mode:
            cov_mismatches.append(f"mode({report.channel_b_mode}!={bound_ctx.channel_b_mode})")
        if report.channel_b_verified_pins != bound_ctx.channel_b_verified_pins:
            cov_mismatches.append(
                f"verified({report.channel_b_verified_pins}!={bound_ctx.channel_b_verified_pins})"
            )
        if report.channel_b_total_pins != bound_ctx.channel_b_total_pins:
            cov_mismatches.append(
                f"total({report.channel_b_total_pins}!={bound_ctx.channel_b_total_pins})"
            )
        if not _float_opt_eq(report.channel_b_coverage, bound_ctx.channel_b_coverage):
            cov_mismatches.append(
                f"coverage({report.channel_b_coverage}!={bound_ctx.channel_b_coverage})"
            )
        if report.channel_b_degraded != bound_ctx.channel_b_degraded:
            cov_mismatches.append(
                f"degraded({report.channel_b_degraded}!={bound_ctx.channel_b_degraded})"
            )
        if cov_mismatches:
            integrity_issues.append(CheckIssue(
                severity="ERROR",
                code="IR_INTEGRITY_MISMATCH",
                category="integrity",
                message=(
                    "通道 B 覆盖结果与裁决上下文绑定摘要不一致，已硬熔断拦截："
                    + ", ".join(cov_mismatches)
                ),
                subject="CHANNEL_B_COVERAGE",
            ))

    for issue in param_mismatch_issues:
        report.add_issue(issue)
    for issue in integrity_issues:
        report.add_issue(issue)

    blocked_before_adjudication = bool(param_mismatch_issues) or bool(integrity_issues)
    accepted_adjudications: list[AdjudicationItem] = []
    if adjudication_bundle is not None and not blocked_before_adjudication:
        if adjudication_bundle.items:
            accepted_adjudications = apply_adjudications(
                report, adjudication_bundle.items, package=chip.package,
            )
        # 三审 P1-2：--resolve 零有效命中（空 adjudications 或全 UNUSED / 无待裁决项）时拒绝 Exit 2，禁止静默 Exit 0
        has_reject_or_incomplete = any(
            i.code in ("ADJUDICATION_REJECTED", "ADJUDICATION_INCOMPLETE", "ADJUDICATION_NON_L2_REJECTED")
            for i in report.issues
        )
        if (
            not accepted_adjudications
            and not report.hard_halted
            and (not adjudication_bundle.items or not has_reject_or_incomplete or not report.needs_review)
        ):
            report.add_issue(CheckIssue(
                severity="ERROR",
                code="ADJUDICATION_NO_EFFECTIVE_MATCH",
                category="adjudication",
                message=(
                    "--resolve 裁决文件零有效命中（adjudications 为空或全部未命中待裁决项 UNUSED），"
                    "已拒绝且禁止静默 Exit 0 放行"
                ),
                subject="ADJUDICATION_RESOLVE",
            ))

    # 四审 #7：离线 build-from-ir 豁免覆盖率门禁，但必须显式标注"离线/未经提取验证"
    if channel_b_mode == "offline_ir":
        report.add_issue(CheckIssue(
            severity="INFO",
            code="CHANNEL_B_OFFLINE",
            category="channel_b",
            message="离线 build-from-ir 模式（离线/未经提取验证）：数据来自用户提供的 IR，"
                    "未经真实 PDF 双通道提取，不适用通道 B 覆盖率门禁",
            subject="CHANNEL_B_COVERAGE",
        ))
    # 阶段一 B 方案：若定位到无文字层高矢量机械图页（如 ESP32-S3 P77/78、BQ25895 P62–64），在报告中显式标注
    vec_pkg_pages = (ingest_metrics or {}).get("located", {}).get("vector_only_package_pages") or []
    if vec_pkg_pages:
        pages_str = ", ".join(str(p) for p in vec_pkg_pages)
        first_page = int(vec_pkg_pages[0]) if str(vec_pkg_pages[0]).isdigit() else None
        report.add_issue(CheckIssue(
            severity="INFO",
            code="INGEST_VECTOR_ONLY_PACKAGE_PAGES",
            category="package",
            message=(
                f"检测到无文字层高矢量机械图页（vector-only）：p.{pages_str}；"
                "纯文本提取无法读取图中尺寸数值，建议启用 --use-vlm 或人工查图补填"
            ),
            subject="VECTOR_PACKAGE_PAGES",
            evidence_page=first_page,
        ))
    # 矢量页 VLM+OCR 双路提取与三方对账日志留痕（显式区分触发/跳过/自动填入/候选待确认）
    if carried_vlm_ocr_audit is not None:
        if not carried_vlm_ocr_audit.triggered:
            report.add_issue(CheckIssue(
                severity="INFO",
                code="VLM_NOT_TRIGGERED",
                category="package",
                message=f"VLM 视觉通道未触发：{carried_vlm_ocr_audit.trigger_reason}",
                subject="VLM_OCR",
            ))
        elif carried_vlm_ocr_audit.auto_applied and carried_vlm_ocr_audit.source == "vlm+ocr":
            short_hashes = ", ".join(
                img.sha256[:12] for img in carried_vlm_ocr_audit.rendered_images[:2]
            )
            report.add_issue(CheckIssue(
                severity="INFO",
                code="V4_EPAD_VLM_OCR_AUTO",
                category="package",
                message=(
                    f"EPAD 尺寸由 vlm+ocr 三方对账一致自动填入"
                    f"（VLM={carried_vlm_ocr_audit.vlm_model}，"
                    f"OCR={carried_vlm_ocr_audit.ocr_engine}"
                    f"{'，图哈希=' + short_hashes if short_hashes else ''}）"
                ),
                subject="EPAD_DIMS",
                detail=carried_vlm_ocr_audit.summary_reason,
            ))
        elif carried_vlm_ocr_audit.source == "vlm_candidate":
            report.add_issue(CheckIssue(
                severity="INFO",
                code="V4_EPAD_VLM_CANDIDATE_PREFILLED",
                category="package",
                message=(
                    f"VLM+OCR 三方对账未一致，已降级 L2 黄屏并预填「视觉候选·待确认」："
                    f"{carried_vlm_ocr_audit.summary_reason}"
                ),
                subject="EPAD_DIMS",
                detail=carried_vlm_ocr_audit.summary_reason,
            ))
    # P2#6：分步裁决携带的 EPAD 人工补填审计信息落入本次校验日志，永不丢失
    if carried_manual_epad_info is not None and not any(
        i.code == "V4_EPAD_DIMS_MISSING" for i in report.issues
    ):
        c_rev = str(carried_manual_epad_info.get("reviewer") or "").strip()
        c_src = str(carried_manual_epad_info.get("source") or "").strip()
        c_x = carried_manual_epad_info.get("epad_x_mm")
        c_y = carried_manual_epad_info.get("epad_y_mm")
        dim_txt = (
            f"{float(c_x):.2f} × {float(c_y):.2f} mm"
            if isinstance(c_x, (int, float)) and isinstance(c_y, (int, float))
            else "已补填"
        )
        report.add_issue(CheckIssue(
            severity="INFO",
            code="V4_EPAD_MANUAL_FILL_CARRIED",
            category="package",
            message=(
                f"EPAD 尺寸来自前序 L2 人工补填（{dim_txt}；签字：{c_rev or '—'}；"
                f"来源：{c_src or '—'}）"
            ),
            subject="EPAD_DIMS",
            detail=f"［已人工补填放行 → EPAD {dim_txt}；签字：{c_rev}；来源：{c_src}］",
        ))

    # 四审 #8 + 阶段二：签字改名或人工补填 EPAD 尺寸后，必须全量重跑几何求解与交叉校验复验——
    # 绝不因人工签字跳过任何 V1–V5 校验（如补填 6.0×6.0 仍会撞 V4 EPAD 间隙 < 0.20mm / 钢网违规 → L1 Exit 2）。
    resolved_chip = chip
    remaining_rule_conflicts: list[RuleConflictRecord] = list(carried_rule_conflicts)
    manual_epad_info: dict | None = carried_manual_epad_info
    if accepted_adjudications:
        resolved_chip = _apply_resolved_pin_names(resolved_chip, accepted_adjudications)
        resolved_chip, remaining_rule_conflicts, conflict_trace_issues = (
            _apply_resolved_rule_conflicts(
                resolved_chip, remaining_rule_conflicts, accepted_adjudications,
            )
        )
        for trace_issue in conflict_trace_issues:
            report.add_issue(trace_issue)
        resolved_chip, new_epad_info = _apply_resolved_epad_dims(
            resolved_chip, accepted_adjudications,
        )
        if new_epad_info is not None:
            manual_epad_info = new_epad_info
        non_epad_adjudications = [
            a for a in accepted_adjudications if not is_epad_adjudication_item(a)
        ]
        if new_epad_info is not None:
            footprint, re_solver_issues = _solve_geometry(
                resolved_chip, board_layers=effective_layers,
            )
            for issue in re_solver_issues:
                report.add_issue(issue)
        recheck = cross_check(
            resolved_chip, footprint=footprint, truth=truth,
            adjudications=non_epad_adjudications,
            channel_b_mode=channel_b_mode,
            rule_conflicts=remaining_rule_conflicts,
        )
        existing_sigs = {(i.severity, i.code, i.subject, i.message) for i in report.issues}
        for i in recheck.issues:
            sig = (i.severity, i.code, i.subject, i.message)
            keep_issue = (
                i.severity in ("ERROR", "REVIEW_REQUIRED")
                or (
                    new_epad_info is not None
                    and i.severity in ("WARNING", "INFO")
                    and i.code != "ADJUDICATION_UNUSED"
                )
            )
            if keep_issue and sig not in existing_sigs:
                report.add_issue(i)
                existing_sigs.add(sig)

    report_path = out_dir / "verification_report.json"
    report_path.write_text(report.model_dump_json(indent=2), encoding="utf-8", newline="\n")

    # P3#9：无论通过或 L1/L2 熔断，预览符号一律基于 resolved_chip.pin_table 生成
    preview_symbol = (
        build_symbol_layout(resolved_chip.pin_table, resolved_chip.part_number)
        if resolved_chip.pin_table.pins
        else None
    )

    # ★ L1 硬熔断：Exit Code 2，严禁写入任何 .eprj3 / .esch2 / .epcb2 文件（允许产出红牌审查报告）
    if report.hard_halted:
        # 四审 #6：非空复用目录同样成立零脏文件契约——清除本次与历史遗留的 EDA 工程文件
        _purge_stale_eda_files(out_dir)
        audit_html = write_audit_report_html(
            out_dir / "audit_report.html",
            resolved_chip,
            report,
            footprint=footprint,
            symbol=preview_symbol,
            truth=truth,
            channel_b_mode=channel_b_mode,
            board_layers=effective_layers,
            ingest_metrics=ingest_metrics,
            manual_epad_info=manual_epad_info,
            # P2：L1 红牌同样补传 VLM+OCR 三方对账审计（missing_fields 动态来源标注不缺位）
            vlm_ocr_audit=carried_vlm_ocr_audit,
            project_generated=False,
        )
        typer.echo(json.dumps({
            "status": "HARD_HALTED",
            "exit_code": 2,
            "summary": report.summary(),
            "channel_b_mode": channel_b_mode,
            "channel_b_coverage": report.channel_b_coverage,
            "channel_b_degraded": report.channel_b_degraded,
            "report_path": str(report_path).replace("\\", "/"),
            "audit_report": str(audit_html).replace("\\", "/"),
            "errors": [i.model_dump() for i in report.issues if i.severity == "ERROR"],
            **({"manual_epad_fill": manual_epad_info} if manual_epad_info else {}),
            **({"vlm_ocr_summary": {
                "triggered": carried_vlm_ocr_audit.triggered,
                "reconcile_status": carried_vlm_ocr_audit.reconcile_status,
                "source": carried_vlm_ocr_audit.source,
                "vlm_model": carried_vlm_ocr_audit.vlm_model,
                "ocr_engine": carried_vlm_ocr_audit.ocr_engine,
                "auto_applied": carried_vlm_ocr_audit.auto_applied,
                "image_sha256s": [img.sha256 for img in carried_vlm_ocr_audit.rendered_images],
            }} if carried_vlm_ocr_audit is not None else {}),
            **({"ingest": ingest_metrics} if ingest_metrics else {}),
        }, ensure_ascii=False, indent=2))
        raise typer.Exit(code=2)

    out_ingest_audit = extract_ingest_audit(ingest_metrics)
    out_manual_audit = extract_manual_epad_audit(manual_epad_info)
    out_vlm_ocr_audit = carried_vlm_ocr_audit
    out_truth_sha256 = compute_truth_table_sha256(truth)
    out_design_guides_sha256 = compute_design_guides_sha256(carried_design_guides)
    out_rule_conflicts_sha256 = compute_rule_conflicts_sha256(remaining_rule_conflicts)
    out_ctx = ResolveContext(
        board_layers=effective_layers,
        channel_b_mode=channel_b_mode,
        channel_b_verified_pins=report.channel_b_verified_pins,
        channel_b_total_pins=report.channel_b_total_pins,
        channel_b_coverage=report.channel_b_coverage,
        channel_b_degraded=report.channel_b_degraded,
        truth_table_sha256=out_truth_sha256,
        sidecar_required=_should_write_sidecar(
            channel_b_mode=channel_b_mode,
            ingest_metrics=ingest_metrics,
            manual_epad_info=manual_epad_info,
            vlm_ocr_audit=out_vlm_ocr_audit,
            design_guides=carried_design_guides,
            rule_conflicts=remaining_rule_conflicts,
        ),
        ingest_metrics_sha256=compute_ingest_audit_sha256(out_ingest_audit),
        manual_epad_fill_sha256=compute_manual_epad_sha256(out_manual_audit),
        vlm_ocr_sha256=compute_vlm_ocr_audit_sha256(out_vlm_ocr_audit),
        design_guides_sha256=out_design_guides_sha256,
        rule_conflicts_sha256=out_rule_conflicts_sha256,
    )
    out_audit_anchor = AuditContextIR(
        board_layers=effective_layers,
        channel_b_mode=channel_b_mode,
        channel_b_verified_pins=report.channel_b_verified_pins,
        channel_b_total_pins=report.channel_b_total_pins,
        channel_b_coverage=report.channel_b_coverage,
        channel_b_degraded=report.channel_b_degraded,
        truth_table_sha256=out_truth_sha256,
        ingest_summary=out_ingest_audit,
        manual_epad_fill=out_manual_audit,
        vlm_ocr_audit=out_vlm_ocr_audit,
        design_guides=carried_design_guides,
        rule_conflicts=remaining_rule_conflicts,
    )

    # ★ L2 软熔断：Exit Code 3，导出带内嵌审计锚点的 chip_spec_ir.json、pending_review.json、旁车审计与黄牌报告
    if report.needs_review:
        # 四审 #6：L2 暂停同样清空输出目录中历史遗留的 EDA 工程文件（--resolve 放行后重写）
        _purge_stale_eda_files(out_dir)
        paused_chip = resolved_chip.model_copy(update={"audit_context": out_audit_anchor})
        ir_out = out_dir / "chip_spec_ir.json"
        ir_out.write_text(paused_chip.model_dump_json(indent=2), encoding="utf-8", newline="\n")
        resolved_ir_sha256 = compute_chip_ir_sha256(paused_chip)
        # 复测整改：源目录已验渲染 PNG 同步携带到 out_dir（多步 --resolve 换目录续跑不被证据复核误杀）
        _sync_vlm_evidence_to_out(ir_source_path, out_dir, out_vlm_ocr_audit)
        _write_ir_sidecar(
            ir_out,
            paused_chip,
            ctx=out_ctx,
            truth=truth,
            ingest_metrics=ingest_metrics,
            manual_epad_info=manual_epad_info,
            vlm_ocr_audit=out_vlm_ocr_audit,
            design_guides=carried_design_guides,
            rule_conflicts=remaining_rule_conflicts,
        )
        pending_path = _write_pending_review(
            out_dir / "pending_review.json",
            report,
            ir_sha256=resolved_ir_sha256,
            ctx=out_ctx,
            vlm_ocr_audit=out_vlm_ocr_audit,
        )
        audit_html = write_audit_report_html(
            out_dir / "audit_report.html",
            paused_chip,
            report,
            footprint=footprint,
            symbol=preview_symbol,
            truth=truth,
            channel_b_mode=channel_b_mode,
            board_layers=effective_layers,
            ingest_metrics=ingest_metrics,
            manual_epad_info=manual_epad_info,
            vlm_ocr_audit=out_vlm_ocr_audit,
            project_generated=False,
        )
        typer.echo(json.dumps({
            "status": "REVIEW_REQUIRED",
            "exit_code": 3,
            "summary": report.summary(),
            "ir_sha256": resolved_ir_sha256,
            "context_sha256": compute_context_sha256(resolved_ir_sha256, out_ctx),
            "channel_b_mode": channel_b_mode,
            "channel_b_coverage": report.channel_b_coverage,
            "channel_b_degraded": report.channel_b_degraded,
            "report_path": str(report_path).replace("\\", "/"),
            "ir_path": str(ir_out).replace("\\", "/"),
            "pending_review_path": str(pending_path).replace("\\", "/"),
            "audit_report": str(audit_html).replace("\\", "/"),
            "review_items": [
                i.model_dump() for i in report.issues if i.severity == "REVIEW_REQUIRED"
            ],
            **({"manual_epad_fill": manual_epad_info} if manual_epad_info else {}),
            **({"vlm_ocr_summary": {
                "triggered": out_vlm_ocr_audit.triggered,
                "reconcile_status": out_vlm_ocr_audit.reconcile_status,
                "source": out_vlm_ocr_audit.source,
                "vlm_model": out_vlm_ocr_audit.vlm_model,
                "ocr_engine": out_vlm_ocr_audit.ocr_engine,
                "auto_applied": out_vlm_ocr_audit.auto_applied,
                "image_sha256s": [img.sha256 for img in out_vlm_ocr_audit.rendered_images],
            }} if out_vlm_ocr_audit is not None else {}),
            **({"ingest": ingest_metrics} if ingest_metrics else {}),
        }, ensure_ascii=False, indent=2))
        raise typer.Exit(code=3)

    # 通过闸门：使用**白名单/边界校验放行**后的最终 IR（含引脚改名、人工补填 EPAD 尺寸与内嵌审计锚点）落盘快照与旁车审计
    final_chip = resolved_chip.model_copy(update={"audit_context": out_audit_anchor})
    ir_out = out_dir / "chip_spec_ir.json"
    ir_out.write_text(final_chip.model_dump_json(indent=2), encoding="utf-8", newline="\n")
    # 复测整改：通过闸门落盘同样同步携带已验渲染 PNG（证据链随 IR 完整迁移）
    _sync_vlm_evidence_to_out(ir_source_path, out_dir, out_vlm_ocr_audit)
    _write_ir_sidecar(
        ir_out,
        final_chip,
        ctx=out_ctx,
        truth=truth,
        ingest_metrics=ingest_metrics,
        manual_epad_info=manual_epad_info,
        vlm_ocr_audit=out_vlm_ocr_audit,
        design_guides=carried_design_guides,
        rule_conflicts=remaining_rule_conflicts,
    )
    symbol = build_symbol_layout(final_chip.pin_table, final_chip.part_number)

    if dry_run:
        audit_html = write_audit_report_html(
            out_dir / "audit_report.html",
            final_chip,
            report,
            footprint=footprint,
            symbol=symbol,
            truth=truth,
            channel_b_mode=channel_b_mode,
            board_layers=effective_layers,
            ingest_metrics=ingest_metrics,
            manual_epad_info=manual_epad_info,
            vlm_ocr_audit=out_vlm_ocr_audit,
            project_generated=False,
            dry_run=True,
        )
        typer.echo(json.dumps({
            "status": "DRY_RUN_PASSED",
            "exit_code": 0,
            "summary": report.summary(),
            "channel_b_mode": channel_b_mode,
            "channel_b_coverage": report.channel_b_coverage,
            "channel_b_degraded": report.channel_b_degraded,
            "report_path": str(report_path).replace("\\", "/"),
            "ir_path": str(ir_out).replace("\\", "/"),
            "audit_report": str(audit_html).replace("\\", "/"),
            **({"manual_epad_fill": manual_epad_info} if manual_epad_info else {}),
            **({"vlm_ocr_summary": {
                "triggered": out_vlm_ocr_audit.triggered,
                "reconcile_status": out_vlm_ocr_audit.reconcile_status,
                "source": out_vlm_ocr_audit.source,
                "vlm_model": out_vlm_ocr_audit.vlm_model,
                "ocr_engine": out_vlm_ocr_audit.ocr_engine,
                "auto_applied": out_vlm_ocr_audit.auto_applied,
                "image_sha256s": [img.sha256 for img in out_vlm_ocr_audit.rendered_images],
            }} if out_vlm_ocr_audit is not None else {}),
            **({"ingest": ingest_metrics} if ingest_metrics else {}),
        }, ensure_ascii=False, indent=2))
        return

    assert footprint is not None
    build_res = build_project(
        final_chip, footprint, symbol, out_dir, board_layers=effective_layers,
    )

    validate_summary: dict | None = None
    if validate:
        validate_summary = _run_format_validate_bundle(
            [build_res.paths.esch2, build_res.paths.ecfg, build_res.paths.epcb2],
        )

    validate_failed = validate_summary is not None and validate_summary.get("passed") is False
    validate_skipped = validate_summary is not None and bool(validate_summary.get("skipped"))

    audit_html = write_audit_report_html(
        out_dir / "audit_report.html",
        final_chip,
        report,
        footprint=footprint,
        symbol=symbol,
        truth=truth,
        manifest=build_res.manifest,
        format_validate_summary=validate_summary,
        channel_b_mode=channel_b_mode,
        board_layers=effective_layers,
        ingest_metrics=ingest_metrics,
        manual_epad_info=manual_epad_info,
        vlm_ocr_audit=out_vlm_ocr_audit,
        project_generated=not validate_failed,
    )

    if validate_failed:
        # 三审 H2b + 四审 #6：Exit-2 零脏文件契约——清除本次生成与历史遗留的全部
        # EDA 工程残件，仅保留 audit_report.html / verification_report.json 等报告类产物供排障。
        _purge_stale_eda_files(out_dir)
    payload: dict = {
        "status": (
            "FORMAT_VALIDATE_FAILED" if validate_failed
            else ("PASSED_NO_CLI_VALIDATION_SKIPPED" if validate_skipped else "PASSED")
        ),
        "exit_code": 2 if validate_failed else 0,
        "summary": report.summary(),
        "channel_b_mode": channel_b_mode,
        "channel_b_coverage": report.channel_b_coverage,
        "channel_b_degraded": report.channel_b_degraded,
        "report_path": str(report_path).replace("\\", "/"),
        "ir_path": str(ir_out).replace("\\", "/"),
        "audit_report": str(audit_html).replace("\\", "/"),
        # 校验失败时工程已被清理：置空 eprj3/manifest 指针，绝不指向已删除文件
        "eprj3": "" if validate_failed else str(build_res.paths.eprj3).replace("\\", "/"),
        "manifest": "" if validate_failed else str(build_res.paths.manifest).replace("\\", "/"),
    }
    if manual_epad_info:
        payload["manual_epad_fill"] = manual_epad_info
    if out_vlm_ocr_audit is not None:
        payload["vlm_ocr_summary"] = {
            "triggered": out_vlm_ocr_audit.triggered,
            "reconcile_status": out_vlm_ocr_audit.reconcile_status,
            "source": out_vlm_ocr_audit.source,
            "vlm_model": out_vlm_ocr_audit.vlm_model,
            "ocr_engine": out_vlm_ocr_audit.ocr_engine,
            "auto_applied": out_vlm_ocr_audit.auto_applied,
            "image_sha256s": [img.sha256 for img in out_vlm_ocr_audit.rendered_images],
        }
    if ingest_metrics:
        payload["ingest"] = ingest_metrics
    if validate_summary is not None:
        payload["format_validate"] = validate_summary
    typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
    if validate_failed:
        raise typer.Exit(code=2)


# ---------------------------------------------------------------- verify 审计引擎


def _parse_container_rows(path: Path) -> tuple[list[tuple[dict, dict]], list[str]]:
    """解析容器行流并检查纯 LF 与末行无 `|` 红线。"""
    problems: list[str] = []
    raw = path.read_bytes()
    if b"\r" in raw:
        problems.append(f"{path.name} 包含 CRLF（容器红线要求纯 LF）")
    text = raw.decode("utf-8")
    if text.endswith("|"):
        problems.append(f"{path.name} 末行多出尾部 '|'（会触发 DATA_NOT_JSON）")
    rows: list[tuple[dict, dict]] = []
    for line_no, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        head_s, sep, body_s = line.partition("||")
        if not sep:
            problems.append(f"{path.name}:{line_no} 缺少 '||' 分隔符")
            continue
        rows.append((json.loads(head_s), json.loads(body_s.rstrip("|"))))
    return rows, problems


def _extract_device_meta_attrs(rows: list[tuple[dict, dict]]) -> dict[str, str]:
    in_device = False
    for h, b in rows:
        if h.get("type") == "DOCHEAD":
            in_device = b.get("docType") == "DEVICE"
        elif in_device and h.get("type") == "META":
            attrs = b.get("attributes")
            return dict(attrs) if isinstance(attrs, dict) else {}
    return {}


def _run_format_validate_bundle(files: list[Path]) -> dict:
    try:
        exe = detect_lceda_executable()
    except FileNotFoundError as exc:
        # 诚实语义（三审 H2c）：缺客户端绝不写 passed=True 混淆视听，
        # 显式标注 SKIPPED_NO_CLI 由调用方决定状态字段。
        return {
            "cli_available": False,
            "skipped": True,
            "status": "SKIPPED_NO_CLI",
            "warning": redact_text(str(exc)),
            "files": [],
        }

    results: list[dict] = []
    all_passed = True
    for p in files:
        res = format_validate(p, exe=exe)
        all_passed = all_passed and res.passed
        entry: dict = {
            "file": str(p).replace("\\", "/"),
            "passed": res.passed,
            "ok_top": res.ok_top,
            "ok_value": res.ok_value,
            "summary": res.summary,
            "problems": res.problems,
        }
        if res.stderr:
            entry["stderr"] = res.stderr
        if isinstance(res.raw, dict) and res.raw.get("error"):
            entry["error"] = res.raw.get("error")
        results.append(entry)
    return {"cli_available": True, "passed": all_passed, "files": results}


def _transform_pad_mil(
    hx: float,
    hy: float,
    px: float,
    py: float,
    *,
    angle_deg: float = 0.0,
    layer_id: int = 1,
) -> tuple[float, float]:
    """将封装局部焊盘坐标 (px, py) 经底层镜像与二维旋转 (Y-up CCW) 变换至 PCB 绝对坐标（mil）。"""
    lx = -px if layer_id == 2 else px
    ly = py
    rad = math.radians(angle_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    rx = lx * cos_a - ly * sin_a
    ry = lx * sin_a + ly * cos_a
    return (hx + rx, hy + ry)


def _merge_device_tier3_rules(
    key: str,
    pcb_dev_attrs: dict[str, str],
    sch_dev_attrs: dict[str, str],
) -> list[dict]:
    """无 manifest 回落时合并双端 DEVICE 扩展属性，防止单端篡改/缺失导致漏检。"""
    for src in (pcb_dev_attrs, sch_dev_attrs):
        raw = src.get(key)
        if raw:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return parsed
    return []


def _audit_tier3_project(
    esch2_rows: list[tuple[dict, dict]],
    epcb2_rows: list[tuple[dict, dict]],
    manifest: dict | None,
) -> dict:
    """解析 .esch2 / .epcb2 坐标与元属性，执行 Tier 3 去耦距离与 Strapping 补充审计。"""
    sch_dev_attrs = _extract_device_meta_attrs(esch2_rows)
    pcb_dev_attrs = _extract_device_meta_attrs(epcb2_rows)

    # 汇总 Tier 3 规则（优先读 manifest，回落合并双端 DEVICE 扩展属性防单端缺失漏检）
    decoupling_rules: list[dict] = []
    strapping_rules: list[dict] = []
    if manifest and isinstance(manifest.get("tier3_metadata_audit"), list):
        for item in manifest["tier3_metadata_audit"]:
            if item.get("kind") == "DECOUPLING":
                decoupling_rules.append(item)
            elif item.get("kind") == "STRAPPING":
                strapping_rules.append(item)
    else:
        decoupling_rules = _merge_device_tier3_rules(TIER3_DECOUPLING_KEY, pcb_dev_attrs, sch_dev_attrs)
        strapping_rules = _merge_device_tier3_rules(TIER3_STRAPPING_KEY, pcb_dev_attrs, sch_dev_attrs)

    # 1. 元属性落地核对（双端 DEVICE + SCH_PAGE PinSeal.Tier3.Note）
    sch_notes = [
        b.get("value", "")
        for h, b in esch2_rows
        if h.get("type") == "ATTR" and b.get("key") == TIER3_NOTE_KEY
    ]
    metadata_checks = {
        "esch2_device_has_decoupling": (not decoupling_rules) or (TIER3_DECOUPLING_KEY in sch_dev_attrs),
        "epcb2_device_has_decoupling": (not decoupling_rules) or (TIER3_DECOUPLING_KEY in pcb_dev_attrs),
        "esch2_device_has_strapping": (not strapping_rules) or (TIER3_STRAPPING_KEY in sch_dev_attrs),
        "epcb2_device_has_strapping": (not strapping_rules) or (TIER3_STRAPPING_KEY in pcb_dev_attrs),
        "sch_page_has_tier3_note": (not (decoupling_rules or strapping_rules)) or bool(sch_notes),
    }

    # 2. 解析 PCB 封装焊盘局部坐标与全部 COMPONENT（支持旋转 angle 与底层 layerId==2 镜像）
    fp_pads_mil: dict[str, tuple[float, float]] = {}
    in_fp = False
    in_pcb = False
    pcb_components: dict[str, dict] = {}
    pcb_designators: dict[str, str] = {}
    for h, b in epcb2_rows:
        rtype = h.get("type")
        if rtype == "DOCHEAD":
            in_fp = b.get("docType") == "FOOTPRINT"
            in_pcb = b.get("docType") == "PCB"
        elif in_fp and rtype == "PAD":
            fp_pads_mil[str(b.get("num", ""))] = (float(b.get("centerX", 0.0)),
                                                  float(b.get("centerY", 0.0)))
        elif in_pcb and rtype == "COMPONENT":
            pcb_components[str(h.get("id", ""))] = b
        elif in_pcb and rtype == "ATTR" and b.get("key") == "Designator":
            pcb_designators[str(b.get("parentId", ""))] = str(b.get("value", ""))

    host_comp = next(
        (b for cid, b in pcb_components.items() if pcb_designators.get(cid, "").upper().startswith("U")),
        next(iter(pcb_components.values()), None),
    )
    cap_comps = [
        (pcb_designators.get(cid, cid), float(b.get("x", 0.0)), float(b.get("y", 0.0)))
        for cid, b in pcb_components.items()
        if pcb_designators.get(cid, "").upper().startswith("C")
    ]

    decoupling_findings: list[dict] = []
    tier3_failures: list[str] = []
    for rule in decoupling_rules:
        target_pins = [str(p) for p in rule.get("target_pins", [])]
        max_dist = float(rule.get("max_distance_mm", 0.0))
        if not cap_comps or host_comp is None:
            decoupling_findings.append({
                "target_pins": target_pins,
                "cap_value": rule.get("cap_value", ""),
                "max_distance_mm": max_dist,
                "status": "UNPLACED_TARGET",
                "note": "当前为单芯片建库验证工程，尚未放置外部去耦电容 C*；放板后 verify 将自动核算欧氏距离",
            })
            continue

        hx = float(host_comp.get("x", 0.0))
        hy = float(host_comp.get("y", 0.0))
        angle_deg = float(host_comp.get("angle", 0.0))
        layer_id = int(host_comp.get("layerId", 1))

        # 逐目标引脚分别核算最近电容（杜绝多边电源脚被单颗电容“一容顶全片”误判 PASS）
        per_pin: list[dict] = []
        for pin in (target_pins or [""]):
            if pin in fp_pads_mil:
                px, py = fp_pads_mil[pin]
                ax, ay = _transform_pad_mil(hx, hy, px, py, angle_deg=angle_deg, layer_id=layer_id)
            else:
                ax, ay = hx, hy

            best_dist_mm = float("inf")
            best_cap = ""
            for cap_desig, cx, cy in cap_comps:
                d_mm = mil_to_mm(math.hypot(cx - ax, cy - ay))
                if d_mm < best_dist_mm:
                    best_dist_mm = d_mm
                    best_cap = cap_desig

            pin_ok = best_dist_mm <= max_dist
            per_pin.append({
                "pin": pin,
                "nearest_cap": best_cap,
                "measured_distance_mm": round(best_dist_mm, 3),
                "passed": pin_ok,
            })
            if not pin_ok:
                tier3_failures.append(
                    f"TIER3_DECOUPLING_DISTANCE_EXCEEDED: pin={pin} 最近电容 {best_cap} "
                    f"距离 {best_dist_mm:.2f}mm > 上限 {max_dist:.2f}mm"
                )

        worst = max(per_pin, key=lambda item: item["measured_distance_mm"])
        rule_ok = all(item["passed"] for item in per_pin)
        decoupling_findings.append({
            "target_pins": target_pins,
            "cap_value": rule.get("cap_value", ""),
            "max_distance_mm": max_dist,
            "nearest_cap": worst["nearest_cap"],
            "measured_distance_mm": worst["measured_distance_mm"],
            "per_pin": per_pin,
            "status": "PASS" if rule_ok else "FAIL",
        })

    # 3. Strapping 原理图审计（核对 DEVICE/注释落盘及是否放置外部上下拉电阻 R*）
    sch_designators = [
        str(b.get("value", ""))
        for h, b in esch2_rows
        if h.get("type") == "ATTR" and b.get("key") == "Designator"
    ]
    pull_resistors = [d for d in sch_designators if d.upper().startswith("R")]
    strapping_findings: list[dict] = []
    for rule in strapping_rules:
        pin_name = str(rule.get("pin_name", ""))
        pin_num = str(rule.get("pin_number", ""))
        in_note = any(
            pin_name in n or re.search(rf"#{re.escape(str(pin_num))}(?!\d)", n)
            for n in sch_notes
        )
        if not (metadata_checks["esch2_device_has_strapping"] and in_note):
            status = "MISSING_ANNOTATION"
            tier3_failures.append(f"TIER3_STRAPPING_UNANNOTATED: {pin_name}#{pin_num}")
        elif pull_resistors:
            status = "VERIFIED"
        else:
            status = "ANNOTATED_PENDING_BOARD_SCH"
        strapping_findings.append({
            "pin_number": pin_num,
            "pin_name": pin_name,
            "default_state": rule.get("default_state", ""),
            "pull_resistor_ohm": rule.get("pull_resistor_ohm"),
            "status": status,
        })

    if not all(metadata_checks.values()):
        missing_keys = [k for k, ok in metadata_checks.items() if not ok]
        tier3_failures.append(f"TIER3_METADATA_MISSING: {missing_keys}")

    return {
        "passed": len(tier3_failures) == 0,
        "metadata_checks": metadata_checks,
        "decoupling": decoupling_findings,
        "strapping": strapping_findings,
        "failures": tier3_failures,
    }


def _resolve_project_paths(eprj3_or_dir: Path) -> tuple[Path, Path, Path, Path, Path]:
    target = Path(eprj3_or_dir)
    if target.is_file():
        project_dir = target.parent
        eprj3_file = target
    elif target.is_dir():
        project_dir = target
        eprj3_candidates = sorted(project_dir.glob("*.eprj3"))
        if not eprj3_candidates:
            raise FileNotFoundError(f"目录下未找到 .eprj3 工程描述符: {project_dir}")
        eprj3_file = eprj3_candidates[0]
    else:
        raise FileNotFoundError(f"工程路径不存在: {target}")

    esch2 = project_dir / "sch" / "Schematic1" / "P1.esch2"
    ecfg = project_dir / "sch" / "Schematic1" / "Schematic1.ecfg"
    epcb2 = project_dir / "pcb" / "PCB1.epcb2"
    for p in (esch2, ecfg, epcb2):
        if not p.is_file():
            raise FileNotFoundError(f"缺少必需的工程容器文件: {p}")
    return project_dir, eprj3_file, esch2, ecfg, epcb2


def _resolve_vlm_config() -> LLMConfig:
    """显式传 --use-vlm 时的配置解析（P2 零回退）。

    必须完整配置 ``PINSEAL_VLM_API_KEY`` 与 ``PINSEAL_VLM_MODEL``，缺任一即抛
    ``MissingApiKeyError``；严禁回退复用文本通道凭据（``PINSEAL_API_KEY`` /
    ``PINSEAL_BASE_URL``），仅配模型名不再复用主 Key。
    """
    vlm_key = os.environ.get("PINSEAL_VLM_API_KEY", "").strip()
    vlm_model = os.environ.get("PINSEAL_VLM_MODEL", "").strip()
    vlm_base = os.environ.get("PINSEAL_VLM_BASE_URL", "").strip() or None
    if not vlm_key or not vlm_model:
        raise MissingApiKeyError(
            "已指定 --use-vlm，但 PINSEAL_VLM_API_KEY 与 PINSEAL_VLM_MODEL 未完整配置"
            "（零回退：绝不复用 PINSEAL_* 文本通道凭据，仅配 PINSEAL_VLM_MODEL 也不得复用主 Key）；"
            "请补齐 VLM 独立凭据后重试"
        )
    return LLMConfig(api_key=vlm_key, model=vlm_model, base_url=vlm_base)


# ---------------------------------------------------------------- CLI 子命令


@app.command()
def doctor() -> None:
    """输出环境自检 JSON（Python 版本、lceda-pro 探测结果、关键依赖版本）。"""
    report: dict = {
        "python": sys.version.split()[0],
        "python_executable": sys.executable,
        "pinseal_version": metadata.version("pinseal"),
        "lceda": {},
        "dependencies": {},
    }
    try:
        exe = detect_lceda_executable()
        report["lceda"] = {"executable": str(exe).replace("\\", "/"), **get_version_info(exe)}
    except FileNotFoundError as exc:
        report["lceda"] = {"executable": None, "error": str(exc)}

    for pkg in KEY_DEPENDENCIES:
        try:
            report["dependencies"][pkg] = metadata.version(pkg)
        except metadata.PackageNotFoundError:
            report["dependencies"][pkg] = None

    typer.echo(json.dumps(report, ensure_ascii=False, indent=2))


@app.command("build-from-ir")
def build_from_ir(
    ir: Annotated[Path, typer.Option("--ir", help="ChipSpecIR JSON 文件路径")],
    out: Annotated[Path, typer.Option("--out", help="输出工程目录")],
    truth: Annotated[Path | None, typer.Option("--truth", help="可选原厂真值 JSON / CubeMX XML")] = None,
    resolve: Annotated[Path | None, typer.Option("--resolve", help="L2 人工签字裁决文件 adjudications.json")] = None,
    layers: Annotated[
        int | None,
        typer.Option("--layers", help="目标板层数（2 / 4 / 6；缺省沿用 IR 自身 board_layers，无热过孔配置时默认 4）"),
    ] = None,
    density: Annotated[str | None, typer.Option("--density", help="覆盖 IPC-7351B 密度等级（A / B / C）")] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="仅校验与求解，不生成 .eprj3 文件")] = False,
    validate: Annotated[bool, typer.Option("--validate", help="生成后自动调用 lceda-pro format validate")] = False,
) -> None:
    """离线零费用复现模式：从 ChipSpecIR JSON 直接求解、熔断并生成 .eprj3 工程。"""
    layers_override = _parse_layers(layers) if layers is not None else None
    density_level = _parse_density(density) if density is not None else None
    try:
        chip = ChipSpecIR.model_validate_json(Path(ir).read_text(encoding="utf-8"))
        truth_table = load_ground_truth(truth) if truth is not None else None
        adjudication_bundle = _load_adjudications(resolve)
    except (ValidationError, ValueError, TypeError, json.JSONDecodeError) as exc:
        _emit_validation_halt(out, f"输入 IR 或裁决文件校验失败：{_format_validation_error(exc)}")
        return
    _run_verified_build(
        chip,
        out,
        layers_override=layers_override,
        density_level=density_level,
        truth=truth_table,
        adjudication_bundle=adjudication_bundle,
        dry_run=dry_run,
        validate=validate,
        # 四审 #7（用户拍板）：离线 build-from-ir 一律豁免通道 B 覆盖率门禁，
        # 并以 CHANNEL_B_OFFLINE INFO 标注"离线/未经提取验证"；若旁车元数据与上下文
        # 绑定了在线上下文，则经双向完整性校验后无损恢复（复审 P1）。
        channel_b_mode="offline_ir",
        ir_source_path=Path(ir),
        from_live_ingest=False,
    )


@app.command()
def build(
    pdf: Annotated[Path, typer.Option("--pdf", help="原厂芯片 Datasheet PDF 路径")],
    chip: Annotated[str, typer.Option("--chip", help="目标芯片型号，如 STM32G431CBT6")],
    package: Annotated[str, typer.Option("--package", help="封装代号提示，如 LQFP-48 / QFN-56")],
    out: Annotated[Path, typer.Option("--out", help="输出工程目录")],
    design_guide: Annotated[
        list[Path] | None,
        typer.Option("--design-guide", help="可选配套设计指南 PDF（可多次传入，如布局/硬件设计指南/应用笔记）"),
    ] = None,
    truth: Annotated[Path | None, typer.Option("--truth", help="可选原厂真值 JSON / CubeMX XML")] = None,
    resolve: Annotated[Path | None, typer.Option("--resolve", help="L2 人工签字裁决文件 adjudications.json")] = None,
    layers: Annotated[int, typer.Option("--layers", help="目标板层数（2 / 4 / 6）")] = 4,
    density: Annotated[str, typer.Option("--density", help="IPC-7351B 密度等级（A / B / C）")] = "B",
    dry_run: Annotated[bool, typer.Option("--dry-run", help="仅定位/提取/校验，不生成 .eprj3")] = False,
    use_vlm: Annotated[bool, typer.Option("--use-vlm", help="启用 VLM 粗粒度通道 B（需配置 PINSEAL_VLM_*）")] = False,
    validate: Annotated[bool, typer.Option("--validate", help="生成后自动调用 lceda-pro format validate")] = False,
) -> None:
    """端到端建库：Datasheet PDF → 定向定位 → 异构双通道提取 → 三级熔断 → .eprj3 工程。"""
    board_layers = _parse_layers(layers)
    density_level = _parse_density(density)

    try:
        adjudication_bundle = _load_adjudications(resolve)
    except (ValidationError, ValueError, TypeError, json.JSONDecodeError) as exc:
        _emit_validation_halt(out, f"裁决文件解析失败：{_format_validation_error(exc)}")
        return

    try:
        cfg_a = LLMConfig.from_env(prefix="PINSEAL_", required=True)
        assert cfg_a is not None
        cfg_vlm = _resolve_vlm_config() if use_vlm else None
    except MissingApiKeyError as exc:
        typer.echo(json.dumps({"status": "CONFIG_ERROR", "error": redact_text(str(exc))},
                              ensure_ascii=False, indent=2), err=True)
        raise typer.Exit(code=1) from exc

    client_a = OpenAICompatibleClient(cfg_a)
    cfg_b = LLMConfig.from_env(prefix="PINSEAL_CHANNEL_B_", required=False)
    client_b = OpenAICompatibleClient(cfg_b) if cfg_b is not None else None
    client_vlm = OpenAICompatibleClient(cfg_vlm) if cfg_vlm is not None else None
    # 矢量机械页 VLM 提取路：严格仅从 PINSEAL_VLM_* 读取独立凭据（零回退至 PINSEAL_* 文本凭据）
    cfg_vec_vlm = load_vlm_only_config()
    client_vec_vlm = OpenAICompatibleClient(cfg_vec_vlm) if cfg_vec_vlm is not None else None
    vlm_evidence_dir = Path(out) / "vlm_evidence"

    try:
        if use_vlm:
            # 临时目录渲染 VLM 图片，退出自动清理，绝不污染 --out
            with tempfile.TemporaryDirectory(prefix="pinseal_vlm_") as tmp_img_dir:
                ingest_res = extract_chip_spec_from_pdf(
                    pdf,
                    client_a,
                    chip_name=chip,
                    package_name=package,
                    density_level=density_level,
                    truth_path=truth,
                    channel_b_client=client_b,
                    vlm_client=client_vlm,
                    vector_vlm_client=client_vec_vlm,
                    image_dir=Path(tmp_img_dir),
                    vlm_evidence_dir=vlm_evidence_dir,
                    design_guide_paths=design_guide,
                    force_vlm_vector_check=True,
                )
        else:
            ingest_res = extract_chip_spec_from_pdf(
                pdf,
                client_a,
                chip_name=chip,
                package_name=package,
                density_level=density_level,
                truth_path=truth,
                channel_b_client=client_b,
                vlm_client=None,
                vector_vlm_client=client_vec_vlm,
                image_dir=None,
                vlm_evidence_dir=vlm_evidence_dir,
                design_guide_paths=design_guide,
            )
    except (ValidationError, ValueError, RuntimeError) as exc:
        _emit_validation_halt(
            out,
            f"PDF 提取或 Schema 校验失败：{_format_validation_error(exc)}",
            code="INGEST_EXTRACTION_ERROR",
        )
        return

    _run_verified_build(
        ingest_res.chip,
        out,
        layers_override=board_layers,
        density_level=density_level,
        truth=ingest_res.truth_table,
        adjudication_bundle=adjudication_bundle,
        dry_run=dry_run,
        validate=validate,
        channel_b_mode=ingest_res.channel_b_mode,
        ingest_metrics=ingest_res.metrics_summary(),
        vlm_coarse=ingest_res.vlm_coarse,
        vlm_ocr_audit=ingest_res.vlm_ocr_audit,
        design_guides=ingest_res.design_guides,
        rule_conflicts=ingest_res.rule_conflicts,
        from_live_ingest=True,
    )


@app.command()
def verify(
    eprj3: Annotated[Path, typer.Option("--eprj3", help=".eprj3 工程目录或 .eprj3 文件路径")],
    rules: Annotated[Path | None, typer.Option("--rules", help="rules_manifest.json 路径（缺省自动探测）")] = None,
    skip_cli: Annotated[bool, typer.Option("--skip-cli", help="跳过 lceda-pro format validate（纯离线 Tier 3 审计）")] = False,
    drc: Annotated[bool, typer.Option("--drc", help="额外运行 lceda-pro headless DRC 复核")] = False,
) -> None:
    """校验生成的 .eprj3 工程：容器卫生 + lceda-pro format validate + Tier 3 补充审计。"""
    try:
        project_dir, eprj3_file, esch2, ecfg, epcb2 = _resolve_project_paths(eprj3)
        manifest_path = rules if rules is not None else (project_dir / "rules_manifest.json")
        manifest = (
            json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest_path.is_file()
            else None
        )
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        typer.echo(json.dumps({
            "status": "FAILED",
            "exit_code": 2,
            "error": redact_text(str(exc)),
        }, ensure_ascii=False, indent=2))
        raise typer.Exit(code=2) from exc

    esch2_rows, sch_hygiene = _parse_container_rows(esch2)
    _, ecfg_hygiene = _parse_container_rows(ecfg)
    epcb2_rows, pcb_hygiene = _parse_container_rows(epcb2)
    hygiene_problems = [*sch_hygiene, *ecfg_hygiene, *pcb_hygiene]

    cli_report = (
        {
            "cli_available": False,
            "skipped": True,
            "status": "SKIPPED_NO_CLI",
            "warning": "显式 --skip-cli：跳过 lceda-pro format validate（纯离线 Tier 3 审计）",
            "files": [],
        }
        if skip_cli
        else _run_format_validate_bundle([esch2, ecfg, epcb2])
    )
    tier3_report = _audit_tier3_project(esch2_rows, epcb2_rows, manifest)

    drc_report: dict | None = None
    if drc and not skip_cli:
        desc = json.loads(eprj3_file.read_text(encoding="utf-8"))
        pcbs = desc.get("profile", {}).get("pcbs", {})
        pcb_uuid = next(iter(pcbs.keys()), "")
        if pcb_uuid:
            drc_res = run_headless_drc(eprj3_file, pcb_uuid=pcb_uuid)
            drc_report = {
                "closed": drc_res.closed,
                "rules_name": drc_res.rules_name,
                "diff_pairs": drc_res.diff_pairs,
                "drc_items": len(drc_res.drc) if isinstance(drc_res.drc, list) else drc_res.drc,
                "readback_problems": drc_res.readback_problems,
            }

    cli_skipped = bool(cli_report.get("skipped")) and cli_report.get("passed") is None
    overall_failed = (
        bool(hygiene_problems)
        or (cli_report.get("passed") is False)
        or (not tier3_report.get("passed"))
        or (drc_report is not None and bool(drc_report.get("readback_problems")))
    )
    output: dict = {
        # 三审 H2c：缺客户端且未显式 --skip-cli 时，诚实输出 SKIPPED_NO_CLI（exit 0
        # 不阻断离线流程），绝不写 passed=True 混淆「已通过真机校验」的事实；
        # 真实失败（hygiene/tier3/CLI/DRC）始终 FAILED 优先。
        "status": (
            "FAILED" if overall_failed
            else ("SKIPPED_NO_CLI" if cli_skipped else "PASSED")
        ),
        "exit_code": 2 if overall_failed else 0,
        "eprj3": str(eprj3_file).replace("\\", "/"),
        "container_hygiene": {"passed": not hygiene_problems, "problems": hygiene_problems},
        "format_validate": cli_report,
        "tier3_audit": tier3_report,
    }
    if drc_report is not None:
        output["headless_drc"] = drc_report
    typer.echo(json.dumps(output, ensure_ascii=False, indent=2))
    if overall_failed:
        raise typer.Exit(code=2)


# 供外部脚本/测试直接复用（避免循环导入）
__all__ = ["app", "expected_from_inject"]


if __name__ == "__main__":  # pragma: no cover
    app()
