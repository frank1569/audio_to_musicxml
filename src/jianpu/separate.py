"""人声分离：用内置的 torchaudio HDemucs 从混音里取出人声轨。

只做转谱真正需要的事：输出一条与原始音频**时间轴完全对齐**的人声单声道 wav。
做法是先按能量裁掉首尾静音再跑模型（省时间、也避免模型在长静音上产生噪声），
跑完再把结果按原来的采样位置放回去，所以事件时间与原始音频一一对应。

模型权重由 :mod:`jianpu.models` 下载，torchaudio 自带模型结构，不需要额外依赖。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import wave
from pathlib import Path

SAMPLE_RATE = 44100
SEGMENT_SECONDS = 9.0
OVERLAP_SECONDS = 1.0
VOCAL_INDEX = 3  # HDemucs 的输出顺序：drums / bass / other / vocals
SILENCE_LEVEL = 1e-4  # 约 -80 dBFS，低于这个值视为无声
SILENCE_MARGIN = 0.5  # 裁切时给两端留的余量（秒）


def log(payload: dict[str, object]) -> None:
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def _decode(path: Path):
    """用 PyAV 解码成立体声 float32 张量（采样率 44.1 kHz）。"""
    import av
    import torch

    chunks = []
    with av.open(str(path)) as container:
        stream = next((item for item in container.streams if item.type == "audio"), None)
        if stream is None:
            raise RuntimeError("文件里没有音频轨道")
        resampler = av.AudioResampler(format="fltp", layout="stereo", rate=SAMPLE_RATE)
        for frame in container.decode(stream):
            for item in resampler.resample(frame):
                chunks.append(torch.from_numpy(item.to_ndarray()))
        for item in resampler.resample(None):
            chunks.append(torch.from_numpy(item.to_ndarray()))
    if not chunks:
        raise RuntimeError("解码结果为空")
    return torch.cat(chunks, dim=1)


def _trim(x, block: int = 1024):
    """返回有声区间 [start, end) 的采样下标，两端各留一点余量。"""
    import torch

    total = x.shape[-1]
    if total < block:
        return 0, total
    mono = x.mean(dim=0).abs()
    peak = mono.unfold(0, block, block).amax(dim=1)
    voiced = (peak > SILENCE_LEVEL).nonzero()
    if voiced.numel() == 0:
        return 0, total
    margin = int(SILENCE_MARGIN * SAMPLE_RATE)
    start = max(0, int(voiced[0]) * block - margin)
    end = min(total, (int(voiced[-1]) + 1) * block + margin)
    # 裁得太狠（几乎全被当成静音）时不裁，避免误判导致空输出
    if end - start < SAMPLE_RATE:
        return 0, total
    return start, end


def load_model(checkpoint: Path):
    """构造 HDemucs 并载入本地权重（不联网）。"""
    import torch
    from torchaudio.pipelines import HDEMUCS_HIGH_MUSDB_PLUS

    if not checkpoint.is_file():
        raise RuntimeError("缺少人声分离模型，请先下载模型")
    factory = getattr(HDEMUCS_HIGH_MUSDB_PLUS, "_model_factory_func", None)
    if factory is not None:
        model = factory()
    else:  # torchaudio 若改了内部结构，退回它自己的构造入口
        model = HDEMUCS_HIGH_MUSDB_PLUS.get_model()
        model.eval()
        return model
    model.load_state_dict(torch.load(checkpoint, map_location="cpu", weights_only=False))
    model.eval()
    return model


def separate_tensor(model, x, segment_seconds: float = SEGMENT_SECONDS,
                    overlap_seconds: float = OVERLAP_SECONDS, progress=None):
    """分块推理并做重叠相加，返回人声轨 (channels, samples)。"""
    import torch

    total = x.shape[-1]
    seg = int(segment_seconds * SAMPLE_RATE)
    hop = max(1, int((segment_seconds - overlap_seconds) * SAMPLE_RATE))
    ramp = int(overlap_seconds * SAMPLE_RATE)

    out = torch.zeros(x.shape[0], total)
    weight = torch.zeros(total)
    window = torch.ones(seg)
    if 0 < ramp < seg:
        window[:ramp] = torch.linspace(0.0, 1.0, ramp)
        window[-ramp:] = torch.linspace(1.0, 0.0, ramp)

    starts = list(range(0, total, hop))
    for index, pos in enumerate(starts, 1):
        piece = x[:, pos:pos + seg]
        if piece.shape[-1] < seg:
            piece = torch.nn.functional.pad(piece, (0, seg - piece.shape[-1]))
        with torch.inference_mode():
            sources = model(piece.unsqueeze(0))[0]
        n = min(seg, total - pos)
        out[:, pos:pos + n] += sources[VOCAL_INDEX, :, :n] * window[:n]
        weight[pos:pos + n] += window[:n]
        if progress is not None:
            progress(index, len(starts), pos)
    return out / weight.clamp(min=1e-3)


def separate(audio: Path, output_dir: Path, checkpoint: Path) -> Path:
    """把 audio 的人声轨写到 ``output_dir/vocals.wav``，返回该路径。"""
    import numpy as np
    import torch

    from .engines import configure_torch

    started = time.monotonic()

    def stage(text: str, ratio: float | None = None) -> None:
        log({"engine": "separate", "stage": text, "ratio": ratio})

    stage("解码音频")
    x = _decode(audio)
    start, end = _trim(x)
    trimmed = x[:, start:end]
    seconds = (end - start) / SAMPLE_RATE

    stage("加载人声分离模型")
    threads = configure_torch(torch)
    model = load_model(checkpoint)
    stage(f"分离人声（{threads} 线程，约 {seconds:.0f} 秒音频）", 0.0)

    def report(done: int, total_count: int, pos: int) -> None:
        stage(
            f"分离人声  {done}/{total_count} 段 · {pos / SAMPLE_RATE:.0f}s / {seconds:.0f}s",
            done / max(1, total_count),
        )

    vocals = separate_tensor(model, trimmed, progress=report)

    # 按原长度铺一条单声道：转谱只需要旋律，单声道体积减半；
    # 被裁掉的静音段留零，时间轴与原始音频严格对齐
    mono = torch.zeros(x.shape[-1])
    mono[start:end] = vocals[:, : end - start].mean(dim=0)
    mono = mono.clamp(-1.0, 1.0).numpy()

    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / "vocals.wav"
    temporary = target.with_name(target.name + ".tmp")

    with wave.open(str(temporary), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(SAMPLE_RATE)
        handle.writeframes((mono * 32767).astype("<i2").tobytes())
    temporary.replace(target)
    stage(f"人声分离完成，用时 {time.monotonic() - started:.0f} 秒", 1.0)
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description="简谱助手人声分离")
    parser.add_argument("audio", type=Path)
    parser.add_argument("output_dir", type=Path)
    args = parser.parse_args()
    try:
        from .models import separate_file

        source = args.audio.expanduser().resolve()
        if not source.is_file():
            raise RuntimeError(f"音频不存在：{source}")
        separate(source, args.output_dir.expanduser().resolve(), separate_file())
        return 0
    except Exception as exc:
        print(f"人声分离失败：{exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
