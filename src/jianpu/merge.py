"""把人声轨与原始混音两次转谱的结果合成一份事件表。

两遍转谱各自只看得到一半事实：

* 人声轨上没有伴奏，被盖住的旋律能露出来，但间奏、前奏里的乐器旋律是空的；
* 原始混音里伴奏齐全，但人声经常被压住、漏音。

所以规则是——**人声声部以人声轨为准，只在人声轨漏掉的短空档里用混音补**；
器乐声部取混音里除主旋律以外的轨道（track 1 及以上），只在没人唱的地方保留。

混音补偿必须过门控，否则整段前奏、间奏的器乐 hook 会被当成「人声空档」
补进人声声部：一个音要么落在已检出人声片段的 ``NEAR_VOCAL_SECONDS`` 以内，
要么该时刻人声轨本身还有能量（换气、拖长音时转谱容易漏）。

和弦始终取混音的（伴奏才是和声的来源），调性与段落标记同样取混音。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import wave
from dataclasses import dataclass
from pathlib import Path

from .beatgrid import _chord_symbol

# 两个音之间小于这个间隔就算「同一个人声片段」，避免换气被当成间奏
GAP_SECONDS = 1.0
# 同一音高、起点相差这么近，视为同一次转谱的重复检出
DUPLICATE_SECONDS = 0.09
# 混音补音离最近的人声片段超过这个距离，就不当人声看
NEAR_VOCAL_SECONDS = 2.0
# 人声轨能量分析窗口（秒）与「有人在唱」的绝对下限（满量程 1.0 的比值）
ENERGY_WINDOW = 0.12
ENERGY_FLOOR = 0.006

TRACK_VOCAL = 0
TRACK_INSTRUMENT = 1


@dataclass(frozen=True)
class NoteEvent:
    start: float
    end: float
    midi: int
    track: int = 0


@dataclass
class Parsed:
    notes: list[NoteEvent]
    chords: list[tuple[float, str]]
    key: str
    sections: list[tuple[float, str]]


def _parse(path: Path) -> Parsed:
    raw = json.loads(path.read_text(encoding="utf-8"))
    notes: list[NoteEvent] = []
    chords: list[tuple[float, str]] = []
    sections: list[tuple[float, str]] = []
    key = ""
    for event in raw.get("events") or []:
        try:
            start = float(event.get("time") or 0.0)
        except (TypeError, ValueError):
            continue
        values = event.get("values") or {}
        for item in values.get("melody") or []:
            try:
                midi = int(item["pitch"])
                end = float(item["end_time"])
                track = int(item.get("track") or 0)
            except (KeyError, TypeError, ValueError):
                continue
            if end > start + 0.05:
                notes.append(NoteEvent(start, end, midi, track))
        symbol = _chord_symbol(values.get("chord"))
        if symbol:
            chords.append((start, symbol))
        if not key and values.get("key"):
            key = str(values["key"])
        label = values.get("structure")
        if label and (not sections or sections[-1][1] != str(label)):
            sections.append((start, str(label)))
    notes.sort(key=lambda item: (item.start, item.midi))
    return Parsed(notes, chords, key, sections)


def _coverage(notes: list[NoteEvent], gap: float) -> list[tuple[float, float]]:
    """把音符区间并成「有人声唱歌」的时间段。"""
    spans: list[list[float]] = []
    for note in sorted(notes, key=lambda item: item.start):
        if spans and note.start - spans[-1][1] <= gap:
            spans[-1][1] = max(spans[-1][1], note.end)
        else:
            spans.append([note.start, note.end])
    return [(start, end) for start, end in spans]


def _covered(spans: list[tuple[float, float]], moment: float) -> bool:
    for start, end in spans:
        if start <= moment <= end:
            return True
        if start > moment:
            break
    return False


def _distance(spans: list[tuple[float, float]], moment: float) -> float:
    """到最近人声片段的距离（秒）；落在片段内为 0，没有任何片段为无穷大。"""
    best = math.inf
    for start, end in spans:
        if start <= moment <= end:
            return 0.0
        best = min(best, abs(moment - start), abs(moment - end))
    return best


def _vocal_energy(path: Path) -> tuple[list[float], float]:
    """按 ``ENERGY_WINDOW`` 切窗算人声轨 RMS，返回 (逐窗能量, 判定阈值)。

    阈值取「有声窗」的偏低分位再压一点：伴奏渗漏、尾音都在绝对下限以下，
    真正的换气/拖长音能过线。读不出来时返回空表，调用方只按时间距离判断。
    """
    try:
        with wave.open(str(path), "rb") as handle:
            if handle.getsampwidth() != 2:
                return [], 0.0
            rate = handle.getframerate()
            channels = max(1, handle.getnchannels())
            window = max(1, int(rate * ENERGY_WINDOW))
            raw = handle.readframes(handle.getnframes())
    except Exception:  # noqa: BLE001
        return [], 0.0
    if not raw or rate <= 0:
        return [], 0.0

    values: list[float]
    try:
        import numpy as np

        samples = np.frombuffer(raw, dtype="<i2")
        if channels > 1:
            samples = samples[::channels]
        samples = samples.astype(np.float32) / 32768.0
        pad = (-len(samples)) % window
        if pad:
            samples = np.pad(samples, (0, pad))
        frames = samples.reshape(-1, window)
        values = [float(item) for item in np.sqrt((frames ** 2).mean(axis=1))]
    except Exception:  # noqa: BLE001
        values = _vocal_energy_fallback(raw, channels, window)
    if not values:
        return [], 0.0

    ordered = sorted(values)
    loud = ordered[int(len(ordered) * 0.95)] if ordered[-1] > 0 else 0.0
    threshold = max(ENERGY_FLOOR, loud * 0.10)
    return values, threshold


def _vocal_energy_fallback(raw: bytes, channels: int, window: int) -> list[float]:
    """没有 numpy 时用标准库算，慢一点但结果一致。"""
    import array

    values: list[float] = []
    stride = window * channels * 2
    for offset in range(0, len(raw), stride):
        chunk = raw[offset:offset + stride]
        samples = array.array("h")
        samples.frombytes(chunk[: len(chunk) - (len(chunk) % (2 * channels))])
        if channels > 1:
            samples = samples[::channels]
        if not samples:
            break
        total = 0.0
        for value in samples:
            total += value * value
        values.append(math.sqrt(total / len(samples)) / 32768.0)
    return values


def _loud(energy: list[float], threshold: float, moment: float) -> bool:
    if not energy or threshold <= 0:
        return False
    index = int(moment / ENERGY_WINDOW)
    if 0 <= index < len(energy):
        return energy[index] >= threshold
    return False


def merge_events(vocals: Path, mix: Path, output: Path,
                 vocal_audio: Path | None = None) -> dict[str, int]:
    """合并两遍转谱，写出 ``output``（Schema 与 SheetSage2 的 events.json 兼容）。

    ``vocal_audio`` 给出分离出的人声轨时，额外用它的能量判断「这里到底有没有
    人在唱」，比只看音符位置可靠。
    """
    vocal_pass = _parse(vocals)
    mix_pass = _parse(mix)
    # 人声轨上只认主旋律轨（track 0）：分离后不会有伴奏声部，
    # 若模型仍写出第二轨，那多半是幻觉，拿来当「有人声」会把间奏吃掉
    vocal_notes = [note for note in vocal_pass.notes if note.track == 0]
    spans = _coverage(vocal_notes, GAP_SECONDS)
    energy, threshold = _vocal_energy(vocal_audio) if vocal_audio else ([], 0.0)
    # 整首没检出人声（纯器乐）时不能开这个门，否则所有音符都会被判成器乐
    gate = bool(spans)

    kept: list[tuple[NoteEvent, str, int]] = [(note, "vocals", TRACK_VOCAL) for note in vocal_notes]
    added = 0
    moved = 0
    skipped = 0
    for note in mix_pass.notes:
        if _covered(spans, note.start):
            # 人声轨在这一段有内容，混音里的音多半是伴奏或被压住的重影，丢掉
            skipped += 1
            continue
        duplicate = any(
            other.midi == note.midi and abs(other.start - note.start) <= DUPLICATE_SECONDS
            for other in vocal_notes
        )
        if duplicate:
            skipped += 1
            continue
        if note.track != 0:
            # 混音里的次要轨就是器乐声部（前奏 hook、间奏 solo），原样保留
            kept.append((note, "mix-instrument", TRACK_INSTRUMENT))
            moved += 1
            continue
        if gate and _distance(spans, note.start) > NEAR_VOCAL_SECONDS \
                and not _loud(energy, threshold, note.start):
            # 离人声很远、人声轨也没声音：这是纯器乐段里的主旋律，别写成「人声」
            kept.append((note, "mix-instrument", TRACK_INSTRUMENT))
            moved += 1
            continue
        kept.append((note, "mix", TRACK_VOCAL))
        added += 1
    kept.sort(key=lambda item: (item[0].start, item[0].midi))

    chords = mix_pass.chords or vocal_pass.chords
    key = mix_pass.key or vocal_pass.key
    sections = mix_pass.sections or vocal_pass.sections

    events: list[dict] = []
    for note, source, track in kept:
        events.append({
            "time": round(note.start, 4),
            "values": {"melody": [{"pitch": note.midi,
                                   "end_time": round(note.end, 4),
                                   "track": track}]},
            "merged_from": source,
        })
    for moment, symbol in chords:
        events.append({"time": round(moment, 4), "values": {"chord": symbol}})
    for moment, label in sections:
        events.append({"time": round(moment, 4), "values": {"structure": label}})
    if key:
        events.append({"time": 0.0, "values": {"key": key}})
    events.sort(key=lambda item: item["time"])

    payload = {
        "schema_version": 1,
        "source": "merge(vocals+mix)",
        "events": events,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(output)
    return {
        "vocals_notes": len(vocal_notes),
        "mix_added": added,
        "mix_instrument": moved,
        "mix_skipped": skipped,
        "chords": len(chords),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="合并人声轨与混音的转谱结果")
    parser.add_argument("vocals", type=Path, help="人声轨的 events.json")
    parser.add_argument("mix", type=Path, help="原始混音的 events.json")
    parser.add_argument("output", type=Path)
    parser.add_argument("--vocal-audio", type=Path, default=None,
                        help="分离出的人声轨 wav，用于判断某时刻是否真在唱")
    args = parser.parse_args()
    try:
        stats = merge_events(args.vocals.expanduser().resolve(),
                             args.mix.expanduser().resolve(),
                             args.output.expanduser().resolve(),
                             args.vocal_audio.expanduser().resolve() if args.vocal_audio else None)
        print(json.dumps({"stage": "合并转谱结果", **stats}, ensure_ascii=False), flush=True)
        return 0
    except Exception as exc:
        print(f"合并失败：{exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
