"""短い記譜で書いた曲を Cue に展開する。compose.py からは `from music.notation import song` で使う。

1小節を文字の数で等分して書く。空白は無視、| が小節の区切り、- は伸ばす、. は休む。
読み方の一覧は .agents/skills/compose-music/references/notation.md にある。
"""

from __future__ import annotations

import re

from music import Cue, Note, Scale

KEYS = {"C": 60, "Db": 61, "D": 62, "Eb": 63, "E": 64, "F": 65, "F#": 54, "G": 55, "Ab": 56, "A": 57, "Bb": 58, "B": 59}
MAJOR = [0, 2, 4, 5, 7, 9, 11]
MODE_JA = {"major": "長調", "minor": "短調", "dorian": "ドリアン", "lydian": "リディアン", "mixolydian": "ミクソリディアン",
           "phrygian": "フリジアン", "harmonic_minor": "和声的短音階"}
TONE = re.compile(r"([#b]?)([1-7])([',]*)|(-)|(\.)")
CHORD = re.compile(r"^([b#]?)([1-7])([Mmo]?)([796]?)(s?)$")
# 用途ごとの強さと音量の目安。preset で選ぶ
PRESETS = {"talk": dict(lead=78, comp=54, drum=.78, mix={"Lead": -1.5, "Comp": -9, "Arp": -8, "Counter": -5}),
        "drive": dict(lead=102, comp=74, drum=1.05, mix={"Comp": -7.5, "Arp": -7, "Counter": -5}),
        "op": dict(lead=102, comp=70, drum=1.0, mix={"Comp": -7.5, "Arp": -7, "Counter": -4.5}),
        "ed": dict(lead=86, comp=58, drum=.8, mix={"Comp": -8.5, "Arp": -7.5, "Counter": -4.5}),
        "summary": dict(lead=98, comp=66, drum=.98, mix={"Comp": -8, "Arp": -7.5, "Counter": -4}),
        "short": dict(lead=104, comp=74, drum=1.05, mix={"Comp": -7, "Arp": -7, "Counter": -5})}
LANES = {"K": ("Kick", "kick", 36, .22), "S": ("Snare", "snare", 38, .16), "H": ("Hat", "hat", 42, .09),
         "C": ("Clap", "clap", 39, .16), "R": ("Ride", "ride", 51, .3), "M": ("Rim", "rim", 37, .08), "T": ("Tom", "tom", 45, .25)}
SECTION_KEYS = {"p", "m", "n", "b", "a", "c", "d", "fill", "crash", "v", "lead", "oct", "src", "noct", "counter", "gate"}
SOUND_KEYS = {"lead", "counter", "bass", "arp", "comp", "kick", "snare", "hat"}


def grid(bar: str, melodic: bool):
    """[(開始 0-1, 長さ 0-1, 記号)]"""
    if melodic:
        bar = bar.replace(" ", "")
        toks, at = [], 0
        while at < len(bar):
            m = TONE.match(bar, at)
            if not m:
                raise ValueError(f"旋律が読めない: {bar!r} の {at} 文字目")
            toks.append(m.group(0) if not m.group(2) else (m.group(1), int(m.group(2)), m.group(3)))
            at = m.end()
    else:
        toks = list(bar.replace(" ", ""))
    out = []
    for i, t in enumerate(toks):
        if t == ".":
            out.append(None)
        elif t == "-":
            out.append("hold")
        else:
            out.append(t)
    ev, n = [], len(out)
    for i, t in enumerate(out):
        if t in (None, "hold"):
            continue
        k = i + 1
        while k < n and out[k] == "hold":
            k += 1
        ev.append((i / n, (k - i) / n, t))
    lead_hold = 0
    while lead_hold < n and out[lead_hold] == "hold":
        lead_hold += 1
    return ev, n, lead_hold / n if n else 0


def chord(tok: str, steps):
    m = CHORD.match(tok)
    if not m:
        raise ValueError(f"和音が読めない: {tok!r}")
    acc, deg, qual, ext, sus = m.groups()
    d = int(deg) - 1
    if acc:
        root = MAJOR[d] + (1 if acc == "#" else -1)
        third, fifth, sev = 4, 7, 11 if acc == "b" and d != 6 else 10
    else:
        root = steps[d]
        third, fifth, sev = ((steps[(d + k) % 7] - root) % 12 for k in (2, 4, 6))
    if qual == "M":
        third, fifth, sev = 4, 7, 10
    elif qual == "m":
        third, fifth, sev = 3, 7, 10
    elif qual == "o":
        third, fifth, sev = 3, 6, 9
    if sus:
        third = 5
    tones = [0, third, fifth]
    if ext == "7":
        tones.append(sev)
    elif ext == "9":
        tones.append(14)
    elif ext == "6":
        tones.append(9)
    return root, tones


def song(id, title, bpm, meter, key, mode, form, *, sounds, mood, style, desc, tags=(), swing=0, fx=None, mix=None,
         category=None, preset=None, series="", bl=36, al=60, cl=55, oct=0, loop=True, end=None, gate=.86, **sections):
    """記譜から1曲を組み立てる。

    category を省くと id の最初の _ より前を使う。preset（talk / drive / op / ed / summary / short）を
    省くと category と同じ名前のものを使い、なければ talk になる。form は場面名の並び（例 "A B A2"）で、
    場面は A=dict(p=..., m=...) のように渡す。読めない記譜は ValueError で場所を知らせる。
    """
    cat = category or id.split("_")[0]
    if preset is not None and preset not in PRESETS:
        raise ValueError(f"{id}: 未知の preset {preset}")
    conf = PRESETS[preset or (cat if cat in PRESETS else "talk")]
    missing = set(form.split()) - set(sections)
    if missing:
        raise ValueError(f"{id}: form にある場面が書かれていない {sorted(missing)}")
    if set(sounds) - SOUND_KEYS:
        raise ValueError(f"{id}: 未知の音色指定 {set(sounds) - SOUND_KEYS}")
    num, den = map(int, meter.split("/"))
    bb = num * 4 / den
    tonic = KEYS[key]
    scale = Scale(tonic, mode)
    # 「src」で別の場面を下敷きにし、書いた所だけ変える
    resolved = {}

    def resolve(name):
        if name not in resolved:
            s = sections[name]
            if set(s) - SECTION_KEYS:
                raise ValueError(f"{id}.{name}: 未知の指定 {set(s) - SECTION_KEYS}")
            resolved[name] = {**(resolve(s["src"]) if "src" in s else {}), **s}
        return resolved[name]

    plan = [(n, resolve(n)) for n in form.split()]
    progs, owner = [], []
    for name, s in plan:
        bars = [[chord(c, scale.steps) for c in tok.split("+")] for tok in s["p"].split()]
        progs += bars
        owner.append(len(bars))
    total = len(progs)
    length = total * bb
    notes = []

    def warp(t):
        if not swing:
            return t
        b = int(t + 1e-9)
        f = t - b
        return b + (f * (.5 + swing) / .5 if f <= .5 else .5 + swing + (f - .5) * (.5 - swing) / .5)

    def add(part, start, dur, pitch, vel, voice, pan=0., glide=0.):
        s, e = warp(start), warp(start + dur)
        s = max(0, s)
        e = min(e, length)
        if e - s > .01:
            notes.append(Note(part, round(s, 5), round(e - s, 5), int(pitch), max(1, min(127, round(vel))), voice, pan, glide))

    def at(bar, frac):
        cs = progs[bar % total]
        return cs[min(len(cs) - 1, int(frac * len(cs) + 1e-6))]

    def place(pc, lo):
        return lo + (pc - lo) % 12

    def melody(text, part, voice, pos0, nbars, vel, octave, pan, g):
        bars = text.split("|")
        if len(bars) != nbars:
            raise ValueError(f"{id}.{name}.{part}: {len(bars)}小節（和音は{nbars}小節）")
        last = None
        for i, bar in enumerate(bars):
            ev, n, hold = grid(bar, True)
            if n == 0 or (bb * 24 / n) % 1 > 1e-6:
                raise ValueError(f"{id}.{name}.{part} {i + 1}小節目: 格子が {n} 個で割り切れない: {bar}")
            if hold and last:
                last[1] += hold * bb
            for s, d, (acc, deg, marks) in ev:
                up = marks.count("'") - marks.count(",") + octave
                # b は長音階の度数から半音下（短調でも b7 = 短7度）、# は今の音階の度数から半音上（短調の #7 = 導音）
                p = tonic + MAJOR[deg - 1] - 1 + 12 * up if acc == "b" else scale.note(deg - 1, up) + (acc == "#")
                last = [pos0 + (i + s) * bb, d * bb, p]
                found.append((part, last, voice, vel + (7 if abs(s * bb % 1) < 1e-6 else 0) - (4 if d * bb < .3 else 0), pan, g))

    found = []
    bar0 = 0
    for idx, (name, s) in enumerate(plan):
        nb = owner[idx]
        pos0 = bar0 * bb
        v = s.get("v", 1)
        lead = s.get("lead", sounds.get("lead", "pulse"))
        o = oct + s.get("oct", 0)
        g = s.get("gate", gate)
        if s.get("m"):
            melody(s["m"], "Lead", lead, pos0, nb, conf["lead"] * v, o, .06, g)
        if s.get("n"):
            melody(s["n"], "Counter", s.get("counter", sounds.get("counter", "pulse12")), pos0, nb, conf["lead"] * .82 * v, oct + s.get("noct", 0), -.3, g)
        for i in range(nb):
            bar = bar0 + i
            pos = bar * bb
            final = i == nb - 1
            fill = s.get("fill") if final else None
            for field, part, voice, pan in (("b", "Bass", sounds.get("bass", "triangle"), 0), ("a", "Arp", sounds.get("arp", "pulse12"), .32),
                                            ("c", "Comp", sounds.get("comp", "square"), -.22)):
                if not s.get(field):
                    continue
                pats = s[field].split("|")
                ev, n, _ = grid(pats[i % len(pats)], False)
                for off, dur, ch in ev:
                    root, tones = at(bar, off)
                    here, d = pos + off * bb, dur * bb
                    acc = 6 if abs(off * bb % 1) < 1e-6 else 0
                    if field == "b":
                        r = place((tonic + root) % 12, bl)
                        if ch in "nu":
                            nx = at(bar + 1, 0)[0] if off + dur > 1 - 1e-6 else at(bar, off + dur)[0]
                            p = place((tonic + nx) % 12, bl + 1) + (-1 if ch == "n" else 1)
                        elif ch == "p":
                            p = place(tonic % 12, bl)
                        else:
                            sev = tones[3] if len(tones) > 3 and tones[3] in (9, 10, 11) else 10
                            p = r + {"r": 0, "3": tones[1], "5": tones[2], "7": sev, "6": 9, "8": 12, "l": tones[2] - 12, "2": 2}[ch]
                        add(part, here, d * .92, p, (88 + acc) * v, voice, pan)
                    elif field == "a":
                        r = place((tonic + root) % 12, al)
                        iv = {"1": 0, "2": tones[1], "3": tones[2], "4": tones[3] if len(tones) > 3 else 12, "5": tones[1] + 12,
                              "6": tones[2] + 12, "8": 12, "0": tones[2] - 12}[ch]
                        add(part, here, d * .8, r + iv, (conf["comp"] + acc) * v, voice, pan if int(off * n) % 2 else -pan * .4)
                    else:
                        for t in sorted({place((tonic + root + t) % 12, cl) for t in tones}):
                            add(part, here, d * .86, t, (conf["comp"] - 4 + (12 if ch == "C" else 0)) * v, voice, pan)
            if s.get("d"):
                kit = s["d"]
                cut = {"roll": 1, "tom": 2, "stop": 1, "build": bb, "half": bb / 2}.get(fill, 0)
                for lane, pat in kit.items():
                    part, voice, pitch, dur = LANES[lane]
                    voice = {"K": sounds.get("kick", voice), "S": sounds.get("snare", voice), "H": sounds.get("hat", voice)}.get(lane, voice)
                    pats = pat.split("|")
                    ev, n, _ = grid(pats[i % len(pats)], False)
                    for off, _, ch in ev:
                        if off * bb >= bb - cut - 1e-6 and not (lane == "K" and fill in ("roll", "tom")):
                            continue
                        vel = {"x": 100, "o": 58, "O": 84}[ch] * conf["drum"] * v
                        if ch == "O":
                            add("OpenHat", pos + off * bb, .42, 46, vel, "ohat", .2)
                        else:
                            add(part, pos + off * bb, dur, pitch, vel, voice, {"H": .2, "R": .28, "M": -.25}.get(lane, 0))
                level = conf["drum"] * v
                if fill == "roll":
                    for k in range(4):
                        add("Snare", pos + bb - 1 + k / 4, .14, 38, (58 + 13 * k) * level, sounds.get("snare", "snare"))
                elif fill == "tom":
                    for k, p in enumerate((52, 52, 49, 49, 45, 45, 41, 41)):
                        add("Tom", pos + bb - 2 + k / 4, .24, p, (74 + 4 * k) * level, "tom", .3 - k * .08)
                elif fill == "half":
                    n8 = int(bb)
                    for k in range(n8):
                        add("Snare", pos + bb / 2 + k / 2, .15, 38, (60 + 40 * k / n8) * level, sounds.get("snare", "snare"))
                elif fill == "build":
                    steps16 = int(bb * 4)
                    for k in range(steps16):
                        add("Snare", pos + k / 4, .13, 38, (44 + 60 * k / steps16) * level, sounds.get("snare", "snare"))
            if i == 0 and s.get("crash"):
                add("Crash", pos, 2.6 * bpm / 60 * .8, 49, 92 * conf["drum"] * v, "crash", -.15)
        bar0 += nb
    for part, (st, d, p), voice, vel, pan, g in found:
        add(part, st, d * (g if d < 2 else .95), p, vel, voice, pan)
    if end:  # 一度きりの曲の締め。最後の和音を伸ばして終わる
        root, tones = chord(end, scale.steps)
        close_at, length = length, length + bb * 1.5
        for t in sorted({place((tonic + root + t) % 12, cl) for t in tones}):
            add("Comp", close_at, bb * 1.2, t, conf["comp"] + 10, sounds.get("comp", "square"), -.2)
        add("Lead", close_at, bb * 1.2, place((tonic + root) % 12, tonic + 12 * oct + 7), conf["lead"], sounds.get("lead", "pulse"), .06)
        add("Bass", close_at, bb * 1.2, place((tonic + root) % 12, bl), 94, sounds.get("bass", "triangle"))
        add("Kick", close_at, .25, 36, 104, sounds.get("kick", "kick"))
        add("Crash", close_at, bb * 1.45, 49, 90, "crash")
    parts = {n.part for n in notes}
    levels = {**conf["mix"], "OpenHat": -15, "Hat": -15, **(mix or {})}
    fx = {k: {**o, "parts": [q for q in o["parts"] if q in parts]} for k, o in (fx or {}).items()}
    return Cue(id=id, title=title, category=cat, series=series, notes=notes, bpm=bpm, meter=meter, length=length, loop=loop, mood=mood, style=style,
               description=desc, tags=[MODE_JA[mode], *tags], mix={k: x for k, x in levels.items() if k in parts},
               roles={"Comp": "pad"} if "Comp" in parts else {}, fx=fx)
