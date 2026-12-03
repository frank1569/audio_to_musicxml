"""调用上游模型完成谱面和节拍分析。

这个文件只包含简谱助手自己的命令行胶水代码；实际推理由用户下载的
SheetSage2 / MERT / Beat This! 模型完成。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

from .models import beat_file, mert_dir, sheet_dir
from .paths import app_data_root


def log(payload: dict[str, object]) -> None:
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def ffmpeg_binary() -> str:
    override = os.environ.get("JIANPU_FFMPEG")
    if override and Path(override).is_file():
        return override
    name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    if getattr(sys, "frozen", False):
        candidates = [
            Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "ffmpeg" / "bin" / name,
            Path(sys.executable).resolve().parent / "Resources" / "ffmpeg" / "bin" / name,
            Path(sys.executable).resolve().parent.parent / "Resources" / "ffmpeg" / "bin" / name,
        ]
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
    managed = app_data_root() / "ffmpeg" / "bin" / name
    if managed.is_file():
        return str(managed)
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg

        candidate = Path(imageio_ffmpeg.get_ffmpeg_exe())
        if candidate.is_file():
            return str(candidate)
    except Exception:
        pass
    raise RuntimeError("未找到 FFmpeg。请先安装 FFmpeg，或把它放到应用数据目录的 ffmpeg/bin 下。")


def _decode_with_av(source: Path, wav: Path, sample_rate: int) -> None:
    """用 PyAV 解码（运行时内置的 FFmpeg 库），用户无需另外装 ffmpeg。"""
    import av

    with av.open(str(source)) as container:
        stream = next((item for item in container.streams if item.type == "audio"), None)
        if stream is None:
            raise RuntimeError("文件里没有音频轨道")
        resampler = av.AudioResampler(format="s16", layout="mono", rate=sample_rate)
        with wave.open(str(wav), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(sample_rate)
            for frame in container.decode(stream):
                for item in resampler.resample(frame):
                    handle.writeframes(item.to_ndarray().tobytes())
            for item in resampler.resample(None):
                handle.writeframes(item.to_ndarray().tobytes())


def decode_audio(source: Path, wav: Path, sample_rate: int) -> None:
    # 首选内置解码：PyAV 自带 FFmpeg 库，mp3/m4a/flac 都能读，
    # 用户不必额外安装 ffmpeg（打包版尤其重要）
    av_error: Exception | None = None
    try:
        _decode_with_av(source, wav, sample_rate)
        if wav.is_file() and wav.stat().st_size > 44:
            return
        av_error = RuntimeError("解码结果为空")
    except Exception as exc:  # noqa: BLE001
        av_error = exc
        wav.unlink(missing_ok=True)

    # 后备：外部 ffmpeg 可执行文件（用户自行安装或放入应用数据目录）
    try:
        binary = ffmpeg_binary()
    except RuntimeError as exc:
        raise RuntimeError(f"音频解码失败：{av_error}；且未找到 FFmpeg 备用解码器") from exc

    command = [
        binary, "-nostdin", "-v", "error", "-y", "-i", str(source),
        "-ac", "1", "-ar", str(sample_rate), "-c:a", "pcm_s16le", str(wav),
    ]
    result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                            text=True, encoding="utf-8", errors="replace")
    if result.returncode or not wav.is_file():
        raise RuntimeError(f"音频解码失败：{result.stderr[-800:]}")


def read_pcm16(wav: Path):
    import numpy as np

    with wave.open(str(wav), "rb") as handle:
        if handle.getnchannels() != 1 or handle.getsampwidth() != 2:
            raise ValueError("音频必须是单声道 16-bit PCM")
        rate = handle.getframerate()
        data = np.frombuffer(handle.readframes(handle.getnframes()), dtype="<i2")
    return data.astype("float32") / 32768.0, rate


def pick_device(torch) -> str:
    if torch.cuda.is_available():
        return "cuda"
    if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def configure_torch(torch) -> int:
    """按物理核数配置 CPU 线程。

    实测：双核四线程的老 Intel 机器上开满 4 线程反而变慢（3.46 vs 1.96 秒/词），
    所以默认取物理核数；可用 JIANPU_THREADS 手动覆盖做实验。
    """
    override = os.environ.get("JIANPU_THREADS", "").strip()
    if override.isdigit() and int(override) > 0:
        count = int(override)
    else:
        count = _physical_cores() or os.cpu_count() or 2
    try:
        torch.set_num_threads(count)
        # interop 线程留 1，避免和 intra-op 抢核
        torch.set_num_interop_threads(1)
    except Exception:  # noqa: BLE001
        pass
    return count


def _physical_cores() -> int | None:
    try:
        import subprocess as sp

        out = sp.run(["sysctl", "-n", "hw.physicalcpu"], capture_output=True,
                     text=True, timeout=3)
        if out.returncode == 0 and out.stdout.strip().isdigit():
            return int(out.stdout.strip())
    except Exception:  # noqa: BLE001
        pass
    try:
        import psutil

        cores = psutil.cpu_count(logical=False)
        if cores:
            return int(cores)
    except Exception:  # noqa: BLE001
        pass
    if sys.platform == "win32":
        # Windows 上 os.cpu_count() 是逻辑核（含超线程），物理核约为一半；
        # 开满逻辑核在双核机上实测更慢，这里保守取一半。
        logical = os.cpu_count() or 2
        return max(1, logical // 2)
    return None


def run_sheetsage(source: Path, output: Path) -> None:
    import torch
    from transformers import AutoModel

    model_path = sheet_dir()
    if not (model_path / "config.json").is_file():
        raise RuntimeError("缺少谱面分析模型，请先下载模型")
    base_path = mert_dir()
    base_arg = {"base_model_path": str(base_path)} if (base_path / "config.json").is_file() else {}

    started = time.monotonic()
    output.mkdir(parents=True, exist_ok=True)

    def progress(info: dict[str, object]) -> None:
        log({"engine": "sheetsage", "elapsed": round(time.monotonic() - started, 1), **info})

    with tempfile.TemporaryDirectory(prefix="jianpu-sheet-") as temp:
        wav = Path(temp) / "input.wav"
        log({"engine": "sheetsage", "stage": "解码音频"})
        decode_audio(source, wav, 24000)
        samples, rate = read_pcm16(wav)
        log({"engine": "sheetsage", "stage": "加载模型"})
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
        model = AutoModel.from_pretrained(
            str(model_path), trust_remote_code=True, torch_dtype=torch.float32,
            local_files_only=True, **base_arg,
        ).eval()
        device = pick_device(torch)
        threads = configure_torch(torch)
        log({"engine": "sheetsage", "stage": f"开始转谱（{device}，{threads} 线程）"})
        model.to(device)
        with torch.inference_mode():
            model.transcribe(
                samples, sampling_rate=rate, output_dir=str(output),
                dtype="fp32", preset="paper", progress=progress,
            )
    if not (output / "events.json").is_file():
        raise RuntimeError("谱面分析没有生成 events.json")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run_beat(source: Path, output: Path) -> None:
    import torch
    from beat_this.inference import Audio2Beats

    checkpoint = beat_file()
    if not checkpoint.is_file():
        raise RuntimeError("缺少节拍分析模型，请先下载模型")
    output.mkdir(parents=True, exist_ok=True)
    destination = output / "beat_this.json"
    source_hash = sha256_file(source)
    device = pick_device(torch)
    threads = configure_torch(torch)
    log({"engine": "beat", "stage": f"加载模型（{device}，{threads} 线程）"})
    predictor = Audio2Beats(checkpoint_path=str(checkpoint), device=device, dbn=False)

    with tempfile.TemporaryDirectory(prefix="jianpu-beat-") as temp:
        wav = Path(temp) / "input.wav"
        log({"engine": "beat", "stage": "解码音频"})
        decode_audio(source, wav, 22050)
        samples, rate = read_pcm16(wav)
        log({"engine": "beat", "stage": "分析节拍"})
        with torch.inference_mode():
            beats, downbeats = predictor(samples, rate)

    payload = {
        "model": "beat_this final0",
        "source_sha256": source_hash,
        "beats_s": [float(value) for value in beats],
        "downbeats_s": [float(value) for value in downbeats],
    }
    temporary = destination.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(destination)


def main() -> int:
    parser = argparse.ArgumentParser(description="简谱助手分析引擎")
    parser.add_argument("engine", choices=("sheetsage", "beat"))
    parser.add_argument("audio", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        source = args.audio.expanduser().resolve()
        if not source.is_file():
            raise RuntimeError(f"音频不存在：{source}")
        if args.engine == "sheetsage":
            run_sheetsage(source, args.output.expanduser().resolve())
        else:
            run_beat(source, args.output.expanduser().resolve())
        return 0
    except Exception as exc:
        print(f"分析失败：{exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
