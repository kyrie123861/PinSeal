"""lceda-pro.exe 只读探测（Phase 0 最小实现）。

本模块只做可执行文件探测与版本解析，不写任何工程文件。
调用约定遵守方案 2.2 第 8 条红线：
- 必须用 ``subprocess.run([...], capture_output=True, text=True, encoding="utf-8")``，
  严禁 PowerShell 管道拼接抓 stdout；
- 传给 lceda-pro 的路径统一使用正斜杠 ``/``。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

# Windows 常见安装路径（按优先级排列；末位为本机实测路径）
_COMMON_INSTALL_PATHS: tuple[Path, ...] = (
    Path("C:/Program Files/LCEDA/lceda-pro/lceda-pro.exe"),
    Path("C:/Program Files (x86)/LCEDA/lceda-pro/lceda-pro.exe"),
    Path.home() / "AppData/Local/Programs/lceda-pro/lceda-pro.exe",
    Path("D:/Develop/Lceda-pro/lceda-pro.exe"),  # 本机实测路径（嘉立创EDA专业版 4.1.140）
)

# 匹配 4.1.140 / 4.1.140.8cc86230 这类版本号
_VERSION_RE = re.compile(r"\d+\.\d+\.\d+(?:[.\-_][0-9A-Za-z]+)*")

_SUBPROCESS_TIMEOUT_SECONDS = 30


def detect_lceda_executable() -> Path:
    """按 LCEDA_PRO_EXE 环境变量 → PATH → 常见安装路径的顺序探测 lceda-pro.exe。"""
    env_exe = os.environ.get("LCEDA_PRO_EXE")
    if env_exe:
        candidate = Path(env_exe)
        if candidate.is_file():
            return candidate
        raise FileNotFoundError(f"LCEDA_PRO_EXE 指向的文件不存在: {candidate}")

    which_hit = shutil.which("lceda-pro")
    if which_hit:
        hit = Path(which_hit)
        # 三审 H4：Windows 下 shutil.which 可能命中 .cmd/.bat 垫片（真机 CLI 契约仅对 .exe 验证）
        if sys.platform == "win32" and hit.suffix.lower() != ".exe":
            raise FileNotFoundError(
                f"PATH 中的 lceda-pro 不是 .exe（{which_hit}），拒绝使用 .cmd/.bat 垫片")
        return hit

    for candidate in _COMMON_INSTALL_PATHS:
        if candidate.is_file():
            return candidate

    raise FileNotFoundError(
        "未找到 lceda-pro.exe：请设置环境变量 LCEDA_PRO_EXE 指向嘉立创EDA专业版可执行文件"
    )


def get_version_info(exe: Path | None = None) -> dict:
    """调用 ``lceda-pro --help`` 并解析版本号（捕获 stdout/stderr，不混用 shell）。"""
    if exe is None:
        exe = detect_lceda_executable()

    try:
        completed = subprocess.run(
            [str(exe).replace("\\", "/"), "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_SUBPROCESS_TIMEOUT_SECONDS,
            check=False,  # 非零退出码由调用方按 dict 结果处理，不抛 CalledProcessError
        )
    except subprocess.TimeoutExpired:
        return {"version": None, "returncode": None, "error": "调用超时（30s）"}

    stdout = completed.stdout or ""
    stderr = completed.stderr or ""
    # stdout 优先，stderr 兜底（避免帮助横幅之外的版本串误配）
    match = _VERSION_RE.search(stdout) or _VERSION_RE.search(stderr)
    info: dict = {
        "version": match.group(0) if match else None,
        "returncode": completed.returncode,
    }
    if completed.returncode != 0:
        info["stderr_excerpt"] = stderr.strip()[:500]
    if not match:
        info["hint"] = "未在 --help 输出中匹配到版本号，请人工核对"
    return info


# ================================================================ Phase 3 扩展
# format validate（离线强校验）+ headless 会话 DRC 复核。
# 全部遵守 Phase 0.5 实测契约（docs/lceda_4.1.140_spike_findings.md §八）：
# - 路径统一正斜杠；subprocess.run([...], capture_output=True, text=True, encoding="utf-8")；
# - format validate 必须同时检查顶层 ok 与嵌套 value.ok；
# - open --path 必须绝对路径（正斜杠）；invoke 用 --code 传 JS 源码；
# - 会话任何异常路径都必须 `session close --session <id> --destroy`。

_HEADLESS_OPEN_TIMEOUT = 300
_HEADLESS_INVOKE_TIMEOUT = 300
_CLOSE_TIMEOUT = 120


def run_cli(exe: Path | str, args: list[str], timeout: int = 120) -> dict:
    """调用 lceda-pro 子命令并解析 JSON stdout（返回 {rc, json, stderr}）。"""
    completed = subprocess.run(
        [str(exe).replace("\\", "/"), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, check=False,
    )
    out = (completed.stdout or "").strip()
    parsed: dict = {}
    if out:
        try:
            data = json.loads(out)
            # 三审 H4：非 dict 顶层 JSON（list/str/数字）安全包装，杜绝下游 KeyError/AttributeError
            parsed = data if isinstance(data, dict) else {"_raw": out[:2000]}
        except json.JSONDecodeError:
            parsed = {"_raw": out[:2000]}
    return {"rc": completed.returncode, "json": parsed,
            "stderr": (completed.stderr or "").strip()[:1500]}


@dataclass
class FormatValidateResult:
    """`format validate` 结构化结果（``passed`` = 顶层 ok 且 value.ok 双真）。"""

    file_path: str
    returncode: int
    ok_top: bool
    ok_value: bool
    problems: list
    raw: dict
    summary: dict = field(default_factory=dict)
    stderr: str = ""

    @property
    def passed(self) -> bool:
        return self.ok_top and self.ok_value


def format_validate(file_path: Path, *, exe: Path | str | None = None,
                    timeout: int = 180) -> FormatValidateResult:
    """离线语法/引用强校验：``lceda-pro format validate --file <posix abs path>``。"""
    if exe is None:
        exe = detect_lceda_executable()
    posix_path = str(file_path.resolve()).replace("\\", "/")
    result = run_cli(exe, ["format", "validate", "--file", posix_path], timeout=timeout)
    doc = result["json"]
    value = doc.get("value") if isinstance(doc.get("value"), dict) else {}
    problems = value.get("problems") or value.get("errors") or value.get("messages") or []
    summary = value.get("summary") if isinstance(value.get("summary"), dict) else {}
    return FormatValidateResult(
        file_path=posix_path, returncode=result["rc"],
        ok_top=bool(doc.get("ok")), ok_value=bool(value.get("ok")),
        problems=list(problems), raw=doc, summary=dict(summary), stderr=result["stderr"])


# 方案命名兼容别名
validate_format = format_validate


def open_session(eprj3_path: Path, *, exe: Path | str | None = None,
                 timeout: int = _HEADLESS_OPEN_TIMEOUT) -> str:
    """``lceda-pro open --path <绝对路径 .eprj3 文件>`` → sessionId。

    红线：相对路径能 open 成功但文档树永不就绪（静默失败），必须绝对路径。
    """
    if exe is None:
        exe = detect_lceda_executable()
    abs_path = str(Path(eprj3_path).resolve()).replace("\\", "/")
    # JLCEDA Pro 4.1.148+ 新增 --mode（默认跟随全局 ONLINE/HALF_OFFLINE/OFFLINE；
    # 若全局切到了 ONLINE，无 --mode 会打开在线导入页导致本地 .eprj3 文档树永不就绪）。
    # 显式指定 --mode offline；若旧版 CLI（如 4.1.140）不支持 --mode，自动回退无 --mode 调用。
    result = run_cli(exe, ["open", "--path", abs_path, "--mode", "offline"], timeout=timeout)
    value = result["json"].get("value")
    session_id = value.get("sessionId") if isinstance(value, dict) else None
    if not session_id:
        err_text = f"{result['json']} {result['stderr']}".lower()
        if "mode" in err_text or "unknown" in err_text or "invalid" in err_text:
            result = run_cli(exe, ["open", "--path", abs_path], timeout=timeout)
            value = result["json"].get("value")
            session_id = value.get("sessionId") if isinstance(value, dict) else None
    if not session_id:
        raise RuntimeError(
            f"lceda-pro open 未返回 sessionId: "
            f"{json.dumps(result['json'], ensure_ascii=False)[:800]} / {result['stderr']}")
    return str(session_id)


def invoke_js(session_id: str, code: str, *, name: str = "eda.pcb_Drc.check",
              exe: Path | str | None = None,
              timeout: int = _HEADLESS_INVOKE_TIMEOUT) -> dict:
    """``invoke --session <id> --extUuid eda --name <name> --code '<JS>'`` → JSON。"""
    if exe is None:
        exe = detect_lceda_executable()
    result = run_cli(exe, ["invoke", "--session", str(session_id), "--extUuid", "eda",
                           "--name", name, "--code", code], timeout=timeout)
    if not result["json"].get("ok"):
        raise RuntimeError(
            f"invoke 失败（{name}）: "
            f"{json.dumps(result['json'], ensure_ascii=False)[:1200]} / {result['stderr']}")
    return result["json"]


def close_session(session_id: str, *, exe: Path | str | None = None,
                  timeout: int = _CLOSE_TIMEOUT) -> dict:
    """``session close --session <id> --destroy``（绝不遗留无头进程）。"""
    if exe is None:
        exe = detect_lceda_executable()
    return run_cli(exe, ["session", "close", "--session", str(session_id), "--destroy"],
                   timeout=timeout)


# -- JS 代码模板（照抄探针真机验证过的两段式契约） ----------------------------

_OPEN_DOC_CODE_TEMPLATE = (
    "const pcb = {pcb_uuid}; "
    "let opened = null, ready = null, pcbs = null; "
    "for (let attempt = 0; attempt < 20; attempt++) { "
    "try { opened = await eda.dmt_EditorControl.openDocument(pcb); } catch(e) { opened = String(e); } "
    "try { ready = await eda.dmt_EditorControl.waitForDocumentReady(pcb); } catch(e) { ready = String(e); } "
    "if (ready === true) { "
    "try { pcbs = await eda.dmt_Pcb.getAllPcbsInfo(); } catch(e) { pcbs = String(e); } "
    "if (Array.isArray(pcbs) && pcbs.length > 0) break; "
    "} "
    "await new Promise(r => setTimeout(r, 1500)); "
    "} "
    "return {opened, ready, pcbs};"
)

_DRC_PROBE_CODE = (
    'let drc = null; try { drc = await eda.pcb_Drc.check(true, false, true); } catch(e) { drc = String(e); } '
    'let rulesName = null; try { rulesName = await eda.pcb_Drc.getCurrentRuleConfigurationName(); } catch(e) { rulesName = String(e); } '
    'let pairs = null; try { pairs = await eda.pcb_Drc.getAllDifferentialPairs(); } catch(e) { pairs = String(e); } '
    'let cfg = null; try { cfg = await eda.pcb_Drc.getCurrentRuleConfiguration(); } catch(e) { cfg = String(e); } '
    'return {drc, rulesName, pairs, cfg};'
)


@dataclass
class HeadlessDrcResult:
    """headless DRC 复核结果（规则逐值读回断言在内，会话必关）。"""

    session_id: str
    drc: object = None
    rules_name: object = None
    diff_pairs: object = None
    rule_config: object = None
    readback_problems: list[str] = field(default_factory=list)
    closed: bool = False
    close_error: str = ""  # 三审 H4：关闭失败/异常时的诊断信息（绝不覆盖主业务异常）


def _dig(d: object, *keys: str):
    for k in keys:
        if not isinstance(d, dict) or k not in d:
            return None
        d = d[k]
    return d


def _num_ok(v: object, expect: float) -> bool:
    try:
        return v is not None and abs(float(v) - expect) < 1e-6
    except (TypeError, ValueError):
        return False


def assert_rules_readback(cfg: object, expected: list[dict]) -> list[str]:
    """断言 ``getCurrentRuleConfiguration()`` 逐值读回注入规则（真机门禁项）。

    ``expected`` 由 :func:`expected_from_inject` 从注入统计生成；返回问题清单
    （空 = 全部零偏差）。读回路径为探针实测的编辑器内部结构（含拼写
    ``differentailPairLenTolerMax``——官方原样，勿"修正"）。
    """
    problems: list[str] = []
    for exp in expected:
        if exp["kind"] == "TRACK":
            form = _dig(cfg, "config", "Physics", "Track", exp["name"], "form")
            table = _dig(form, "data", "1") if isinstance(form, dict) else None
            if not (_num_ok(_dig(table, "minValue"), exp["min"])
                    and _num_ok(_dig(table, "defaultValue"), exp["def"])
                    and _num_ok(_dig(table, "maxValue"), exp["max"])):
                problems.append(f"TRACK 规则 {exp['name']} 读回不符: {table}")
        elif exp["kind"] == "DIFFER_ENTAIL":
            form = _dig(cfg, "config", "Physics", "Differential Pair",
                        exp["name"], "form")
            stro = _dig(form, "strokeWidthTables", "data", "1")
            if not (_num_ok(_dig(stro, "minValue"), exp["width_min"])
                    and _num_ok(_dig(stro, "defaultValue"), exp["width_def"])
                    and _num_ok(_dig(stro, "maxValue"), exp["width_max"])):
                problems.append(f"差分规则 {exp['name']} 线宽读回不符: {stro}")
            if not _num_ok(_dig(form, "diffPairSpacingTables", "data", "1", "minValue"),
                           exp["spacing"]):
                problems.append(f"差分规则 {exp['name']} 间距读回不符: "
                                f"{_dig(form, 'diffPairSpacingTables')}")
            if not _num_ok(_dig(form, "differentailPairLenTolerMax"), exp["tolerance"]):
                problems.append(f"差分规则 {exp['name']} 容差读回不符: "
                                f"{_dig(form, 'differentailPairLenTolerMax')}")
        else:
            problems.append(f"未知规则类型 {exp['kind']}（无法断言读回）")
    return problems


def expected_from_inject(rules) -> list[dict]:
    """RuleInjectResult → 真机规则读回断言期望值清单。"""
    expected: list[dict] = []
    for t in rules.track_rules:
        expected.append({"kind": "TRACK", "name": t["name"],
                         "min": t["min_mil"], "def": t["def_mil"], "max": t["max_mil"]})
    for d in rules.diff_rules:
        expected.append({"kind": "DIFFER_ENTAIL", "name": d["name"],
                         "width_min": d["width_mil"], "width_def": d["width_mil"],
                         "width_max": d["width_mil"], "spacing": d["spacing_mil"],
                         "tolerance": d["tolerance_mil"]})
    return expected


def run_headless_drc(
    eprj3_path: Path,
    *,
    pcb_uuid: str,
    expected_rules: list[dict] | None = None,
    exe: Path | str | None = None,
    open_doc_wait_seconds: float = 1.5,
) -> HeadlessDrcResult:
    """headless 会话复核：open → openDocument 就绪轮询 → DRC/规则读回 → finally 关会话。

    任何异常路径都保证 ``session close --destroy``（僵尸进程红线）；就绪/执行失败
    在会话关闭后原样抛出。
    """
    session_id = open_session(eprj3_path, exe=exe)
    result = HeadlessDrcResult(session_id=session_id)
    try:
        time.sleep(open_doc_wait_seconds)  # 实测坑：open 返回后文档树仍需就绪时间
        # 三审 H4：pcb_uuid 经 json.dumps 注入（产出合法 JS 字符串字面量，防引号注入/畸形 uuid）
        opened = invoke_js(session_id, _OPEN_DOC_CODE_TEMPLATE.replace(
            "{pcb_uuid}", json.dumps(pcb_uuid)), name="eda.dmt_EditorControl.openDocument", exe=exe)
        value = opened.get("value") if isinstance(opened.get("value"), dict) else {}
        if value.get("ready") is not True:
            raise RuntimeError(
                f"PCB 文档未能就绪: {json.dumps(opened, ensure_ascii=False)[:1200]}")

        probe = invoke_js(session_id, _DRC_PROBE_CODE, name="eda.pcb_Drc.check",
                          exe=exe)
        v = probe.get("value") if isinstance(probe.get("value"), dict) else {}
        result.drc = v.get("drc")
        result.rules_name = v.get("rulesName")
        result.diff_pairs = v.get("pairs")
        result.rule_config = v.get("cfg")
        result.readback_problems = assert_rules_readback(
            v.get("cfg"), expected_rules or [])
        return result
    finally:
        # 三审 H4：关闭失败绝不覆盖 try 中的真实业务异常；closed 严格判定
        # （rc==0 且 JSON 为 dict 且 ok is True），空输出/非 JSON/非零退出码一律判 False。
        try:
            close_res = close_session(session_id, exe=exe)
            close_json = close_res.get("json") if isinstance(close_res, dict) else None
            close_rc = close_res.get("rc") if isinstance(close_res, dict) else None
            result.closed = bool(
                close_rc == 0
                and isinstance(close_json, dict)
                and close_json.get("ok") is True
            )
            if not result.closed:
                result.close_error = (
                    "session close 未确认成功: "
                    f"rc={close_rc}, json={json.dumps(close_json, ensure_ascii=False)[:300]}"
                )
        except Exception as close_exc:  # noqa: BLE001
            result.closed = False
            result.close_error = (
                f"session close 异常: {type(close_exc).__name__}: {close_exc}"
            )
