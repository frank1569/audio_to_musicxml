"""音频分析流程：按需调用谱面分析、节拍分析与人声分离引擎。"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

MODE_FILE = "analysis_mode.json"
PRIMARY_DIR = "sheetsage2"
VOCAL_DIR = "sheetsage2_vocals"
MIX_DIR = "sheetsage2_mix"
VOCAL_WAV = "vocals.wav"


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


def _read_mode(path: Path) -> bool:
    """读取上次使用的转谱方式；老版本缓存没有这个标记，按「不分离」处理。"""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return False
    return bool(payload.get("separate"))


def _write_mode(path: Path, separate: bool) -> None:
    payload = {"separate": bool(separate), "version": 1}
    try:
        path.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")
    except OSError:
        pass


def _purge(*directories: Path) -> None:
    for item in directories:
        if item.is_dir():
            shutil.rmtree(item, ignore_errors=True)


def analyze(audio: Path, analysis_dir: Path, separate: bool = False) -> None:
    analysis_dir.mkdir(parents=True, exist_ok=True)
    events = analysis_dir / PRIMARY_DIR / "events.json"
    beats = analysis_dir / "beat_this" / "beat_this.json"
    python = sys.executable
    mode_file = analysis_dir / MODE_FILE

    # 上一次按哪种方式算的：换过人声分离开关就必须重算谱面，否则会拿错结果
    if _read_mode(mode_file) != separate:
        emit_stage("转谱方式已改变，正在清理旧的谱面结果")
        _purge(analysis_dir / PRIMARY_DIR, analysis_dir / VOCAL_DIR, analysis_dir / MIX_DIR)

    vocals = analysis_dir / "demucs" / VOCAL_WAV
    if separate and not vocals.is_file():
        emit_stage("正在分离人声与伴奏（这一步较慢，请耐心等待）")
        run_child([python, "-m", "jianpu.separate",
                   str(audio), str(vocals.parent)])
        if not vocals.is_file():
            raise RuntimeError("人声分离没有生成 vocals.wav")
    elif separate:
        emit_stage("人声分离结果已存在，跳过")

    primary = analysis_dir / PRIMARY_DIR
    if separate:
        vocal_out = analysis_dir / VOCAL_DIR
        mix_out = analysis_dir / MIX_DIR
        if not (vocal_out / "events.json").is_file():
            emit_stage("正在转谱（人声轨）")
            run_child([python, "-m", "jianpu.engines", "sheetsage",
                       str(vocals), str(vocal_out)])
        else:
            emit_stage("人声轨转谱结果已存在，跳过")
        if not (mix_out / "events.json").is_file():
            emit_stage("正在转谱（原始混音）")
            run_child([python, "-m", "jianpu.engines", "sheetsage",
                       str(audio), str(mix_out)])
        else:
            emit_stage("混音转谱结果已存在，跳过")
        if not (vocal_out / "events.json").is_file():
            raise RuntimeError("人声轨转谱没有生成 events.json")
        if not (mix_out / "events.json").is_file():
            raise RuntimeError("混音转谱没有生成 events.json")

        emit_stage("正在合并两次转谱结果")
        try:
            from .merge import merge_events

            stats = merge_events(vocal_out / "events.json", mix_out / "events.json",
                                 primary / "events.json")
            emit_stage(
                "转谱结果已合并：人声 {vocals_notes} 个音，混音补 {mix_added} 个音，"
                "忽略 {mix_skipped} 个伴奏重影".format(**stats)
            )
        except Exception as exc:  # noqa: BLE001
            # 合并失败不能挡住出谱：退回只看混音，行为与旧版本一致
            emit_stage(f"合并失败（{exc}），改用混音转谱结果")
            primary.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(mix_out / "events.json", primary / "events.json")

        # 网格不可用时下游会退回 ABC，这里放人声轨的 ABC 作为兜底
        vocal_abc = vocal_out / "score.abc"
        if vocal_abc.is_file():
            primary.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(vocal_abc, primary / "score.abc")
    elif not events.is_file():
        emit_stage("正在分析音符与和弦")
        run_child([python, "-m", "jianpu.engines", "sheetsage", str(audio), str(primary)])
    else:
        emit_stage("谱面分析结果已存在，跳过")

    # 拍点始终用原始混音：伴奏里的鼓点比纯人声更可靠
    if not beats.is_file():
        emit_stage("正在分析拍点与小节")
        run_child([python, "-m", "jianpu.engines", "beat", str(audio), str(analysis_dir / "beat_this")])
    else:
        emit_stage("节拍分析结果已存在，跳过")

    if not events.is_file():
        raise RuntimeError("未生成谱面分析结果")
    _write_mode(mode_file, separate)


def main() -> int:
    parser = argparse.ArgumentParser(description="简谱助手音频分析流程")
    parser.add_argument("audio", type=Path)
    parser.add_argument("analysis_dir", type=Path)
    parser.add_argument("--separate", action="store_true",
                        help="先分离人声，再分别用人声轨与原始混音各转一次谱并合并")
    args = parser.parse_args()
    try:
        audio = args.audio.expanduser().resolve()
        if not audio.is_file():
            raise RuntimeError(f"音频不存在：{audio}")
        analyze(audio, args.analysis_dir.expanduser().resolve(), args.separate)
        return 0
    except Exception as exc:
        print(f"分析流程失败：{exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
