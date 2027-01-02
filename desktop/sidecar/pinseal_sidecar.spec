# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for PinSeal desktop CLI sidecar (--onedir).

Bundles:
- pinseal package + Jinja2 report templates (audit_report.html.j2, validation_halt_report.html.j2)
- rapidocr_onnxruntime ONNX models & config yamls (for real local OCR reconciliation)
- pymupdf / pydantic / openai / httpx / jsonschema / typer / pyyaml / cv2 / numpy / PIL / onnxruntime
- package metadata required by importlib.metadata.version("pinseal") & key deps in `pinseal doctor`
"""

from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

import rapidocr_onnxruntime

SPEC_DIR = Path(SPECPATH).resolve()
REPO_ROOT = SPEC_DIR.parent.parent
RAPIDOCR_DIR = Path(rapidocr_onnxruntime.__file__).resolve().parent

datas = [
    (str(REPO_ROOT / "src" / "pinseal" / "report" / "templates"), "pinseal/report/templates"),
]

# Include metadata so `pinseal doctor` reports real versions for pinseal & dependencies.
for pkg in (
    "pinseal",
    "pydantic",
    "pymupdf",
    "jinja2",
    "openai",
    "httpx",
    "jsonschema",
    "typer",
    "pyyaml",
    "rapidocr-onnxruntime",
    "onnxruntime",
):
    try:
        datas += copy_metadata(pkg)
    except Exception:
        pass

# Include rapidocr_onnxruntime ONNX models, config.yaml, and .py files for dynamic import_module
datas += collect_data_files("rapidocr_onnxruntime", include_py_files=True)
datas += collect_data_files("jsonschema_specifications")
datas += collect_data_files("certifi")

hiddenimports = [
    "pinseal.cli",
    "pinseal.ingest",
    "pinseal.ingest.ocr_engine",
    "pinseal.ingest.reconcile_vlm_ocr",
    "pinseal.ingest.vector_render",
    "pinseal.ingest.vlm_extract",
    "rapidocr_onnxruntime",
    "onnxruntime",
    "cv2",
    "pyclipper",
    "shapely",
    "PIL.Image",
    "yaml",
]
hiddenimports += collect_submodules("pinseal")
hiddenimports += collect_submodules("rapidocr_onnxruntime")
hiddenimports += collect_submodules("pyclipper")
hiddenimports += [
    "ch_ppocr_v3_det",
    "ch_ppocr_v3_det.text_detect",
    "ch_ppocr_v3_det.utils",
    "ch_ppocr_v3_rec",
    "ch_ppocr_v3_rec.text_recognize",
    "ch_ppocr_v3_rec.utils",
    "ch_ppocr_v2_cls",
    "ch_ppocr_v2_cls.text_cls",
    "ch_ppocr_v2_cls.utils",
]

excludes = [
    "tkinter",
    "matplotlib",
    "pandas",
    "scipy",
    "torch",
    "torchvision",
    "tensorflow",
    "keras",
    "pytest",
    "pytest_cov",
    "ruff",
    "black",
    "flask",
    "werkzeug",
    "langchain_core",
    "langchain_openai",
    "langsmith",
    "dashscope",
    "duckduckgo_search",
    "edge_tts",
    "ollama",
    "openpyxl",
    "python_docx",
    "pptx",
    "xlsxwriter",
    "py7zr",
    "serial",
    "paho",
    "IPython",
    "jupyter",
    "notebook",
    "contourpy",
    "kiwisolver",
    "fontTools",
]

a = Analysis(
    [str(SPEC_DIR / "pinseal_sidecar.py")],
    pathex=[str(REPO_ROOT / "src"), str(RAPIDOCR_DIR)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="pinseal-sidecar",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="pinseal-sidecar",
)
