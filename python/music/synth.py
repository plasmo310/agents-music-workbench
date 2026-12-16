"""試聴用プレビューの簡易シンセ（numpy）。

HTMLで聴き比べるためのWAVを作る。音色は近似で、REAPER版では音源プロファイルが改めて音作りをする。
ループ曲は曲末尾からはみ出た音と短いディレイを先頭へ回り込ませ、継ぎ目なく繰り返せるようにする。
"""

from __future__ import annotations

import hashlib
import math
import wave
import zlib
from pathlib import Path

import numpy as np

from music.score import Cue, Note

SR = 32000
LOOP_RMS, ONESHOT_RMS, PEAK_LIMIT = 0.11, 0.18, 0.83

# 音色ごとの出力差をおおまかに揃える係数
VOICE_LEVEL = {
    "pulse": 0.55,
    "pulse12": 0.55,
    "square": 0.45,
    "saw": 0.42,
    "brass": 0.42,
    "triangle": 0.9,
    "bass": 0.95,
    "softchip": 0.8,
    "fm": 0.8,
    "ep": 0.8,
    "piano": 1.2,
    "bell": 0.9,
    "chipbell": 0.9,
    "glass": 0.9,
    "vibes": 0.9,
    "metal": 0.8,
    "ring": 0.8,
    "marimba": 1.0,
    "pluck": 1.0,
    "chippluck": 1.0,
    "guitar": 1.0,
    "clav": 0.9,
    "wood": 1.1,
    "flute": 0.8,
    "chipflute": 0.8,
    "organ": 0.6,
    "pad": 0.6,
    "strings": 0.6,
    "chirp": 0.9,
    "boing": 0.9,
    "bubble": 0.9,
    "kick": 1.2,
    "tom": 1.0,
    "snare": 0.9,
    "clap": 0.9,
    "hat": 0.7,
    "noise": 0.7,
    "pwm": 0.5,
    "gbwave": 0.6,
    "supersaw": 0.5,
    "fmbass": 0.85,
    "fmbrass": 0.6,
    "fmlead": 0.6,
    "chipkick": 1.3,
    "ohat": 0.6,
    "crash": 0.8,
    "ride": 0.6,
    "rim": 0.9,
}

# ゲームボーイの波形メモリ風。32段 × 4bit の階段波で、三角波より少しざらつく
GB_WAVE = np.array(
    [8, 10, 12, 13, 14, 15, 15, 14, 12, 11, 11, 12, 13, 13, 11, 9]
    + [7, 5, 3, 2, 1, 0, 0, 1, 3, 4, 4, 3, 2, 2, 4, 6],
    np.float64,
)
GB_WAVE = (GB_WAVE - GB_WAVE.mean()) / 7.5


def _phase(f: float, t: np.ndarray, d: float, glide: float) -> np.ndarray:
    if not glide:
        return 2 * np.pi * f * t
    k = glide / 12 / max(d, 1e-6)  # 1秒あたりのオクターブ変化
    return 2 * np.pi * f * np.expm1(k * math.log(2) * t) / (k * math.log(2))


def voice_wave(
    n: Note,
    d: float,
    rng: np.random.Generator,
    vibrato: dict | None = None,
) -> np.ndarray:
    """Synthesize one preview voice waveform.

    Args:
        n: Note that supplies pitch, voice, and glide.
        d: Rendered duration in seconds.
        rng: Random generator for noise-based voices.
        vibrato: Optional ``depth`` (semitones), ``rate`` (Hz) and ``delay`` (s).

    Returns:
        np.ndarray: Mono float32 waveform.
    """
    v = n.voice
    t = np.arange(max(2, round(d * SR))) / SR
    f = 440 * 2 ** ((n.pitch - 69) / 12)
    glide = n.glide or {"chirp": 7, "boing": -9, "bubble": -14}.get(v, 0)
    ph = _phase(f, t, d, glide)
    if vibrato:
        rate = vibrato.get("rate", 5.5)
        depth = vibrato.get("depth", 0.2) * math.log(2) / 12
        since = np.maximum(0, t - vibrato.get("delay", 0.18))
        # 音の頭は揺らさず、伸ばした所だけ少しずつ揺れを深くする
        swell = np.minimum(1, since / 0.15)
        ph = ph + f / rate * depth * swell * (1 - np.cos(2 * np.pi * rate * since))
    nyq = SR / 2
    if v in ("pulse", "pulse12", "square"):
        duty = {"pulse": 0.25, "pulse12": 0.125, "square": 0.5}[v]
        y = sum(
            np.sin(ph * k) * np.sin(np.pi * k * duty) / k
            for k in range(1, max(2, min(24, int(nyq / f))))
        )
    elif v in ("saw", "brass"):
        y = sum(
            np.sin(ph * k) / k for k in range(1, max(2, min(16, int(nyq / f))))
        )
        if v == "brass":
            y = y * np.minimum(1, t / 0.03)
    elif v in ("triangle", "softchip", "bass"):
        y = sum(
            ((-1) ** ((k - 1) // 2)) * np.sin(ph * k) / k**2
            for k in (1, 3, 5, 7)
        )
    elif v == "piano":
        y = sum(
            np.sin(ph * k * (1 + 0.00006 * k * k))
            * np.exp(-t * (0.9 + k * 0.35))
            / (k**1.7)
            for k in range(1, 7)
        )
    elif v in ("fm", "ep"):
        y = np.sin(
            ph + (1.5 if v == "fm" else 2.2) * np.sin(ph * 2) * np.exp(-t * 5)
        ) * np.exp(-t * 2)
    elif v in ("bell", "chipbell", "glass", "vibes", "metal", "ring"):
        ratios = (
            [1, 2.756, 5.4]
            if v in ("metal", "glass", "ring")
            else [1, 2 if v == "chipbell" else 3, 6.02]
        )
        y = sum(
            np.sin(ph * r) * np.exp(-t * (3 + j * 4)) * g
            for j, (r, g) in enumerate(zip(ratios, [1, 0.3, 0.1]))
        )
    elif v in (
        "guitar",
        "pluck",
        "chippluck",
        "clav",
        "marimba",
        "wood",
        "chirp",
        "boing",
        "bubble",
    ):
        decay = {"wood": 28, "clav": 9, "marimba": 9}.get(v, 5)
        y = (
            np.sin(ph)
            + 0.4 * np.sin(ph * 2) * np.exp(-t * 10)
            + 0.22 * np.sin(ph * 3) * np.exp(-t * 17)
        ) * np.exp(-t * decay)
    elif v in ("flute", "chipflute"):
        y = np.sin(ph + 0.017 * np.sin(2 * np.pi * 4.6 * t)) + 0.1 * np.sin(
            ph * 2
        )
    elif v == "organ":
        y = np.sin(ph) + 0.4 * np.sin(ph * 2) + 0.2 * np.sin(ph * 4)
    elif v in ("pad", "strings"):
        y = (
            np.sin(ph) + 0.3 * np.sin(ph * 1.003) + 0.15 * np.sin(ph * 2)
        ) * 0.8
    elif v in ("kick", "tom"):
        base = 48 if v == "kick" else f
        y = np.sin(
            2 * np.pi * (base * t + 3 * (1 - np.exp(-t * 38)))
        ) * np.exp(-t * 25)
    elif v == "pwm":
        # 太さ（デューティ比）を 50% から 15% へ動かし、伸ばした音にうねりを付ける
        duty = 0.325 + 0.175 * np.cos(2 * np.pi * 0.9 * t)
        y = sum(
            np.sin(ph * k) * np.sin(np.pi * k * duty) / k
            for k in range(1, max(2, min(20, int(nyq / f))))
        )
    elif v == "gbwave":
        y = GB_WAVE[((ph / (2 * np.pi)) % 1 * 32).astype(int) % 32]
    elif v == "supersaw":
        y = sum(
            np.sin(ph * r * k + j * 1.7) / k
            for j, r in enumerate((0.9935, 1.0, 1.0065))
            for k in range(1, max(2, min(14, int(nyq / f / 1.01))))
        ) / 2
    elif v == "fmbass":
        y = np.sin(
            ph + (0.5 + 3.2 * np.exp(-t * 16)) * np.sin(ph)
        ) * (0.55 + 0.45 * np.exp(-t * 5))
    elif v == "fmbrass":
        bite = np.minimum(1, t / 0.04) * (0.8 + 0.9 * np.exp(-t * 6))
        y = np.sin(ph + bite * 1.6 * np.sin(ph) + bite * 0.5 * np.sin(ph * 2))
    elif v == "fmlead":
        y = np.sin(
            ph + (0.9 + 1.3 * np.exp(-t * 9)) * np.sin(ph * 2)
        ) + 0.25 * np.sin(ph * 3 + 0.8 * np.sin(ph))
    elif v == "chipkick":
        y = np.sin(
            2 * np.pi * (50 * t + 5 * (1 - np.exp(-t * 32)))
        ) * np.exp(-t * 14)
        y += rng.uniform(-1, 1, len(t)) * np.exp(-t * 320) * 0.5
    elif v == "rim":
        y = (
            np.sin(2 * np.pi * 1720 * t) + 0.6 * np.sin(2 * np.pi * 2630 * t)
        ) * np.exp(-t * 85)
    elif v in ("ohat", "crash", "ride"):
        noise = np.diff(rng.uniform(-1, 1, len(t) + 1))
        ring = sum(
            np.sign(np.sin(2 * np.pi * h * t)) for h in (3170, 4210, 5390)
        )
        mix = {"ohat": 0.15, "crash": 0.08, "ride": 0.3}[v]
        y = (noise * 0.8 + ring * mix) * np.exp(
            -t * {"ohat": 13, "crash": 3.2, "ride": 8}[v]
        )
    else:  # snare / clap / hat / noise
        noise = rng.uniform(-1, 1, len(t))
        if v == "hat":
            noise = np.r_[0, np.diff(noise)]
        tone = np.sin(ph) * 0.3 if v == "snare" else 0
        y = (noise * 0.8 + tone) * np.exp(
            -t * {"hat": 75, "clap": 33, "snare": 26, "noise": 12}[v]
        )
    attack = (
        0.08
        if v in ("pad", "strings", "softchip")
        else 0.0015
        if d < 0.3
        else 0.006
    )
    release = min(0.2 if v in ("pad", "strings") else 0.065, d * 0.35)
    env = np.minimum(1, t / attack) * np.minimum(
        1, np.maximum(0, (d - t) / max(release, 1e-4))
    )
    return (y * env * VOICE_LEVEL[v]).astype(np.float32)


def _add_echo(
    buf: np.ndarray, wet: np.ndarray, cue: Cue, echo: dict
) -> None:
    """テンポに合わせたこだまを、左右を入れ替えながら重ねる。"""
    step = round(cue.seconds(echo.get("beats", 0.75)) * SR)
    gain = echo.get("gain", 0.35)
    for k in range(1, echo.get("repeats", 2) + 1):
        src = wet[:, ::-1] if k % 2 else wet
        if cue.loop:
            buf += np.roll(src, step * k, axis=0) * gain**k
        elif step * k < len(buf):
            buf[step * k :] += src[: len(buf) - step * k] * gain**k


def render_cue(cue: Cue) -> np.ndarray:
    """Render and normalize a cue as stereo preview audio.

    Args:
        cue: Validated cue to synthesize.

    Returns:
        np.ndarray: Stereo float32 samples in the range -1 through 1.
    """
    n_samples = max(2, round(cue.duration * SR))
    buf = np.zeros((n_samples, 2), np.float32)
    rng = np.random.default_rng(zlib.crc32(cue.id.encode()))
    vibrato, echo, pump = (cue.fx.get(k) for k in ("vibrato", "echo", "pump"))
    wet = np.zeros_like(buf) if echo else None
    ducked = np.zeros_like(buf) if pump else None
    for n in cue.notes:
        gain = (n.vel / 127) ** 1.5 * 10 ** (cue.mix_db(n.part) / 20) * 0.2
        vib = vibrato if vibrato and n.part in vibrato["parts"] else None
        y = voice_wave(n, cue.seconds(n.dur), rng, vib) * gain
        st = y[:, None] * np.array(
            [math.sqrt((1 - n.pan) / 2), math.sqrt((1 + n.pan) / 2)],
            np.float32,
        )
        start = round(cue.seconds(n.start) * SR)
        targets = [ducked if pump and n.part in pump["parts"] else buf]
        if echo and n.part in echo["parts"]:
            targets.append(wet)
        for target in targets:
            if cue.loop:
                np.add.at(
                    target, (start + np.arange(len(y))) % n_samples, st
                )
            else:
                end = min(n_samples, start + len(y))
                target[start:end] += st[: end - start]
    if echo:
        _add_echo(buf, wet, cue, echo)
    if pump:
        # 拍の頭で沈めて戻し、4つ打ちの推進力を出す
        phase = np.arange(n_samples) / SR / cue.seconds(pump.get("beats", 1))
        dip = np.exp(-(phase % 1) * 5) * pump.get("depth", 0.5)
        buf += ducked * (1 - dip)[:, None].astype(np.float32)
    if cue.loop:
        dry = buf.copy()
        for delay, g in [
            (0.079, 0.07),
            (0.137, 0.05),
            (0.233, 0.035),
            (0.367, 0.02),
        ]:
            buf += np.roll(dry[:, ::-1], round(delay * SR), axis=0) * g
    buf -= buf.mean(axis=0)
    rms = float(np.sqrt(np.mean(buf**2)))
    peak = float(np.max(np.abs(buf)))
    buf *= min(
        (LOOP_RMS if cue.loop else ONESHOT_RMS) / max(rms, 1e-8),
        PEAK_LIMIT / max(peak, 1e-8),
    )
    if cue.loop:
        ramp = min(128, n_samples)
        buf[-ramp:] += np.linspace(0, 1, ramp, dtype=np.float32)[:, None] * (
            buf[0] - buf[-1]
        )
    else:
        fade = max(2, min(n_samples, round(SR * 0.008)))
        buf[-fade:] *= np.linspace(1, 0, fade, dtype=np.float32)[:, None]
    return buf


def write_wav(path: Path, buf: np.ndarray) -> dict:
    """Write stereo audio as 16-bit PCM WAV and calculate statistics.

    Args:
        path: Destination WAV path.
        buf: Stereo floating-point sample array.

    Returns:
        dict: Peak and RMS levels plus a PCM SHA-256 hash.
    """
    pcm = np.round(np.clip(buf, -1, 1) * 32767).astype("<i2")
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    x = pcm.astype(np.float64) / 32768
    return {
        "peak_db": round(
            20 * math.log10(max(float(np.max(np.abs(x))), 1e-9)), 2
        ),
        "rms_db": round(
            20 * math.log10(max(float(np.sqrt(np.mean(x * x))), 1e-9)), 2
        ),
        "sha256": hashlib.sha256(pcm.tobytes()).hexdigest(),
    }


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    """Read supported PCM or floating-point WAV audio.

    Args:
        path: WAV file to decode.

    Returns:
        tuple[np.ndarray, int]: Normalized sample array and sample rate.

    Raises:
        ValueError: If the file is not a supported WAV format.
    """
    raw = Path(path).read_bytes()
    if raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
        raise ValueError(f"WAVではありません: {path}")
    pos, fmt, data = 12, None, None
    while pos + 8 <= len(raw):
        cid, size = (
            raw[pos : pos + 4],
            int.from_bytes(raw[pos + 4 : pos + 8], "little"),
        )
        body = raw[pos + 8 : pos + 8 + size]
        if cid == b"fmt ":
            fmt = body
        elif cid == b"data":
            data = body
        pos += 8 + size + (size & 1)
    if fmt is None or data is None:
        raise ValueError(f"WAVの構造が不正です: {path}")
    tag, channels, rate = (
        int.from_bytes(fmt[0:2], "little"),
        int.from_bytes(fmt[2:4], "little"),
        int.from_bytes(fmt[4:8], "little"),
    )
    bits = int.from_bytes(fmt[14:16], "little")
    if tag == 0xFFFE:
        tag = int.from_bytes(fmt[24:26], "little")
    if tag == 3 and bits == 32:
        x = np.frombuffer(data, "<f4").astype(np.float64)
    elif tag == 3 and bits == 64:
        x = np.frombuffer(data, "<f8").astype(np.float64)
    elif bits == 16:
        x = np.frombuffer(data, "<i2") / 32768
    elif bits == 24:
        b = (
            np.frombuffer(data[: len(data) // 3 * 3], np.uint8)
            .reshape(-1, 3)
            .astype(np.int32)
        )
        v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        x = np.where(v >= 1 << 23, v - (1 << 24), v) / float(1 << 23)
    elif bits == 32:
        x = np.frombuffer(data, "<i4") / 2147483648
    else:
        raise ValueError(
            f"未対応のWAV形式です（{bits}bit, tag={tag}）: {path}"
        )
    return x[: len(x) // channels * channels].reshape(-1, channels), rate
