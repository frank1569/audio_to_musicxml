#!/usr/bin/env python3
"""生成 Windows 可执行文件的版本资源。

PyInstaller 的 ``EXE(version=...)`` 需要一个 VSVersionInfo 文本文件，
内容由 ``src/jianpu/__init__.py`` 的 ``__version__`` 决定，避免版本号多处漂移。

产出：packaging/win_version.txt
标准输出：``VERSION=1.1.0``（给打包脚本同步 Inno Setup 的版本号）
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INIT = ROOT / "src" / "jianpu" / "__init__.py"
TARGET = ROOT / "packaging" / "win_version.txt"

TEMPLATE = """# 由 packaging/make_win_version.py 生成，请勿手改
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=({v0}, {v1}, {v2}, 0),
    prodvers=({v0}, {v1}, {v2}, 0),
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo(
      [
        StringTable(
          '080404B0',
          [StringStruct('CompanyName', 'Jianpu Assistant'),
           StringStruct('FileDescription', '简谱助手'),
           StringStruct('FileVersion', '{version}'),
           StringStruct('InternalName', 'JianpuAssistant'),
           StringStruct('LegalCopyright', 'SheetSage2 / MERT 权重为 CC BY-NC 4.0，仅供非商业使用'),
           StringStruct('OriginalFilename', 'JianpuAssistant.exe'),
           StringStruct('ProductName', '简谱助手'),
           StringStruct('ProductVersion', '{version}')])
      ]),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])
  ]
)
"""


def read_version() -> str:
    text = INIT.read_text(encoding="utf-8")
    match = re.search(r'__version__\s*=\s*"([^"]+)"', text)
    if not match:
        raise SystemExit(f"在 {INIT} 里找不到 __version__")
    return match.group(1)


def main() -> int:
    # CI 的 Windows 控制台默认是 cp1252，中文 print 会直接抛 UnicodeEncodeError
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    version = read_version()
    parts = (version.split(".") + ["0", "0", "0"])[:3]
    try:
        v0, v1, v2 = (int(p) for p in parts)
    except ValueError:
        raise SystemExit(f"版本号需要是 1.2.3 形式，当前：{version}")

    TARGET.write_text(
        TEMPLATE.format(version=version, v0=v0, v1=v1, v2=v2), encoding="utf-8")
    print(f"VERSION={version}")
    print(f"写入 {TARGET.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
