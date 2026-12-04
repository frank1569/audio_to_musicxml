"""用 Beat This 的连续拍点重建小节。

SheetSage2 负责音高与和弦，Beat This 负责脉冲与重拍。两者结合后，小节线落在
真实的重拍上，不再依赖 SheetSage2 在 ABC 里写出的 ``|`` 与 ``M:``——那套小节
划分是按模型自己累计的时值算出来的，一首歌放下来会整体漂移，中途变拍号也常常
对不齐。

本模块只做时间，不碰记谱：输出的是「第几个十六分音符」这样的绝对网格坐标，
再交给 :mod:`jianpu.musicxml` 写成 MusicXML。
"""

from __future__ import annotations

import json
from bisect import bisect_right
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path
from statistics import median

STEPS_PER_QUARTER = 4  # 网格精度：一个四分音符切 4 份，即十六分音符
MIN_EVENT_STEPS = 1
BAR_BEAT_CANDIDATES = (2, 3, 4, 6, 8)
# 允许写出的时值（单位：十六分音符）。都是能直接写成 <type> 的标准值：
# 16 全音符、12 附点二分、8 二分、6 附点四分、4 四分、3 附点八分、2 八分、1 十六分。
STANDARD_STEPS = (16, 12, 8, 6, 4, 3, 2, 1)

VOICE_VOCAL = "Vocal"
VOICE_INSTRUMENT = "Ins"


class GridUnavailable(RuntimeError):
    """拍点不足或无法构成连续小节，调用方应退回 ABC 谱面。"""


@dataclass
class Bar:
    start: float
    end: float
    start_step: int
    steps: int
    rehearsal: str | None = None

    @property
    def end_step(self) -> int:
        return self.start_step + self.steps

    @property
    def beats(self) -> int:
        return max(1, self.steps // STEPS_PER_QUARTER)


@dataclass
class Event:
    voice: str
    start_step: int
    steps: int
    midi: int
    tie_in: bool = False
    tie_out: bool = False


@dataclass
class Rebuilt:
    bars: list[Bar]
    events: list[Event]
    chords: list[tuple[int, str]] = field(default_factory=list)
    key: str = "C"
    tempo: int = 100
    period: float = 0.0


def _load_events(path: Path):
    raw = json.loads(path.read_text(encoding="utf-8"))
    notes: list[tuple[float, float, int, int]] = []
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
            if end <= start + 0.05:
                continue
            notes.append((start, end, midi, track))
        symbol = _chord_symbol(values.get("chord"))
        if symbol:
            chords.append((start, symbol))
        if not key and values.get("key"):
            key = str(values["key"])
        label = values.get("structure")
        if label and (not sections or sections[-1][1] != str(label)):
            sections.append((start, str(label)))
    return notes, chords, sections, key


def _chord_symbol(raw) -> str | None:
    """把 ``D#:maj/D`` 这种写法转成 ``D#maj/D``，与 ABC 的和弦写法保持一致。"""
    if not raw:
        return None
    text = str(raw).strip()
    if not text or text in {"N", "X", "NC"}:
        return None
    body, _, bass = text.partition("/")
    root, _, quality = body.partition(":")
    if not root or root[0].upper() not in "ABCDEFG":
        return None
    symbol = root + quality.strip()
    if bass and bass[0].upper() in "ABCDEFG":
        symbol += "/" + bass
    return symbol


def _load_beats(path: Path) -> tuple[list[float], list[float]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    beats = sorted(float(value) for value in raw.get("beats_s") or [])
    downbeats = sorted(float(value) for value in raw.get("downbeats_s") or [])
    return beats, downbeats


def _pulse_period(beats: list[float]) -> float:
    gaps = [right - left for left, right in pairwise(beats) if 0.18 <= right - left <= 3.2]
    if len(gaps) < 6:
        raise GridUnavailable("Beat This 的稳定拍点不足")
    # 低音区间的中位数更接近脉冲本身：Beat This 偶尔会把八分细分标成拍点，
    # 这些短间隔集中在偏小的那一端，取前 60% 再取中位数可以避开它们。
    return median(sorted(gaps)[: max(6, round(len(gaps) * 0.6))])


def _pulse_grid(beats: list[float], period: float) -> list[float]:
    """补齐漏检的拍、丢掉重复的拍，得到等间隔的连续网格。"""
    grid = [beats[0]]
    for arrival in beats[1:]:
        gap = arrival - grid[-1]
        if gap < period * 0.45:
            continue
        steps = max(1, round(gap / period))
        previous = grid[-1]
        grid.extend(previous + gap * part / steps for part in range(1, steps))
        grid.append(arrival)
    return grid


def _bar_beats(downbeats: list[float], period: float, fallback: int) -> int:
    gaps = [right - left for left, right in pairwise(downbeats) if 0.2 <= right - left <= 12.0]
    if not gaps:
        return fallback
    estimate = median(gaps) / period
    candidate = min(BAR_BEAT_CANDIDATES, key=lambda value: abs(value - estimate))
    if abs(candidate - estimate) <= max(0.3, 0.08 * candidate):
        return candidate
    return fallback


def _near(values: list[float], target: float, tolerance: float) -> bool:
    if not values:
        return False
    index = bisect_right(values, target)
    for probe in (index - 1, index):
        if 0 <= probe < len(values) and abs(values[probe] - target) <= tolerance:
            return True
    return False


def _downbeat_phase(grid: list[float], downbeats: list[float],
                    bar_beats: int, period: float) -> tuple[int, float]:
    """在所有候选相位里挑与 Beat This 的重拍最吻合的那个。"""
    tolerance = period * 0.3
    best_phase, best_score = 0, -1.0
    for phase in range(min(bar_beats, len(grid))):
        marks = grid[phase::bar_beats]
        hits = sum(1 for mark in marks if _near(downbeats, mark, tolerance))
        score = hits / max(1, len(marks))
        if score > best_score + 1e-9:
            best_phase, best_score = phase, score
    return best_phase, best_score


def _bar_boundaries(grid: list[float], phase: int, bar_beats: int,
                    period: float, audible_end: float) -> list[float]:
    boundaries = [grid[index] for index in range(phase, len(grid), bar_beats)]
    if len(boundaries) < 2:
        raise GridUnavailable("Beat This 无法构成连续小节")
    bar_span = bar_beats * period
    # 结尾处模型常把容器尾部也算进来，去掉完全落在最后一个音之后的空小节。
    while len(boundaries) > 2 and boundaries[-2] >= audible_end:
        boundaries.pop()
    added = 0
    while boundaries[-1] < audible_end - 1e-6 and added < 8:
        boundaries.append(boundaries[-1] + bar_span)
        added += 1
    if len(boundaries) > 2 and boundaries[-1] > audible_end + bar_span:
        boundaries[-1] = max(boundaries[-2] + 1e-3, audible_end)
    if boundaries[-1] <= boundaries[-2]:
        boundaries.pop()
    if len(boundaries) < 2:
        raise GridUnavailable("Beat This 小节数与音频长度不符")
    return boundaries


def _spell(midi: int, fifths: int) -> tuple[str, int, int]:
    names = (
        ("C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B")
        if fifths < 0 else
        ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
    )
    name = names[midi % 12]
    step = name[0]
    alter = 1 if name.endswith("#") else (-1 if name.endswith("b") else 0)
    return step, alter, midi // 12 - 1


def _decompose(steps: int) -> list[int]:
    """把任意长度拆成若干标准时值，拆分处用连音线连接。"""
    pieces: list[int] = []
    remaining = steps
    while remaining > 0:
        for value in STANDARD_STEPS:
            if value <= remaining:
                pieces.append(value)
                remaining -= value
                break
        else:  # pragma: no cover - STANDARD_STEPS 含 1，不会走到这里
            break
    return pieces


def _snap_steps(steps: int, limit: int | None) -> int:
    """把时值吸到最近的标准值。

    按秒换算到十六分网格时，五、七、九这类奇数长度基本都是量化误差的产物；
    直接用它们会写出一堆「四分音符 + 十六分音符」的连音。吸到标准值后谱面干净
    得多，代价是偶尔多出一个短休止。
    """
    steps = max(MIN_EVENT_STEPS, steps)
    if steps in STANDARD_STEPS:
        return steps
    best = min(STANDARD_STEPS, key=lambda value: (abs(value - steps), -value))
    if limit is not None and best > limit:
        allowed = [value for value in STANDARD_STEPS if value <= max(MIN_EVENT_STEPS, limit)]
        best = max(allowed) if allowed else MIN_EVENT_STEPS
    return best


class _Timeline:
    def __init__(self, bars: list[Bar]) -> None:
        self.bars = bars
        self.starts = [bar.start for bar in bars]

    def locate(self, at: float) -> Bar:
        index = bisect_right(self.starts, at) - 1
        return self.bars[max(0, min(len(self.bars) - 1, index))]

    def position(self, at: float) -> int:
        bar = self.locate(at)
        span = bar.end - bar.start
        if span <= 0:
            return bar.start_step
        fraction = (at - bar.start) / span
        offset = round(fraction * bar.steps)
        return bar.start_step + max(0, min(bar.steps - 1, offset))


def rebuild(events_path: Path, beats_path: Path, fallback_bpm: float | None = None) -> Rebuilt:
    """按 Beat This 的网格重排小节。失败时抛 :class:`GridUnavailable`。"""
    notes, chord_points, sections, key = _load_events(events_path)
    beats, downbeats = _load_beats(beats_path)
    if not notes:
        raise GridUnavailable("谱面分析没有输出可用音符")

    period = _pulse_period(beats)
    # Beat This 有时把八分音符当拍点。用谱面自带速度做一次 2:1 校正，
    # 避免整首歌被记成两倍速、一小节拆成两小节。
    if fallback_bpm:
        quarter = 60.0 / fallback_bpm
        if 1.75 <= quarter / period <= 2.25:
            period *= 2
    grid = _pulse_grid(beats, period)
    audible_end = max(end for _, end, _, _ in notes)

    fallback_beats = 4
    beats_per_bar = _bar_beats(downbeats, period, fallback_beats)
    phase, score = _downbeat_phase(grid, downbeats, beats_per_bar, period)
    if score < 0.3:
        # 重拍几乎对不上网格，说明 Beat This 这一轨不可靠，交给 ABC。
        raise GridUnavailable(f"重拍与拍点网格吻合度过低（{score:.2f}）")

    boundaries = _bar_boundaries(grid, phase, beats_per_bar, period, audible_end)
    bars: list[Bar] = []
    step_cursor = 0
    for start, end in pairwise(boundaries):
        span_beats = round((end - start) / period)
        span_beats = max(1, min(beats_per_bar, span_beats))
        steps = span_beats * STEPS_PER_QUARTER
        bars.append(Bar(start=start, end=end, start_step=step_cursor, steps=steps))
        step_cursor += steps

    labels = {start: label for start, label in sections}
    for bar in bars:
        label = labels.get(bar.start)
        if label:
            bar.rehearsal = label
    # 同一段落只标一次
    previous: str | None = None
    for bar in bars:
        if bar.rehearsal and bar.rehearsal == previous:
            bar.rehearsal = None
        elif bar.rehearsal:
            previous = bar.rehearsal

    timeline = _Timeline(bars)
    last_end = bars[-1].end
    tail = min(0.08, period * 0.2)

    # 每个声部先压成单声部：重叠时截断前一个音，同起点只保留先到的那个。
    monophonic: dict[str, list[list[int]]] = {VOICE_VOCAL: [], VOICE_INSTRUMENT: []}
    for start, end, midi, track in sorted(notes, key=lambda item: (item[0], item[2])):
        if start >= last_end:
            continue
        voice = VOICE_VOCAL if track == 0 else VOICE_INSTRUMENT
        begin = timeline.position(min(last_end, start + tail))
        finish = timeline.position(min(last_end - 1e-3, max(start + tail, end))) + 1
        if finish <= begin:
            finish = begin + MIN_EVENT_STEPS
        line = monophonic[voice]
        while line and line[-1][0] >= begin:
            line.pop()
        if line and line[-1][0] + line[-1][1] > begin:
            line[-1][1] = max(MIN_EVENT_STEPS, begin - line[-1][0])
            if line[-1][0] + line[-1][1] > begin:
                line.pop()
        line.append([begin, finish - begin, midi])

    for line in monophonic.values():
        for index, item in enumerate(line):
            limit = line[index + 1][0] - item[0] if index + 1 < len(line) else None
            item[1] = _snap_steps(item[1], limit)

    events: list[Event] = []
    bar_starts = [bar.start_step for bar in bars]
    for voice, line in monophonic.items():
        for start_step, steps, midi in line:
            cursor, remaining, first = start_step, steps, True
            while remaining > 0:
                index = max(0, min(len(bars) - 1,
                                   bisect_right(bar_starts, cursor) - 1))
                bar = bars[index]
                room = bar.end_step - cursor
                if room <= 0:
                    if index + 1 >= len(bars):
                        break
                    cursor = bars[index + 1].start_step
                    continue
                take = min(remaining, room)
                pieces = _decompose(take)
                more = take < remaining
                for piece_index, piece in enumerate(pieces):
                    events.append(Event(
                        voice=voice, start_step=cursor, steps=piece, midi=midi,
                        tie_in=not first or piece_index > 0,
                        tie_out=piece_index < len(pieces) - 1 or more,
                    ))
                    cursor += piece
                first = False
                remaining -= take

    chords = [(timeline.position(at), symbol) for at, symbol in chord_points if at < last_end]
    chords.sort()

    key_text = key or "C:major"
    tonic, _, mode = key_text.partition(":")
    root = tonic.strip() or "C"
    if mode.strip().lower().startswith("min"):
        root += "m"

    # 速度取全程平均：网格在长间隙里是插值出来的，局部周期并不等于真实拍长，
    # 用整体「小节数 / 总时长」反推才和谱面时值自洽。
    span = bars[-1].end - bars[0].start
    quarters = step_cursor / STEPS_PER_QUARTER
    tempo = round(60.0 * quarters / span) if span > 0 and quarters > 0 else round(60.0 / period)

    return Rebuilt(
        bars=bars, events=events, chords=chords, key=root,
        tempo=max(20, min(300, tempo)), period=period,
    )


def midi_to_pitch(midi: int, fifths: int) -> tuple[str, int, int]:
    return _spell(midi, fifths)


def split_duration(steps: int) -> list[int]:
    """把任意时值拆成能直接写成 <type> 的标准时值。"""
    return _decompose(steps)
