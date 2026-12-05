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

# 图标与 DMG 背景：源文件在 resources/，缺了或改了才重新生成
if [ ! -f resources/icon.icns ] || [ resources/icon.svg -nt resources/icon.icns ]; then
  echo "== 生成应用图标 =="
  QT_QPA_PLATFORM=offscreen "$BUILD_PY" packaging/make_icon.py
fi
if [ ! -f "resources/dmg-background@2x.png" ] || [ packaging/make_dmg_background.py -nt "resources/dmg-background@2x.png" ]; then
  echo "== 生成 DMG 背景 =="
  QT_QPA_PLATFORM=offscreen "$BUILD_PY" packaging/make_dmg_background.py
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

# 拖拽式安装：窗口里放 app 与「应用程序」快捷方式，背景带箭头与说明
if "$BUILD_PY" -c "import dmgbuild" >/dev/null 2>&1; then
  "$BUILD_PY" -m dmgbuild -s packaging/dmg_settings.py \
    -D app="$APP" -D root="$ROOT" -D filename="$DMG" \
    "简谱助手" "$DMG"
else
  echo "未安装 dmgbuild，退回普通 DMG（无拖拽窗口）：$BUILD_PY -m pip install dmgbuild" >&2
  STAGE="$(mktemp -d)"
  cp -R "$APP" "$STAGE/"
  ln -s /Applications "$STAGE/应用程序"
  hdiutil create -volname "简谱助手" -srcfolder "$STAGE" -ov -format UDZO "$DMG" >/dev/null
  rm -rf "$STAGE"
fi

echo "== dmg 体积 =="
ls -lh "$DMG" | awk '{print $5, $9}'
