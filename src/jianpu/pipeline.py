"""音频分析流程：按需调用谱面分析和节拍分析引擎。"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
from pathlib import Path


def emit_stage(text: str) -> None:
    print(json.dumps({"stage": text}, ensure_ascii=False), flush=True)


def _spawn_kwargs() -> dict:
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {"start_new_session": True}


def run_child(command: list[str]) -> None:
    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
        **_spawn_kwargs(),
    )
    assert process.stdout is not None

    def terminate(_signum, _frame):
        try:
            if hasattr(os, "killpg"):
                os.killpg(process.pid, signal.SIGTERM)
            else:
                process.terminate()
        except (ProcessLookupError, OSError):
            pass

    previous = signal.signal(signal.SIGTERM, terminate)
    try:
        for line in process.stdout:
            print(line, end="", flush=True)
        code = process.wait()
    finally:
        signal.signal(signal.SIGTERM, previous)
    if code:
        raise RuntimeError(f"分析子进程退出码 {code}")


def analyze(audio: Path, analysis_dir: Path) -> None:
    analysis_dir.mkdir(parents=True, exist_ok=True)
    events = analysis_dir / "sheetsage2" / "events.json"
    beats = analysis_dir / "beat_this" / "beat_this.json"
    python = sys.executable

    if not events.is_file():
        emit_stage("正在分析音符与和弦")
        run_child([python, "-m", "jianpu.engines", "sheetsage", str(audio), str(analysis_dir / "sheetsage2")])
    else:
        emit_stage("谱面分析结果已存在，跳过")

    if not beats.is_file():
        emit_stage("正在分析拍点与小节")
        run_child([python, "-m", "jianpu.engines", "beat", str(audio), str(analysis_dir / "beat_this")])
    else:
        emit_stage("节拍分析结果已存在，跳过")

    if not events.is_file():
        raise RuntimeError("未生成谱面分析结果")


def main() -> int:
    parser = argparse.ArgumentParser(description="简谱助手音频分析流程")
    parser.add_argument("audio", type=Path)
    parser.add_argument("analysis_dir", type=Path)
    args = parser.parse_args()
    try:
        audio = args.audio.expanduser().resolve()
        if not audio.is_file():
            raise RuntimeError(f"音频不存在：{audio}")
        analyze(audio, args.analysis_dir.expanduser().resolve())
        return 0
    except Exception as exc:
        print(f"分析流程失败：{exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
