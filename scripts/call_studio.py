#!/usr/bin/env python3
"""命令行调用魔搭创空间「简谱助手」，上传音频并取回 MusicXML。

用法：
    export MODELSCOPE_API_TOKEN="ms-你的-token"
    python3 scripts/call_studio.py 音频.mp3 -o 输出.musicxml

可选：--separate 先分离人声、--merge 合并连续同音、--quiet 不看进度。
只依赖 Python 标准库。空间设为 private 后同样可用，前提是这个 token 属于空间所有者或协作者。
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

BASE = "https://studio-panghu01-jianpu-assistant.api-inference.modelscope.net"
# 魔搭直连即可，绕开本机可能开着的 HTTP 代理
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def request(url: str, data=None, headers=None, method=None, timeout=180):
    # 不能在这里用 with 关闭响应：SSE 需要调用方逐行读取
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    return OPENER.open(req, timeout=timeout)


def upload(path: Path, token: str) -> dict:
    boundary = "----wb" + uuid.uuid4().hex
    ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    body = b"".join([
        f"--{boundary}\r\n".encode(),
        f'Content-Disposition: form-data; name="files"; filename="{path.name}"\r\n'.encode(),
        f"Content-Type: {ctype}\r\n\r\n".encode(),
        path.read_bytes(),
        f"\r\n--{boundary}--\r\n".encode(),
    ])
    url = f"{BASE}/gradio_api/upload?upload_id={uuid.uuid4().hex}"
    resp = request(url, data=body, method="POST", timeout=300, headers={
        "Authorization": f"Bearer {token}",
        "Content-Type": f"multipart/form-data; boundary={boundary}",
    })
    raw = resp.read()
    try:
        paths = json.loads(raw)
    except ValueError:
        raise RuntimeError(f"上传失败，服务端返回：{raw[:500]!r}") from None
    return {"path": paths[0], "meta": {"_type": "gradio.FileData"}}


def call(fn: str, data: list, token: str) -> str:
    resp = request(f"{BASE}/gradio_api/call/{fn}",
                   data=json.dumps({"data": data}).encode(), method="POST", timeout=60,
                   headers={"Authorization": f"Bearer {token}",
                            "Content-Type": "application/json"})
    return json.load(resp)["event_id"]


def wait(fn: str, event_id: str, token: str, timeout=600) -> list:
    # Gradio 5 用 SSE 返回最终 data 帧，这里只取最后一帧
    resp = request(f"{BASE}/gradio_api/call/{fn}/{event_id}",
                   headers={"Authorization": f"Bearer {token}"}, timeout=timeout)
    out = None
    for raw in resp:
        line = raw.decode("utf-8", "replace").strip()
        if line.startswith("data:"):
            out = json.loads(line[5:].strip())
    if out is None:
        raise RuntimeError(f"{fn} 没有返回结果，可能是会话超时")
    return out


def download(path: str, dest: Path, token: str) -> int:
    url = f"{BASE}/gradio_api/file={urllib.parse.quote(path)}"
    resp = request(url, headers={"Authorization": f"Bearer {token}"}, timeout=300)
    data = resp.read()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return len(data)


def main() -> int:
    ap = argparse.ArgumentParser(description="调用魔搭创空间转谱")
    ap.add_argument("audio", type=Path, help="本地音频文件（mp3/wav/m4a/flac）")
    ap.add_argument("-o", "--output", type=Path, default=Path("out.musicxml"),
                    help="输出 MusicXML 路径，默认 ./out.musicxml")
    ap.add_argument("--token", default=os.environ.get("MODELSCOPE_API_TOKEN"),
                    help="魔搭 token，默认读环境变量 MODELSCOPE_API_TOKEN")
    ap.add_argument("--separate", action="store_true", help="先分离人声（更准但慢一倍）")
    ap.add_argument("--merge", action="store_true", help="合并连续同音")
    ap.add_argument("--timeout", type=int, default=1800, help="总超时秒数，默认 1800")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    if not args.token:
        print("缺少 token：先 export MODELSCOPE_API_TOKEN='ms-...' 或传 --token", file=sys.stderr)
        return 2
    if not args.audio.is_file():
        print(f"找不到音频：{args.audio}", file=sys.stderr)
        return 2

    def log(*parts):
        if not args.quiet:
            print(*parts, file=sys.stderr, flush=True)

    file_data = upload(args.audio, args.token)
    log("已上传:", file_data["path"])
    res = wait("submit", call("submit", [file_data, args.separate, args.merge], args.token), args.token)
    job_id = (res[0] or "").strip()
    if not job_id:
        raise RuntimeError(f"提交失败：{res}")
    log("任务号:", job_id)

    started = time.time()
    last = ""
    while time.time() - started < args.timeout:
        time.sleep(5)
        stage, out_file, logs = wait("poll", call("poll", [job_id], args.token), args.token)
        if stage != last:
            log(f"[{time.time() - started:6.1f}s]", stage)
            last = stage
        if out_file:
            path = out_file["path"] if isinstance(out_file, dict) else str(out_file)
            size = download(path, args.output, args.token)
            log("已保存:", args.output, f"({size} 字节)")
            print(args.output)
            return 0
        if any(k in stage for k in ("失败", "出错", "过期")):
            print(f"转谱失败：{stage}\n{(logs or '')[-1500:]}", file=sys.stderr)
            return 1
    print(f"超过 {args.timeout} 秒仍未完成", file=sys.stderr)
    return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
