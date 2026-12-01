"""漫漫弹所需模型的本地状态检查与下载。

只处理两类模型：谱面分析（SheetSage2 + MERT）和节拍分析（Beat This!）。
模型文件本身来自各自的上游项目，漫漫弹只负责下载到本地并调用。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import urllib.request
from pathlib import Path
from typing import Callable

from .paths import model_root

MODEL_KEYS = ("score_analysis", "beat")

SHEETSAGE2_REPO = "m-a-p/SheetSage2"
MERT_REPO = "m-a-p/MERT-v2-FullSong"
MERT_REVISION = "d8ba1c745e733b3908ce6ad16ebeb17ac7600a42"
SKIP_PATTERNS = ("assets/*", "benchmarks/*", "render_assets/*", "tests/*", "*.png", "*.mp3")

BEAT_URL = "https://cloud.cp.jku.at/public.php/dav/files/7ik4RrBKTS273gp/final0.ckpt"
BEAT_SHA256 = "8c328b45f59d8dd3dff219253ff6a8d6482be57d0133a29140e2febbf8eb8331"

Progress = Callable[[str, float | None], None]


def sheet_dir() -> Path:
    return model_root() / "SheetSage2" / "model"


def mert_dir() -> Path:
    return model_root() / "SheetSage2" / "mert"


def beat_file() -> Path:
    return model_root() / "BeatThis" / "model" / "final0.ckpt"


def _complete(directory: Path) -> bool:
    return (directory / "config.json").is_file() and (directory / "model.safetensors").is_file()


def status() -> dict[str, bool]:
    return {
        "score_analysis": _complete(sheet_dir()) and _complete(mert_dir()),
        "beat": beat_file().is_file(),
    }


def emit_progress(progress: Progress, stage: str, ratio: float | None) -> None:
    progress(stage, ratio)


def _progress_tqdm(stage: str, span: tuple[float, float], progress: Progress):
    from huggingface_hub.utils import tqdm as tqdm_base

    best = {"ratio": 0.0}

    class Reporter(tqdm_base):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._report()

        def update(self, n=1):
            super().update(n)
            self._report()

        def _report(self):
            total = getattr(self, "total", None)
            current = getattr(self, "n", 0) or 0
            if not total:
                emit_progress(progress, stage, None)
                return
            fraction = min(1.0, float(current) / float(total))
            unit = str(getattr(self, "unit", "") or "")
            if unit in {"B", "b"} or total >= 1024 * 1024:
                best["ratio"] = max(best["ratio"], fraction)
                fraction = best["ratio"]
            emit_progress(progress, stage, span[0] + (span[1] - span[0]) * fraction)

    return Reporter


def _download_repo(repo: str, destination: Path, stage: str,
                   span: tuple[float, float], progress: Progress,
                   *, revision: str | None = None) -> None:
    from huggingface_hub import snapshot_download

    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    os.environ.setdefault("HF_HUB_ENABLE_HF_TRANSFER", "0")
    endpoint = os.environ.get("HF_ENDPOINT") or "https://hf-mirror.com"
    destination.parent.mkdir(parents=True, exist_ok=True)
    emit_progress(progress, stage, span[0])
    snapshot_download(
        repo_id=repo,
        revision=revision,
        local_dir=str(destination),
        ignore_patterns=list(SKIP_PATTERNS),
        max_workers=1,
        etag_timeout=60,
        proxies={},
        endpoint=endpoint,
        tqdm_class=_progress_tqdm(stage, span, progress),
    )
    emit_progress(progress, stage, span[1])


def download_score(progress: Progress) -> None:
    _download_repo(SHEETSAGE2_REPO, sheet_dir(), "正在下载谱面分析模型", (0.0, 0.5), progress)
    _download_repo(
        MERT_REPO, mert_dir(), "正在下载谱面分析依赖模型", (0.5, 1.0), progress,
        revision=MERT_REVISION,
    )
    if not status()["score_analysis"]:
        raise RuntimeError("谱面分析模型下载完成但文件不完整")


def download_beat(progress: Progress) -> None:
    target = beat_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    digest = hashlib.sha256()
    emit_progress(progress, "正在下载节拍分析模型", 0.0)
    try:
        with opener.open(BEAT_URL, timeout=180) as response:
            length = response.headers.get("Content-Length")
            expected = int(length) if length and length.isdigit() else None
            received = 0
            with partial.open("wb") as handle:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    handle.write(chunk)
                    digest.update(chunk)
                    received += len(chunk)
                    if expected:
                        emit_progress(progress, "正在下载节拍分析模型", min(0.99, received / expected))
                    else:
                        emit_progress(progress, "正在下载节拍分析模型", None)
        if digest.hexdigest() != BEAT_SHA256:
            raise RuntimeError("节拍分析模型校验失败，请重新下载")
        partial.replace(target)
    except Exception:
        partial.unlink(missing_ok=True)
        raise
    emit_progress(progress, "节拍分析模型已就绪", 1.0)


def download(keys: list[str], progress: Progress | None = None) -> None:
    report = progress or (lambda _stage, _ratio: None)
    for key in keys:
        if key not in MODEL_KEYS:
            raise ValueError(f"未知模型：{key}")
    for key in keys:
        if key == "score_analysis":
            download_score(report)
        elif key == "beat":
            download_beat(report)
        emit_progress(report, f"{key} 完成", 1.0)


def _stdout_progress(stage: str, ratio: float | None) -> None:
    print("PROGRESS" + json.dumps({"stage": stage, "ratio": ratio}, ensure_ascii=False), flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="漫漫弹模型管理")
    parser.add_argument("action", choices=("status", "download"))
    parser.add_argument("keys", nargs="*")
    args = parser.parse_args()
    try:
        if args.action == "status":
            print(json.dumps(status(), ensure_ascii=False))
            return 0
        download(args.keys or list(MODEL_KEYS), _stdout_progress)
        return 0
    except Exception as exc:
        print(f"模型操作失败：{exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
