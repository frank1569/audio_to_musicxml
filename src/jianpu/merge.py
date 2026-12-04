"""把人声轨与原始混音两次转谱的结果合成一份事件表。

两遍转谱各自只看得到一半事实：

* 人声轨上没有伴奏，被盖住的旋律能露出来，但间奏、前奏里的乐器旋律是空的；
* 原始混音里伴奏齐全，但人声经常被压住、漏音。

所以规则很直接——**旋律以人声轨为准，人声轨没有音的空档才用混音补**。
和弦始终取混音的（伴奏才是和声的来源），调性与段落标记同样取混音。
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

from .beatgrid import _chord_symbol

# 两个音之间小于这个间隔就算「同一个人声片段」，避免换气被当成间奏
GAP_SECONDS = 1.0
# 同一音高、起点相差这么近，视为同一次转谱的重复检出
DUPLICATE_SECONDS = 0.09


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


def merge_events(vocals: Path, mix: Path, output: Path) -> dict[str, int]:
    """合并两遍转谱，写出 ``output``（Schema 与 SheetSage2 的 events.json 兼容）。"""
    vocal_pass = _parse(vocals)
    mix_pass = _parse(mix)
    # 人声轨上只认主旋律轨（track 0）：分离后不会有伴奏声部，
    # 若模型仍写出第二轨，那多半是幻觉，拿来当「有人声」会把间奏吃掉
    vocal_notes = [note for note in vocal_pass.notes if note.track == 0]
    spans = _coverage(vocal_notes, GAP_SECONDS)

    kept: list[tuple[NoteEvent, str]] = [(note, "vocals") for note in vocal_notes]
    added = 0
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
        kept.append((note, "mix"))
        added += 1
    kept.sort(key=lambda item: (item[0].start, item[0].midi))

    chords = mix_pass.chords or vocal_pass.chords
    key = mix_pass.key or vocal_pass.key
    sections = mix_pass.sections or vocal_pass.sections

    events: list[dict] = []
    for note, source in kept:
        events.append({
            "time": round(note.start, 4),
            "values": {"melody": [{"pitch": note.midi,
                                   "end_time": round(note.end, 4),
                                   "track": 0}]},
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
        "mix_skipped": skipped,
        "chords": len(chords),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="合并人声轨与混音的转谱结果")
    parser.add_argument("vocals", type=Path, help="人声轨的 events.json")
    parser.add_argument("mix", type=Path, help="原始混音的 events.json")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        stats = merge_events(args.vocals.expanduser().resolve(),
                             args.mix.expanduser().resolve(),
                             args.output.expanduser().resolve())
        print(json.dumps({"stage": "合并转谱结果", **stats}, ensure_ascii=False), flush=True)
        return 0
    except Exception as exc:
        print(f"合并失败：{exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
