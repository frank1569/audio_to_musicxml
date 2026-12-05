"""音频分析流程：按需调用谱面分析、节拍分析与人声分离引擎。

界面靠这里输出的 JSON 行显示进度：``{"stage": 文案, "overall": 0~1}``。
``overall`` 是整段分析的总体进度，按各阶段预计耗时加权；长阶段没有细粒度
进度时用心跳按时间推进，阶段结束时用真实耗时校准后续阶段的预估。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

MODE_FILE = "analysis_mode.json"
PRIMARY_DIR = "sheetsage2"
VOCAL_DIR = "sheetsage2_vocals"
MIX_DIR = "sheetsage2_mix"
VOCAL_WAV = "vocals.wav"

# 各阶段相对音频时长的耗时系数（2 核 CPU 实测，仅用于估算进度与剩余时间）
SEPARATE_RTF = 1.15
SHEET_RTF = 5.4
BEAT_RTF = 1.9
FALLBACK_SECONDS = 50.0

# SheetSage2 内部会打出英文阶段名，翻译一下，免得界面上突然冒英文
STAGE_LABELS = {
    "audio": "读取音频",
    "encoding": "编码音频",
    "decoding": "解码音频",
    "window_complete": "分段推理",
    "notation": "生成谱面",
    "complete": "收尾",
}


def emit(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def emit_stage(text: str) -> None:
    emit({"stage": text})


def _spawn_kwargs() -> dict:
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {"start_new_session": True}


def run_child(command: list[str], progress: "Progress | None" = None) -> None:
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
            text = line.rstrip()
            if progress is not None and text.startswith("{"):
                try:
                    payload = json.loads(text)
                except ValueError:
                    payload = None
                if isinstance(payload, dict) and payload.get("stage"):
                    # 子进程自己的阶段/比例并进总体进度，不再单独打日志
                    ratio = payload.get("ratio")
                    progress.child(str(payload["stage"]),
                                   ratio if isinstance(ratio, (int, float)) else None)
                    continue
            print(text, flush=True)
        code = process.wait()
    finally:
        signal.signal(signal.SIGTERM, previous)
    if code:
        raise RuntimeError(f"分析子进程退出码 {code}")


class Progress:
    """把多个阶段折算成一条 0–1 的总进度，并让界面能算出剩余时间。"""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds if seconds and seconds > 1 else FALLBACK_SECONDS
        self.items: list[dict] = []
        self.index = -1
        self.frac = 0.0
        self.note = ""
        self._real = False
        self._started = 0.0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def plan(self, items: list[dict]) -> None:
        self.items = items

    def _total(self) -> float:
        return sum(item["weight"] for item in self.items) or 1.0

    def overall(self) -> float:
        done = sum(item["weight"] for item in self.items[: max(self.index, 0)])
        if 0 <= self.index < len(self.items):
            done += self.items[self.index]["weight"] * self.frac
        return max(0.0, min(1.0, done / self._total()))

    def _label(self) -> str:
        base = self.items[self.index]["label"] if 0 <= self.index < len(self.items) else ""
        return self.note or base

    def _emit(self) -> None:
        emit({"stage": self._label(), "overall": round(self.overall(), 4)})

    def begin(self, index: int) -> None:
        self.index = index
        self.frac = 0.0
        self._real = False
        self.note = self.items[index]["label"]
        self._started = time.monotonic()
        self._emit()
        self._stop.clear()
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._tick, daemon=True)
            self._thread.start()

    def child(self, stage: str | None, ratio: float | None) -> None:
        with self._lock:
            base = self.items[self.index]["label"] if 0 <= self.index < len(self.items) else ""
            if stage:
                stage = STAGE_LABELS.get(stage, stage)
                # 子进程文案更具体（如「分离人声 3/7 段」）：已经说明白当前在做
                # 什么就直接用，否则补上阶段名（如「正在转谱（人声轨）· 加载模型」）
                key = stage[:4]
                self.note = stage if key and key in base else (f"{base} · {stage}" if base else stage)
            if isinstance(ratio, (int, float)):
                self.frac = max(0.0, min(1.0, float(ratio)))
                self._real = True
        self._emit()

    def finish(self) -> None:
        with self._lock:
            self.frac = 1.0
        self._emit()
        # 用真实耗时校准同类型阶段，第二个转谱阶段的剩余时间会准很多
        actual = time.monotonic() - self._started
        if 0 <= self.index < len(self.items):
            item = self.items[self.index]
            expected = item["weight"]
            if expected > 0 and actual > 0:
                scale = max(0.25, min(4.0, actual / expected))
                for later in self.items[self.index + 1:]:
                    if later["kind"] == item["kind"]:
                        later["weight"] *= scale
        self._stop.set()

    def _tick(self) -> None:
        while not self._stop.wait(2.0):
            with self._lock:
                if not (0 <= self.index < len(self.items)) or self._real:
                    continue
                expected = max(1.0, self.items[self.index]["weight"])
                ratio = (time.monotonic() - self._started) / expected
                if ratio <= 1.0:
                    self.frac = max(self.frac, ratio * 0.9)
                else:
                    # 超时后仍缓慢推进：既不卡死在 92%，也不会假报完成
                    self.frac = max(self.frac, 0.9 + 0.085 * (1.0 - math.exp(-(ratio - 1.0))))
            self._emit()


def _duration(path: Path) -> float:
    """读取音频时长（秒）；失败返回 0，由 Progress 用兜底值估算。"""
    try:
        import av

        with av.open(str(path)) as container:
            stream = next((item for item in container.streams if item.type == "audio"), None)
            if stream is not None and stream.duration and stream.time_base:
                return float(stream.duration * stream.time_base)
            if container.duration:
                return float(container.duration) / 1_000_000
    except Exception:  # noqa: BLE001
        pass
    return 0.0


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

    # 上一次按哪种方式算的：换过人声分开关就必须重算谱面，否则会拿错结果
    if _read_mode(mode_file) != separate:
        emit_stage("转谱方式已改变，正在清理旧的谱面结果")
        _purge(analysis_dir / PRIMARY_DIR, analysis_dir / VOCAL_DIR, analysis_dir / MIX_DIR)

    vocals = analysis_dir / "demucs" / VOCAL_WAV
    primary = analysis_dir / PRIMARY_DIR
    vocal_out = analysis_dir / VOCAL_DIR
    mix_out = analysis_dir / MIX_DIR

    seconds = _duration(audio)
    progress = Progress(seconds)

    # 只把「这次真的要跑」的阶段算进进度总量，缓存命中的阶段不占时间
    plan: list[dict] = []

    def add(kind: str, label: str, weight: float, command: list[str]) -> None:
        plan.append({"kind": kind, "label": label, "weight": max(8.0, weight), "cmd": command})

    if separate and not vocals.is_file():
        add("separate", "正在分离人声与伴奏（较慢）", seconds * SEPARATE_RTF,
            [python, "-m", "jianpu.separate", str(audio), str(vocals.parent)])
    if separate:
        if not (vocal_out / "events.json").is_file():
            add("sheet", "正在转谱（人声轨）", seconds * SHEET_RTF,
                [python, "-m", "jianpu.engines", "sheetsage", str(vocals), str(vocal_out)])
        if not (mix_out / "events.json").is_file():
            add("sheet", "正在转谱（原始混音）", seconds * SHEET_RTF,
                [python, "-m", "jianpu.engines", "sheetsage", str(audio), str(mix_out)])
    elif not events.is_file():
        add("sheet", "正在分析音符与和弦", seconds * SHEET_RTF,
            [python, "-m", "jianpu.engines", "sheetsage", str(audio), str(primary)])

    # 拍点始终用原始混音：伴奏里的鼓点比纯人声更可靠
    if not beats.is_file():
        add("beat", "正在分析拍点与小节", seconds * BEAT_RTF,
            [python, "-m", "jianpu.engines", "beat", str(audio), str(analysis_dir / "beat_this")])

    progress.plan(plan)
    if not plan:
        emit({"stage": "分析结果已存在，直接使用缓存", "overall": 1.0})

    for index, item in enumerate(plan):
        progress.begin(index)
        run_child(item["cmd"], progress)
        progress.finish()
        if item["kind"] == "separate" and not vocals.is_file():
            raise RuntimeError("人声分离没有生成 vocals.wav")

    if separate:
        if not (vocal_out / "events.json").is_file():
            raise RuntimeError("人声轨转谱没有生成 events.json")
        if not (mix_out / "events.json").is_file():
            raise RuntimeError("混音转谱没有生成 events.json")

        emit({"stage": "正在合并两次转谱结果", "overall": 0.985})
        try:
            from .merge import merge_events

            stats = merge_events(vocal_out / "events.json", mix_out / "events.json",
                                 primary / "events.json", vocals)
            emit_stage(
                "转谱结果已合并：人声 {vocals_notes} 个音，混音补 {mix_added} 个，"
                "器乐声部 {mix_instrument} 个，忽略 {mix_skipped} 个重影".format(**stats)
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
        raise RuntimeError("未生成谱面分析结果")

    if not events.is_file():
        raise RuntimeError("未生成谱面分析结果")
    _write_mode(mode_file, separate)
    emit({"stage": "分析完成", "overall": 1.0})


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
