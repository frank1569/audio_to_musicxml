"""把 SheetSage2 生成的 ABC 乐谱转换为 MusicXML。

支持双声部、调号、拍号、速度、连音、和弦标记与整小节休止。
"""

from __future__ import annotations

import argparse
import re
import sys
import xml.etree.ElementTree as ET
from bisect import bisect_right
from dataclasses import dataclass, field
from pathlib import Path

DURATION_TYPES = {
    1: ("16th", 0), 2: ("eighth", 0), 3: ("eighth", 1),
    4: ("quarter", 0), 6: ("quarter", 1), 8: ("half", 0),
    12: ("half", 1), 16: ("whole", 0),
}

CHORD_KINDS = {
    "": "major", "m": "minor", "min": "minor", "-": "minor",
    "maj": "major", "M": "major", "7": "dominant", "dom7": "dominant",
    "m7": "minor-seventh", "min7": "minor-seventh",
    "maj7": "major-seventh", "M7": "major-seventh",
    "6": "major-sixth", "maj6": "major-sixth", "m6": "minor-sixth",
    "dim": "diminished", "aug": "augmented",
    "sus4": "suspended-fourth", "sus2": "suspended-second",
    "9": "dominant-ninth", "maj9": "major-ninth", "m9": "minor-ninth",
}

MAJOR_FIFTHS = {
    "C": 0, "G": 1, "D": 2, "A": 3, "E": 4, "B": 5, "F#": 6, "C#": 7,
    "F": -1, "Bb": -2, "Eb": -3, "Ab": -4, "Db": -5, "Gb": -6, "Cb": -7,
}
MINOR_FIFTHS = {
    "Am": 0, "Em": 1, "Bm": 2, "F#m": 3, "C#m": 4, "G#m": 5,
    "D#m": 6, "A#m": 7, "Dm": -1, "Gm": -2, "Cm": -3, "Fm": -4,
    "Bbm": -5, "Ebm": -6, "Abm": -7,
}
SHARP_ORDER = "FCGDAEB"
FLAT_ORDER = "BEADGCF"

CHORD_RE = re.compile(r"^([A-G])([#b]?)(.*?)(?:/([A-G][#b]?|\d))?$")
TOKEN_RE = re.compile(
    r'(?P<chord>"[^"]*")'
    r"|(?P<rest>[Zz]\d*)"
    r"|(?P<note>(?P<acc>[\^_=]?)(?P<letter>[A-Ga-g])(?P<oct>[',]*)(?P<num>\d*)(?P<tie>-?))"
)


@dataclass
class Note:
    pitch: str | None
    alter: int
    octave: int
    duration: int
    tie_next: bool = False
    tie_stop: bool = False
    full_measure_rest: bool = False


@dataclass
class Measure:
    events: list[Note] = field(default_factory=list)
    # 和弦标记：(相对小节起点的时值偏移, 和弦符号)。偏移量单位与 note.duration 相同。
    chords: list[tuple[int, str]] = field(default_factory=list)
    time_beats: int = 4
    time_type: int = 4
    rehearsal: str | None = None


def key_fifths(key: str) -> int:
    key = key.strip()
    if key in MINOR_FIFTHS:
        return MINOR_FIFTHS[key]
    if key in MAJOR_FIFTHS:
        return MAJOR_FIFTHS[key]
    if key.endswith("min"):
        return MINOR_FIFTHS.get(key[:-3], 0)
    if key.endswith("m"):
        return MINOR_FIFTHS.get(key, 0)
    return 0


def parse_chord(symbol: str) -> tuple[str, int, str, str | None]:
    match = CHORD_RE.match(symbol.strip())
    if not match:
        return "C", 0, "major", None
    root, accidental, suffix, bass = match.groups()
    alter = 1 if accidental == "#" else (-1 if accidental == "b" else 0)
    kind = CHORD_KINDS.get(suffix.lower() if suffix.lower() in CHORD_KINDS else suffix, "major")
    bass_step = bass[0] if bass and bass[0] in "ABCDEFG" else None
    return root, alter, kind, bass_step


def parse_note(token: str, fifths: int) -> Note:
    match = TOKEN_RE.match(token)
    if not match or match.group("letter") is None:
        raise ValueError(f"无法解析音符：{token!r}")
    letter = match.group("letter").upper()
    accidental = match.group("acc")
    octaves = match.group("oct") or ""
    duration = int(match.group("num") or 1)

    if accidental == "^":
        alter = 1
    elif accidental == "_":
        alter = -1
    elif accidental == "=":
        alter = 0
    elif fifths > 0 and letter in SHARP_ORDER[:fifths]:
        alter = 1
    elif fifths < 0 and letter in FLAT_ORDER[:-fifths]:
        alter = -1
    else:
        alter = 0

    octave = 5 if match.group("letter").islower() else 4
    octave += octaves.count("'") - octaves.count(",")
    return Note(letter, alter, octave, duration, tie_next=bool(match.group("tie")))


def parse_abc(path: Path) -> tuple[dict[str, list[Measure]], dict[str, str], int, int, int]:
    """解析 ABC，返回 voices、声部名、调号、速度，以及 L: 的单位分母。

    单位分母（unit_denom）决定一个记谱单位等于多少分音符：L:1/16 → 16，
    L:1/32 → 32。模型输出的 L: 并不固定（实测既有 1/16 也有 1/32），
    忽略它会让整首谱子的时值翻倍。
    """
    voices: dict[str, list[Measure]] = {}
    names: dict[str, str] = {}
    current: str | None = None
    beats, beat_type = 4, 4
    fifths, tempo = 1, 105
    unit_denom = 16
    section: str | None = None

    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("%"):
            section = line.lstrip("% ").strip()
            continue
        if line.startswith("V:"):
            parts = line[2:].strip().split()
            current = parts[0]
            if current not in voices:
                voices[current] = []
                name = re.search(r'name="([^"]+)"', line)
                short = re.search(r'snm="([^"]+)"', line)
                names[current] = name.group(1) if name else current
                names[current + "_snm"] = short.group(1) if short else current
            continue
        if line.startswith("L:"):
            match = re.search(r"(\d+)\s*$", line[2:].strip())
            if match and int(match.group(1)) > 0:
                unit_denom = int(match.group(1))
            continue
        if line.startswith("M:"):
            beats, beat_type = (int(part) for part in line[2:].strip().split("/"))
            continue
        if line.startswith("K:"):
            fifths = key_fifths(line[2:])
            continue
        if line.startswith("Q:"):
            match = re.search(r"=\s*(\d+)", line)
            if match:
                tempo = int(match.group(1))
            continue
        if line.startswith(("X:", "T:")) or current is None:
            continue

        for segment in line.split("|"):
            segment = segment.strip()
            tokens = [match.group(0) for match in TOKEN_RE.finditer(segment)]
            if not tokens:
                continue
            if len(tokens) == 1 and tokens[0].startswith("Z"):
                for _ in range(int(tokens[0][1:] or 1)):
                    voices[current].append(Measure(
                        events=[Note(None, 0, 0, 0, full_measure_rest=True)],
                        time_beats=beats, time_type=beat_type,
                    ))
                continue
            measure = Measure(time_beats=beats, time_type=beat_type, rehearsal=section)
            section = None
            for token in tokens:
                if token.startswith('"'):
                    measure.chords.append((0, token[1:-1]))
                elif token.startswith("Z"):
                    measure.events.extend(
                        Note(None, 0, 0, 0, full_measure_rest=True)
                        for _ in range(int(token[1:] or 1))
                    )
                elif token.startswith("z"):
                    measure.events.append(Note(None, 0, 0, int(token[1:] or 1)))
                else:
                    measure.events.append(parse_note(token, fifths))
            if measure.events:
                voices[current].append(measure)

    for measures in voices.values():
        pending: set[str] = set()
        for measure in measures:
            for event in measure.events:
                key = f"{event.pitch}{event.alter}{event.octave}" if event.pitch else None
                if key and key in pending:
                    event.tie_stop = True
                    pending.discard(key)
                if event.tie_next and key:
                    pending.add(key)
                elif event.tie_next:
                    event.tie_next = False
    return voices, names, fifths, tempo, unit_denom


def _write_type(note_el: ET.Element, duration: int, unit_denom: int) -> None:
    """写出 <type> 与附点。<type> 以十六分音符为基准，需要按 L: 归一化。"""
    sixteenths = duration * 16 // unit_denom if unit_denom else duration
    note_type, dots = DURATION_TYPES.get(sixteenths, ("quarter", 0))
    ET.SubElement(note_el, "type").text = note_type
    for _ in range(dots):
        ET.SubElement(note_el, "dot")


def _write_harmony(measure: ET.Element, symbol: str) -> None:
    root, alter, kind, bass = parse_chord(symbol)
    direction = ET.SubElement(measure, "direction", placement="above")
    harmony = ET.SubElement(ET.SubElement(direction, "direction-type"), "harmony")
    root_node = ET.SubElement(harmony, "root")
    ET.SubElement(root_node, "root-step").text = root
    if alter:
        ET.SubElement(root_node, "root-alter").text = str(alter)
    ET.SubElement(harmony, "kind", text=symbol).text = kind
    if bass:
        bass_node = ET.SubElement(harmony, "bass")
        ET.SubElement(bass_node, "bass-step").text = bass[0]
        if len(bass) > 1 and bass[1] == "#":
            ET.SubElement(bass_node, "bass-alter").text = "1"
        elif len(bass) > 1 and bass[1] == "b":
            ET.SubElement(bass_node, "bass-alter").text = "-1"


def build(voices: dict[str, list[Measure]], names: dict[str, str],
          fifths: int, tempo: int, title: str, unit_denom: int = 16) -> ET.Element:
    # 每四分音符的 divisions 数：L:1/16 → 4，L:1/32 → 8，L:1/8 → 2。
    # 这样 ABC 里的时值数字可以直接当 MusicXML 的 duration 用。
    divisions = max(1, unit_denom // 4)
    score = ET.Element("score-partwise", version="4.0")
    work = ET.SubElement(score, "work")
    ET.SubElement(work, "work-title").text = title
    ident = ET.SubElement(score, "identification")
    ET.SubElement(ident, "creator", type="composer").text = "AI transcription"
    scale = ET.SubElement(ET.SubElement(score, "defaults"), "scaling")
    ET.SubElement(scale, "millimeters").text = "7"
    ET.SubElement(scale, "tenths").text = "40"

    order = [name for name in ("Vocal", "Ins") if name in voices]
    order += [name for name in voices if name not in order]
    part_list = ET.SubElement(score, "part-list")
    for index, voice in enumerate(order, 1):
        part = ET.SubElement(part_list, "score-part", id=f"P{index}")
        ET.SubElement(part, "part-name").text = names.get(voice, voice)
        ET.SubElement(part, "part-abbreviation").text = names.get(voice + "_snm", voice)

    counts = {
        voice: sum(1 for m in measures for e in m.events if e.pitch is not None)
        for voice, measures in voices.items()
    }
    chord_target = (
        max(counts, key=counts.get) if any(counts.values())
        else ("Ins" if "Ins" in voices else order[0])
    )
    total_measures = max((len(items) for items in voices.values()), default=0)

    for index, voice in enumerate(order, 1):
        part = ET.SubElement(score, "part", id=f"P{index}")
        measures = voices[voice]
        for measure_index in range(total_measures):
            measure = measures[measure_index] if measure_index < len(measures) else Measure(
                events=[Note(None, 0, 0, 0, full_measure_rest=True)]
            )
            node = ET.SubElement(part, "measure", number=str(measure_index + 1))
            previous = measures[measure_index - 1] if 0 < measure_index < len(measures) else None
            needs_attributes = measure_index == 0 or (
                previous is not None and (
                    measure.time_beats != previous.time_beats
                    or measure.time_type != previous.time_type
                )
            )
            if needs_attributes:
                attrs = ET.SubElement(node, "attributes")
                if measure_index == 0:
                    ET.SubElement(attrs, "divisions").text = str(divisions)
                    key = ET.SubElement(attrs, "key")
                    ET.SubElement(key, "fifths").text = str(fifths)
                    clef = ET.SubElement(attrs, "clef")
                    ET.SubElement(clef, "sign").text = "G"
                    ET.SubElement(clef, "line").text = "2"
                time = ET.SubElement(attrs, "time")
                ET.SubElement(time, "beats").text = str(measure.time_beats)
                ET.SubElement(time, "beat-type").text = str(measure.time_type)

            if measure_index == 0:
                direction = ET.SubElement(node, "direction", placement="above")
                metronome = ET.SubElement(ET.SubElement(direction, "direction-type"), "metronome")
                ET.SubElement(metronome, "beat-unit").text = "quarter"
                ET.SubElement(metronome, "per-minute").text = str(tempo)
            if measure.rehearsal:
                direction = ET.SubElement(node, "direction", placement="above")
                ET.SubElement(ET.SubElement(direction, "direction-type"), "rehearsal").text = measure.rehearsal

            if voice == chord_target:
                chords = list(measure.chords)
                if not chords:
                    # 兼容 ABC：和弦标记写在 Vocal 声部，当主旋律声部不是 Vocal
                    # （例如纯伴奏曲）时仍沿用同一小节的和弦。
                    vocal_measures = voices.get("Vocal", [])
                    if measure_index < len(vocal_measures):
                        chords = list(vocal_measures[measure_index].chords)
                pending = sorted(chords)
            else:
                pending = []
            target = measure.time_beats * unit_denom // max(1, measure.time_type)
            cursor = 0
            chord_index = 0

            for event in measure.events:
                while chord_index < len(pending) and pending[chord_index][0] <= cursor:
                    _write_harmony(node, pending[chord_index][1])
                    chord_index += 1
                note = ET.SubElement(node, "note")
                if event.pitch is None:
                    ET.SubElement(note, "rest", {"measure": "yes"} if event.full_measure_rest else {})
                    if event.full_measure_rest:
                        ET.SubElement(note, "duration").text = str(
                            measure.time_beats * unit_denom // max(1, measure.time_type)
                        )
                        cursor += target
                        continue
                else:
                    pitch = ET.SubElement(note, "pitch")
                    ET.SubElement(pitch, "step").text = event.pitch
                    if event.alter:
                        ET.SubElement(pitch, "alter").text = str(event.alter)
                    ET.SubElement(pitch, "octave").text = str(event.octave)
                ET.SubElement(note, "duration").text = str(event.duration)
                if event.tie_stop:
                    ET.SubElement(note, "tie", type="stop")
                if event.tie_next:
                    ET.SubElement(note, "tie", type="start")
                # DURATION_TYPES 以十六分音符为单位，先按 L: 归一化再查表
                _write_type(note, event.duration, unit_denom)
                if event.tie_stop or event.tie_next:
                    notations = ET.SubElement(note, "notations")
                    if event.tie_stop:
                        ET.SubElement(notations, "tied", type="stop")
                    if event.tie_next:
                        ET.SubElement(notations, "tied", type="start")
                cursor += event.duration

            while chord_index < len(pending):
                _write_harmony(node, pending[chord_index][1])
                chord_index += 1

            # 模型偶尔会写出没填满的小节（弱起、气口处）。补一个尾部休止，
            # 否则该小节的音值短于拍号，导入后小节线会错位。
            filled = sum(target if event.full_measure_rest else event.duration
                         for event in measure.events)
            if filled < target:
                note = ET.SubElement(node, "note")
                if filled == 0:
                    ET.SubElement(note, "rest", {"measure": "yes"})
                else:
                    ET.SubElement(note, "rest")
                ET.SubElement(note, "duration").text = str(target - filled)
                _write_type(note, target - filled, unit_denom)
    return score



AUTO = "自动"

VOICE_NAMES = {
    "Vocal": ("Vocal Melody", "Vocal"),
    "Ins": ("Ins Melody", "Inst."),
}


def from_beatgrid(events: Path, beats: Path,
                  fallback_bpm: float | None,
                  merge_repeats: bool = False) -> tuple[dict[str, list[Measure]], dict[str, str], int, int, int]:
    """按 Beat This 的拍点网格重建小节，返回与 parse_abc 相同的结构。"""
    from .beatgrid import (STEPS_PER_QUARTER, rebuild, midi_to_pitch,
                           split_duration)

    rebuilt = rebuild(events, beats, fallback_bpm, merge_repeats)
    fifths = key_fifths(rebuilt.key)
    unit_denom = 16
    starts = [bar.start_step for bar in rebuilt.bars]

    def bar_index(step: int) -> int:
        index = bisect_right(starts, step) - 1
        return max(0, min(len(rebuilt.bars) - 1, index))

    buckets: dict[str, list[list]] = {}
    for event in rebuilt.events:
        buckets.setdefault(event.voice, [[] for _ in rebuilt.bars])[bar_index(event.start_step)].append(event)

    voices: dict[str, list[Measure]] = {}
    names: dict[str, str] = {}
    for voice in ("Vocal", "Ins"):
        if voice not in buckets:
            continue
        long_name, short_name = VOICE_NAMES[voice]
        names[voice] = long_name
        names[voice + "_snm"] = short_name
        measures: list[Measure] = []
        for bar, items in zip(rebuilt.bars, buckets[voice]):
            measure = Measure(time_beats=bar.beats, time_type=4, rehearsal=bar.rehearsal)
            cursor = bar.start_step
            for event in sorted(items, key=lambda item: item.start_step):
                if event.start_step > cursor:
                    for piece in split_duration(event.start_step - cursor):
                        measure.events.append(Note(None, 0, 0, piece))
                step, alter, octave = midi_to_pitch(event.midi, fifths)
                measure.events.append(Note(
                    step, alter, octave, event.steps,
                    tie_next=event.tie_out, tie_stop=event.tie_in,
                ))
                cursor = event.start_step + event.steps
            if cursor < bar.end_step:
                for piece in split_duration(bar.end_step - cursor):
                    measure.events.append(Note(None, 0, 0, piece))
            measures.append(measure)
        voices[voice] = measures

    counts = {voice: sum(1 for m in ms for e in m.events if e.pitch) for voice, ms in voices.items()}
    target = max(counts, key=counts.get) if any(counts.values()) else next(iter(voices), None)
    if target:
        for step, symbol in rebuilt.chords:
            index = bar_index(step)
            offset = step - rebuilt.bars[index].start_step
            # 紧贴小节线右侧的和弦其实是下一小节的重拍和弦，挪过去更符合记谱习惯
            if offset >= rebuilt.bars[index].steps - 1 and index + 1 < len(rebuilt.bars):
                index += 1
                offset = 0
            voices[target][index].chords.append((offset, symbol))
        for measures in voices.values():
            for measure in measures:
                measure.chords.sort()
    return voices, names, fifths, rebuilt.tempo, unit_denom


def convert(abc: Path, output: Path, title: str,
            bpm: float | None = None, meter: str | None = None,
            events: Path | None = None, beats: Path | None = None,
            merge_repeats: bool = False) -> None:
    """bpm / meter 为 None 或 "自动" 时沿用谱面自带的速度与拍号。

    给了 events / beats 时优先按 Beat This 的拍点网格重建小节；网格不可用
    （拍点太少、重拍对不上）时自动退回 ABC 自带的小节划分。

    注意：手动指定 meter 只会改写每小节的 <time> 标记，不会重新切分音值，
    选成与实际音值不符的拍号会让小节超长。
    """
    voices, names, fifths, tempo, unit_denom = parse_abc(abc)
    if events and beats:
        try:
            voices, names, fifths, tempo, unit_denom = from_beatgrid(
                events, beats, tempo, merge_repeats)
        except Exception as exc:  # noqa: BLE001 - 任何异常都退回 ABC，不影响导出
            print(f"拍点网格不可用，改用谱面自带小节：{exc}", file=sys.stderr, flush=True)
    if bpm:
        tempo = round(bpm)
    if meter and meter != AUTO:
        beats_per_bar, beat_type = (int(part) for part in meter.split("/"))
        for measures in voices.values():
            for measure in measures:
                measure.time_beats = beats_per_bar
                measure.time_type = beat_type
    score = build(voices, names, fifths, tempo, title, unit_denom)
    output.parent.mkdir(parents=True, exist_ok=True)
    xml = ET.tostring(score, encoding="utf-8", xml_declaration=True)
    doctype = (
        b'<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" '
        b'"http://www.musicxml.org/dtds/partwise.dtd">\n'
    )
    head, body = xml.split(b"?>", 1)
    output.write_bytes(head + b"?>\n" + doctype + body.lstrip())


def main() -> int:
    parser = argparse.ArgumentParser(description="ABC 转 MusicXML")
    parser.add_argument("abc", type=Path)
    parser.add_argument("-o", "--output", type=Path, required=True)
    parser.add_argument("--title", default="")
    parser.add_argument("--bpm", type=float)
    parser.add_argument("--meter", choices=("2/4", "3/4", "4/4", "6/8", AUTO))
    parser.add_argument("--events", type=Path, help="sheetsage2/events.json，配合 --beats 重建小节")
    parser.add_argument("--beats", type=Path, help="beat_this/beat_this.json")
    parser.add_argument("--merge-repeats", action="store_true",
                        help="把首尾相接的连续同音并成长音（念唱段谱面更简洁）")
    args = parser.parse_args()
    try:
        title = args.title or args.abc.stem
        convert(args.abc.expanduser().resolve(), args.output.expanduser().resolve(),
                title, args.bpm, args.meter,
                events=args.events.expanduser().resolve() if args.events else None,
                beats=args.beats.expanduser().resolve() if args.beats else None,
                merge_repeats=args.merge_repeats)
        print(f"已导出：{args.output}")
        return 0
    except Exception as exc:
        print(f"导出失败：{exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
