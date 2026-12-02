#!/bin/bash
# 构建 macOS 瘦身版（app 不含运行时）+ 打包 DMG
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

BUILD_PY="${BUILD_PY:-$ROOT/.buildenv/bin/python}"
if [ ! -x "$BUILD_PY" ]; then
  echo "缺少构建环境：$BUILD_PY" >&2
  echo "请先运行：python3 -m venv .buildenv && .buildenv/bin/pip install pyinstaller PySide6-Essentials" >&2
  exit 1
fi

if [ ! -f "resources/runtime_manifest.json" ]; then
  echo "警告：resources/runtime_manifest.json 不存在，首次启动将无法下载运行时。" >&2
fi

# 不整目录 rm -rf：PyInstaller 的 --noconfirm 会自行覆盖旧输出，
# DMG 用 hdiutil -ov 覆盖，避免误删的同时也少一次全量写入。
export PYINSTALLER_CONFIG_DIR="$ROOT/.pyinstaller-cache"
"$BUILD_PY" -m PyInstaller --noconfirm \
  --distpath dist_lite --workpath build_lite \
  packaging/jianpu_lite.spec

APP="$ROOT/dist_lite/简谱助手.app"
DMG="$ROOT/dist_lite/简谱助手.dmg"

echo "== app 体积 =="
du -sh "$APP"

rm -f "$DMG"
hdiutil create -volname "简谱助手" -srcfolder "$APP" -ov -format UDZO "$DMG" >/dev/null
echo "== dmg 体积 =="
ls -lh "$DMG" | awk '{print $5, $9}'
