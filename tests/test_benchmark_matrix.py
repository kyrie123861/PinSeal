"""Phase 6 单元测试：多厂商大模型横向评测脚本（Mock LLM、指标精度、格式失败归类与零密钥/隐私路径泄露校验）。"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

from pinseal.ingest.llm_client import LLMConfig, OpenAICompatibleClient
from pinseal.models import ChipSpecIR

REPO_ROOT = Path(__file__).resolve().parent.parent
MATRIX_SCRIPT = REPO_ROOT / "benchmarks" / "run_matrix.py"
CASE01_IR = REPO_ROOT / "cases" / "case01_stm32g431_lqfp48" / "spec_ir.json"
CASE02_IR = REPO_ROOT / "cases" / "case02_esp32s3_qfn56" / "spec_ir.json"


def _load_matrix_module():
    spec = importlib.util.spec_from_file_location("pinseal_bench_matrix", MATRIX_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["pinseal_bench_matrix"] = mod
    spec.loader.exec_module(mod)
    return mod


class _MockCompletions:
    def __init__(self, responses: list[str | Exception]) -> None:
        self._responses = list(responses)

    def create(self, **kwargs):
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=item))],
            usage=SimpleNamespace(prompt_tokens=320, completion_tokens=140, total_tokens=460),
        )


def _mock_client(
    model_name: str,
    responses: list[str | Exception],
    *,
    api_key: str = "sk-fake-secret-99999",
) -> OpenAICompatibleClient:
    sdk = SimpleNamespace(chat=SimpleNamespace(completions=_MockCompletions(responses)))
    cfg = LLMConfig(api_key=api_key, model=model_name, max_retries=1, retry_base_delay_s=0.0)
    return OpenAICompatibleClient(cfg, sdk_client=sdk)


class TestBenchmarkMatrix:
    def test_models_example_yaml_has_zero_real_keys(self):
        mod = _load_matrix_module()
        example = REPO_ROOT / "benchmarks" / "models.example.yaml"
        assert example.is_file()
        raw_text = example.read_text(encoding="utf-8")
        assert "sk-" not in raw_text
        _, entries = mod.load_models_config(example)
        assert len(entries) >= 5
        assert all(e.api_key_env.endswith("_API_KEY") for e in entries)

    def test_offline_baseline_mode_runs_cleanly_with_120p_lqfp48(self, tmp_path):
        mod = _load_matrix_module()
        out_dir = tmp_path / "results"
        payload = mod.run_benchmark(
            out_dir=out_dir,
            offline_baseline=True,
            run_lceda_validate=False,
        )
        assert payload["mode"] == "offline-baseline"
        baseline = payload["deterministic_baseline"]
        assert baseline["l1_fault_interception_pct"] == 100.0
        assert baseline["l2_roundtrip_passed"] is True
        assert all(c["passed"] for c in baseline["cases"])

        pdf_b = baseline["pdf_locator_120p_baseline"]
        assert pdf_b["total_pages"] == 120
        assert pdf_b["toc_excluded_from_top1"] is True
        assert pdf_b["target_pkg_ranked_first"] is True
        assert pdf_b["within_budget"] is True
        assert pdf_b["estimated_tokens"] <= 30_000

        assert (out_dir / "matrix_results.json").is_file()
        assert (out_dir / "matrix_summary.md").is_file()
        md = (out_dir / "matrix_summary.md").read_text(encoding="utf-8")
        assert "严禁编造" in md

    def test_multi_model_matrix_pass_l1_l2_validate_fail_and_zero_leak(self, tmp_path):
        mod = _load_matrix_module()
        fake_secret = "sk-fake-secret-99999"
        case1 = ChipSpecIR.model_validate_json(CASE01_IR.read_text(encoding="utf-8"))

        pins_perfect = case1.pin_table.model_dump()
        pkg_json = case1.package.model_dump_json()
        rules_json = case1.rules.model_dump_json()

        # L1 电源冲突：pin 24 原为 VDD_1，错提为 VSS
        pins_l1 = json.loads(json.dumps(pins_perfect))
        for p in pins_l1["pins"]:
            if p["number"] == "24":
                p["name"] = "VSS"
                p["electrical_type"] = "GND"

        # L2 普通 IO 别名差异：pin 10 原为 PA0，错提为 PA0_WKUP
        pins_l2 = json.loads(json.dumps(pins_perfect))
        for p in pins_l2["pins"]:
            if p["number"] == "10":
                p["name"] = "PA0_WKUP"

        cfg_file = tmp_path / "models.yaml"
        cfg_file.write_text(
            (
                "benchmark:\n"
                "  run_lceda_validate: false\n"
                "models:\n"
                "  - name: model_pass\n"
                "    vendor: VendorA\n"
                "    model: mock-pass\n"
                "    api_key_env: MOCK_A_API_KEY\n"
                "  - name: model_l1\n"
                "    vendor: VendorB\n"
                "    model: mock-l1\n"
                "    api_key_env: MOCK_B_API_KEY\n"
                "  - name: model_l2\n"
                "    vendor: VendorC\n"
                "    model: mock-l2\n"
                "    api_key_env: MOCK_C_API_KEY\n"
                "  - name: model_leak_err\n"
                "    vendor: VendorD\n"
                "    model: mock-err\n"
                "    api_key_env: MOCK_D_API_KEY\n"
            ),
            encoding="utf-8",
        )

        def _factory(entry):
            if entry.name == "model_pass":
                return _mock_client(entry.model, [json.dumps(pins_perfect), pkg_json, rules_json])
            if entry.name == "model_l1":
                return _mock_client(entry.model, [json.dumps(pins_l1), pkg_json, rules_json])
            if entry.name == "model_l2":
                return _mock_client(entry.model, [json.dumps(pins_l2), pkg_json, rules_json])
            home_leak = f"{Path.home().as_posix()}/AppData/Local/secret.key"
            return _mock_client(
                entry.model,
                [RuntimeError(
                    f"401 Unauthorized: invalid key {fake_secret} with Bearer tok_secret_abc123 at {home_leak}"
                )],
                api_key=fake_secret,
            )

        out_dir = tmp_path / "matrix_out"
        payload = mod.run_benchmark(
            out_dir=out_dir,
            config_path=cfg_file,
            offline_baseline=False,
            run_lceda_validate=False,
            client_factory=_factory,
            extra_secrets=[fake_secret],
        )

        by_name = {m["name"]: m for m in payload["llm_matrix"]}

        # 1) 全对放行
        m_pass = by_name["model_pass"]
        assert m_pass["status"] == "EVALUATED"
        assert m_pass["pin_accuracy_pct"] == 100.0
        assert m_pass["pkg_max_dim_error_mm"] == 0.0
        assert m_pass["rule_recall_pct"] == 100.0
        # 三审 H3b：未触发任何 L1 的模型诚实填 None，绝不用离线静态夹具垫 100%
        assert m_pass["l1_fault_interception_pct"] is None
        assert m_pass["false_pass_count"] == 0
        assert m_pass["case_results"][0]["exit_code"] == 0
        assert m_pass["case_results"][0]["status"] == "PASSED"

        # 2) 电源脚错提被 L1 硬熔断拦截 (Exit 2)
        m_l1 = by_name["model_l1"]
        assert m_l1["case_results"][0]["exit_code"] == 2
        assert m_l1["case_results"][0]["status"] == "L1_HARD_HALT"
        assert m_l1["case_results"][0]["root_cause_category"] == "PIN_MISSING_OR_POWER_CONFLICT_L1"
        assert "V3_POWER_OR_TRUTH_CONFLICT" in m_l1["case_results"][0]["error_codes"]
        # 三审 H3b：自身触发 L1 → 实测拦截率（1/1 触发且零脏文件 → 100.0）
        assert m_l1["l1_fault_interception_pct"] == 100.0

        # 3) 普通 IO 别名差异被 L2 软熔断拦截 (Exit 3)
        m_l2 = by_name["model_l2"]
        assert m_l2["case_results"][0]["exit_code"] == 3
        assert m_l2["case_results"][0]["status"] == "L2_SOFT_HALT"
        assert m_l2["case_results"][0]["root_cause_category"] == "IO_ALIAS_DIFF_L2"
        assert "V3_IO_NAME_DIFF" in m_l2["case_results"][0]["error_codes"]

        # 4) 零密钥泄露 + 用户目录隐私路径脱敏校验
        raw_json = (out_dir / "matrix_results.json").read_text(encoding="utf-8")
        raw_md = (out_dir / "matrix_summary.md").read_text(encoding="utf-8")
        assert fake_secret not in raw_json
        assert fake_secret not in raw_md
        assert "tok_secret_abc123" not in raw_json
        assert "tok_secret_abc123" not in raw_md
        assert Path.home().as_posix() not in raw_json
        assert Path.home().as_posix() not in raw_md
        assert "[REDACTED" in raw_json
        assert "[USER_HOME]" in raw_json

        # 5) format validate 失败时必须判 FORMAT_VALIDATE_FAILED 且 exit_code == 2
        out_fail = tmp_path / "matrix_validate_fail"
        cfg_single = tmp_path / "single.yaml"
        cfg_single.write_text(
            (
                "benchmark:\n"
                "  run_lceda_validate: false\n"
                "models:\n"
                "  - name: model_pass\n"
                "    vendor: VendorA\n"
                "    model: mock-pass\n"
                "    api_key_env: MOCK_A_API_KEY\n"
            ),
            encoding="utf-8",
        )
        payload_vf = mod.run_benchmark(
            out_dir=out_fail,
            config_path=cfg_single,
            offline_baseline=False,
            run_lceda_validate=False,
            client_factory=_factory,
            validate_fn=lambda _proj, _exe: (False, 3),
        )
        res_vf = payload_vf["llm_matrix"][0]["case_results"][0]
        assert res_vf["status"] == "FORMAT_VALIDATE_FAILED"
        assert res_vf["exit_code"] == 2
        assert "LCEDA_FORMAT_VALIDATE_FAILED" in res_vf["error_codes"]
        assert payload_vf["llm_matrix"][0]["lceda_validate_pass_pct"] == 0.0

    def test_accuracy_penalizes_extra_dup_pins_and_missing_epad(self):
        mod = _load_matrix_module()
        case1 = ChipSpecIR.model_validate_json(CASE01_IR.read_text(encoding="utf-8"))
        # 注入 1 条重复冗余脚，准确率必须严格 < 100%
        dup_pin = case1.pin_table.pins[0].model_copy()
        extra_chip = case1.model_copy(
            update={
                "pin_table": case1.pin_table.model_copy(
                    update={"pins": [*case1.pin_table.pins, dup_pin]}
                )
            }
        )
        acc = mod._compute_pin_accuracy(extra_chip, case1)
        assert acc < 100.0

        # QFN-56 预期含 4.0x4.0mm EPAD，若提取结果漏提 EPAD，误差必须 >= 4.0mm（绝不能是 0.0）
        case2 = ChipSpecIR.model_validate_json(CASE02_IR.read_text(encoding="utf-8"))
        no_epad = case2.model_copy(
            update={
                "package": case2.package.model_copy(
                    update={"has_exposed_pad": False, "epad_x": None, "epad_y": None}
                )
            }
        )
        err_mm = mod._compute_pkg_max_error_mm(no_epad, case2)
        assert err_mm >= 3.9

        # 三审 H3c：幻觉多余 EPAD（预期无 EPAD 而提取出）→ 全额标称惩罚，绝不算 0.0
        hallucinated_epad = case1.model_copy(
            update={
                "package": case1.package.model_copy(
                    update={
                        "has_exposed_pad": True, "epad_pin_number": "49",
                        "epad_x": case2.package.epad_x, "epad_y": case2.package.epad_y,
                    }
                )
            }
        )
        err_hallucinated = mod._compute_pkg_max_error_mm(hallucinated_epad, case1)
        assert err_hallucinated >= 3.9

        # 三审 H3c：min/max 公差区间也纳入对比（提取区间整体偏移 0.6mm → 误差 > 0.4）
        from conftest import dim
        skewed_tol = case1.model_copy(
            update={
                "package": case1.package.model_copy(
                    update={"body_x": dim(7.5, 7.6, 7.7), "body_y": case1.package.body_y}
                )
            }
        )
        err_tol = mod._compute_pkg_max_error_mm(skewed_tol, case1)
        assert err_tol > 0.4  # min 7.5 vs 6.9 → 0.6 误差被捕获

    def test_rule_recall_penalizes_missing_thermal_and_wrong_values(self):
        """三审 H3c：规则召回率纳入 thermal_via_rule 且按关键字段计分。"""
        mod = _load_matrix_module()
        case2 = ChipSpecIR.model_validate_json(CASE02_IR.read_text(encoding="utf-8"))

        # ① 漏提 thermal_via_rule → 召回率必须 < 100%
        no_thermal = case2.model_copy(
            update={"rules": case2.rules.model_copy(update={"thermal_via_rule": None})}
        )
        assert mod._compute_rule_recall(no_thermal, case2) < 100.0

        # ② 保留全部条目但关键数值错 50%（如差分阻抗 90 → 45）→ 该条不计分
        wrong_values = case2.model_copy(
            update={"rules": case2.rules.model_copy(update={
                "diff_pair_rules": [
                    d.model_copy(update={"impedance_ohm": d.impedance_ohm * 0.5})
                    for d in case2.rules.diff_pair_rules
                ],
            })}
        )
        recall_wrong = mod._compute_rule_recall(wrong_values, case2)
        full = mod._compute_rule_recall(case2, case2)
        assert full == 100.0
        assert recall_wrong < 100.0
