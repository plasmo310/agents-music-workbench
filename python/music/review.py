"""書き出したバッチの点検。似た旋律・ドラムの使い回し・音の谷を知らせる（合否ではなく見直しの手がかり）。"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import numpy as np

import settings
from music import batch, synth
from music.score import role_of

SIMILAR = 0.15  # 旋律の断片がこの割合以上重なる組を知らせる
QUIET_DB, QUIET_SEC = -32, 1.5


def _load(folder: Path) -> list[dict]:
    """Load scored cues of a rendered batch."""
    path = folder / "events.json"
    if not path.is_file():
        return []
    cues = json.loads(path.read_text(encoding="utf-8"))["cues"]
    return [{**c, "key": f"{folder.name}/{c['id']}"} for c in cues if c.get("notes")]


def _roles(cue: dict) -> dict[str, str]:
    return {p["name"]: p.get("role") or role_of(p["name"], "") for p in cue["parts"]}


def melody_shapes(cue: dict) -> tuple[set, set]:
    """Return transposition-free melodic fragments, with and without rhythm."""
    roles = _roles(cue)
    line: dict[float, int] = {}
    for n in cue["notes"]:
        if roles.get(n["part"]) == "lead":
            at = round(n["start"], 2)
            line[at] = max(line.get(at, 0), n["pitch"])
    seq = sorted(line.items())
    steps = [(b[1] - a[1], round(b[0] - a[0], 2)) for a, b in zip(seq, seq[1:])]
    timed = {tuple(steps[i : i + 6]) for i in range(len(steps) - 5)}
    pitch = {tuple(s[0] for s in steps[i : i + 7]) for i in range(len(steps) - 6)}
    # 同じ音の連打だけの断片は、似ている根拠にしない
    return (
        {t for t in timed if sum(abs(s[0]) for s in t) > 6},
        {p for p in pitch if sum(map(abs, p)) > 6},
    )


def similarity(a: tuple[set, set], b: tuple[set, set]) -> float:
    """Share of melodic fragments in common, relative to the shorter melody."""
    return max(
        len(x & y) / max(8, min(len(x), len(y))) for x, y in zip(a, b)
    )


def drum_pattern(cue: dict) -> frozenset:
    """Most frequent one-bar drum pattern."""
    roles = _roles(cue)
    num, den = map(int, cue["meter"].split("/"))
    beats = num * 4 / den
    bars: dict[int, set] = {}
    for n in cue["notes"]:
        if roles.get(n["part"]) == "drum":
            bars.setdefault(int(n["start"] // beats), set()).add(
                (n["part"], round(n["start"] % beats, 2))
            )
    if not bars:
        return frozenset()
    return Counter(frozenset(b) for b in bars.values()).most_common(1)[0][0]


def quiet_spans(path: Path) -> list[float]:
    """Find starts (seconds) of long near-silent spans, ignoring both ends."""
    x, rate = synth.read_wav(path)
    mono = x.mean(axis=1) if x.ndim > 1 else x
    size, hop = int(rate * QUIET_SEC), rate // 2
    found = []
    for at in range(rate, len(mono) - size - rate, hop):
        level = np.sqrt(np.mean(mono[at : at + size] ** 2))
        if 20 * np.log10(max(float(level), 1e-9)) < QUIET_DB:
            found.append(round(at / rate, 1))
    return found


def check(batch_id: str) -> dict[str, list[str]]:
    """Inspect one rendered batch and compare its melodies with the library.

    Raises:
        BatchError: If the batch has no rendered score data.
    """
    folder = batch.batch_dir(batch_id)
    mine = _load(folder)
    if not mine:
        raise batch.BatchError(f"{batch_id} に書き出し済みの音符データがありません")
    others = [
        c
        for f in sorted(settings.LIBRARY.iterdir())
        if f.is_dir() and f != folder
        for c in _load(f)
    ]
    shapes = {c["key"]: melody_shapes(c) for c in mine + others}
    similar = []
    for i, a in enumerate(mine):
        for b in mine[i + 1 :] + others:
            rate = similarity(shapes[a["key"]], shapes[b["key"]])
            if rate >= SIMILAR:
                similar.append((rate, a["key"], b["key"]))
    groups: dict[frozenset, list[str]] = {}
    for c in mine:
        groups.setdefault(drum_pattern(c), []).append(c["id"])
    rows = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    quiet = [(r["id"], quiet_spans(folder / r["path"])) for r in rows]
    return {
        "旋律が近い組": [
            f"{a} と {b}（断片の {rate:.0%} が共通）"
            for rate, a, b in sorted(similar, reverse=True)
        ],
        "同じドラムの型": [
            "・".join(ids) for p, ids in groups.items() if p and len(ids) > 1
        ],
        "長い音の谷": [
            f"{i}: {spans[0]}秒付近から" for i, spans in quiet if spans
        ],
    }


def report(result: dict[str, list[str]]) -> None:
    """Print inspection results."""
    for title, lines in result.items():
        print(f"{title}: {'なし' if not lines else f'{len(lines)}件'}")
        for line in lines:
            print(f"  {line}")
