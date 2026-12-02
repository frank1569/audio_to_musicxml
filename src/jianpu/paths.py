"""本地数据目录定义。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

LEGACY_DIRNAME = "ManManTan"


def migrate_legacy_root(target: Path) -> None:
    """旧版（ManManTan）目录存在而新目录不存在时，原地改名，避免重复下载模型。"""
    if os.path.lexists(target):
        return
    legacy = target.with_name(LEGACY_DIRNAME)
    if not os.path.lexists(legacy):
        return
    try:
        legacy.rename(target)
    except OSError:
        pass


def app_data_root() -> Path:
    """返回当前用户可写的数据目录。"""
    override = os.environ.get("JIANPU_DATA_DIR") or os.environ.get("MANMANTAN_DATA_DIR")
    if override:
        return Path(override).expanduser()
    if sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support" / "JianpuAssistant"
    elif sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        base = Path(local) if local else Path.home() / "AppData" / "Local"
        root = base / "JianpuAssistant"
    else:
        base = os.environ.get("XDG_DATA_HOME")
        root = (Path(base).expanduser() if base else Path.home() / ".local" / "share") / "jianpu"
    migrate_legacy_root(root)
    return root


def model_root() -> Path:
    return app_data_root()
