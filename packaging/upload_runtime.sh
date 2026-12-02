#!/bin/bash
# 把运行时归档上传到 GitHub Releases（需要带 repo 权限的 Personal Access Token）
#
# 用法：
#   GITHUB_TOKEN=ghp_xxx ./packaging/upload_runtime.sh            # 默认 tag runtime-v1
#   GITHUB_TOKEN=ghp_xxx REPO=user/repo ./packaging/upload_runtime.sh runtime-v1
#
# 上传完成后，用 packaging/make_manifest.py 把下载地址写进清单。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

TAG="${1:-runtime-v1}"
REPO="${REPO:-frank1569/audio_to_musicxml}"
TOKEN="${GITHUB_TOKEN:-}"
SRC="${SRC:-resources/runtime.tar.gz}"
ASSET="runtime-macos.tar.gz"

if [ -z "$TOKEN" ]; then
  echo "缺少 GITHUB_TOKEN" >&2
  exit 1
fi
if [ ! -f "$SRC" ]; then
  echo "找不到 $SRC" >&2
  exit 1
fi

API="https://api.github.com/repos/$REPO/releases"
AUTH=(-H "Authorization: Bearer $TOKEN" -H "Accept: application/vnd.github+json")

echo "== 创建/获取 release: $TAG =="
BODY="{\"tag_name\":\"$TAG\",\"name\":\"Runtime $TAG\",\"body\":\"简谱助手运行时归档\"}"
RESP=$(curl -sS -X POST "${AUTH[@]}" -H "Content-Type: application/json" -d "$BODY" "$API" || true)
UPLOAD=$(printf '%s' "$RESP" | sed -n 's/.*"upload_url": *"\([^"]*\)".*/\1/p')
if [ -z "$UPLOAD" ]; then
  echo "release 已存在或创建失败，尝试读取已有 release…"
  RESP=$(curl -sS "${AUTH[@]}" "$API/tags/$TAG")
  UPLOAD=$(printf '%s' "$RESP" | sed -n 's/.*"upload_url": *"\([^"]*\)".*/\1/p')
fi
if [ -z "$UPLOAD" ]; then
  echo "无法获取上传地址，服务端返回：" >&2
  printf '%s\n' "$RESP" | head -20 >&2
  exit 1
fi
UPLOAD="${UPLOAD%%\{*}?name=$ASSET"

echo "== 上传 $SRC → $ASSET（$(du -h "$SRC" | cut -f1)）=="
curl -sS -X POST "${AUTH[@]}" \
  -H "Content-Type: application/octet-stream" \
  --data-binary @"$SRC" \
  "$UPLOAD" -o /tmp/gh-upload.json -w "HTTP %{http_code}\n"

python3 - <<'PY'
import json
data = json.load(open('/tmp/gh-upload.json'))
if 'browser_download_url' in data:
    print('下载地址：', data['browser_download_url'])
else:
    print('上传可能失败：', json.dumps(data, ensure_ascii=False)[:400])
PY
