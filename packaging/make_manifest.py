#!/usr/bin/env python3
"""生成/更新运行时下载清单 runtime_manifest.json。

用法：
  python packaging/make_manifest.py \
      --archive resources/runtime.tar.gz --platform macos \
      --url https://github.com/USER/REPO/releases/download/runtime-v1/runtime-macos.tar.gz \
      --url https://modelscope.cn/.../runtime-macos.tar.gz

清单会被打进 app（Resources/runtime_manifest.json），首次启动据此下载。
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--archive", required=True)
    ap.add_argument("--platform", required=True, choices=["macos", "windows", "linux"])
    ap.add_argument("--url", action="append", default=[])
    ap.add_argument("--name", default=None, help="下载后的文件名")
    ap.add_argument("--out", default=str(ROOT / "resources" / "runtime_manifest.json"))
    args = ap.parse_args()

    archive = Path(args.archive).expanduser().resolve()
    if not archive.is_file():
        raise SystemExit(f"归档不存在：{archive}")
    if not args.url:
        raise SystemExit("至少需要一个 --url")

    out = Path(args.out)
    data = {"version": 1, "archives": {}}
    if out.is_file():
        try:
            data = json.loads(out.read_text(encoding="utf-8"))
            data.setdefault("archives", {})
        except Exception:
            pass

    data["archives"][args.platform] = {
        "name": args.name or archive.name,
        "size": archive.stat().st_size,
        "sha256": sha256(archive),
        "urls": args.url,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    entry = data["archives"][args.platform]
    print(f"已写入 {out}")
    print(f"  platform: {args.platform}")
    print(f"  size    : {entry['size'] / 1e6:.1f} MB")
    print(f"  sha256  : {entry['sha256']}")
    for url in entry["urls"]:
        print(f"  url     : {url}")


if __name__ == "__main__":
    main()
