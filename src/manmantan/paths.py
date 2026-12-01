"""本地数据目录定义。"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def app_data_root() -> Path:
    """返回当前用户可写的数据目录。"""
    override = os.environ.get("MANMANTAN_DATA_DIR")
    if override:
        return Path(override).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "ManManTan"
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        base = Path(local) if local else Path.home() / "AppData" / "Local"
        return base / "ManManTan"
    base = os.environ.get("XDG_DATA_HOME")
    return Path(base).expanduser() if base else Path.home() / ".local" / "share" / "manmantan"


def model_root() -> Path:
    return app_data_root()
