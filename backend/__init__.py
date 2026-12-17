"""1212zz-可研智写工作台 backend package."""
from __future__ import annotations

import json
from pathlib import Path

_FALLBACK_VERSION = "0.9.16"


def _resolve_version() -> str:
    here = Path(__file__).resolve()
    candidates = (
        here.parent.parent / "plugin" / "package.json",
        here.parent.parent.parent / "package.json",
    )
    for pkg_path in candidates:
        try:
            if pkg_path.is_file():
                data = json.loads(pkg_path.read_text(encoding="utf-8"))
                ver = str(data.get("version") or "").strip()
                if ver:
                    return ver
        except Exception:
            continue
    return _FALLBACK_VERSION


__version__ = _resolve_version()
