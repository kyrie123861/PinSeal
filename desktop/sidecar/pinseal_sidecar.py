"""PyInstaller sidecar entrypoint for the PinSeal desktop workbench.

Thin launcher only: invokes the existing ``pinseal.cli:app`` unmodified so the
desktop exe shares the exact same CLI contract, JSON output, Exit codes (0/1/2/3),
reconciliation, circuit breakers, and signing audit chain.
"""

from __future__ import annotations

import logging
import os
import sys


def _configure_stdio() -> None:
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                pass


def _configure_stderr_logging() -> None:
    """Forward read-only library logs to stderr without touching stdout JSON."""
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("[%(levelname)s] %(name)s: %(message)s"))
    root = logging.getLogger("pinseal")
    root.setLevel(logging.INFO)
    if not root.handlers:
        root.addHandler(handler)
    root.propagate = False


def main() -> None:
    _configure_stdio()
    _configure_stderr_logging()
    from pinseal.cli import app

    app()


if __name__ == "__main__":
    main()
