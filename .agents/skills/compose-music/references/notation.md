# 短い記譜（music.notation）

曲を文字列で書いて `Cue` にする。音符を1つずつ `Note(...)` で書くより短く、和音・ベース・刻みのつじつまも合う。
SE や、型に収まらない曲は従来どおり [score-api.md](score-api.md) の `Cue` / `Note` で書く。同じバッチに混ぜてよい。

```python
from music.notation import song

def cues():
    return [
        song("talk_01", "昼休みのシンセ棚", 122, "4/4", "F", "major", "A B A2",
             sounds=dict(lead="pluck", comp="square", bass="triangle", counter="chipflute", kick="chipkick"),
             mood="軽快", style="チップハウス", desc="裏で鳴る和音と丸い低音。", tags=["4つ打ち"],
             fx={"echo": {"parts": ["Lead"], "beats": .75, "gain": .28}},
             A=dict(p="47 5 37 67", m="..6.1'.6.|5---..3.|..5.7.5.|6---....", b="..r...r...r...r.", c="..c..c....c..c..",
                    d={"K": "x...x...x...x...", "C": "....o.......o...", "H": "..x...x...x...x."}, fill="stop"),
             B=dict(p="27 5 17 17", m="4---6---|5-----3-|1'-------|........", b="r-..r.r...r...5.", a="1.3.2.3.1.3.2.3."),
             A2=dict(src="A", n="........|..5.7.2'.|........|..3.1.6,.")),
    ]
```

1小節を**文字の数で等分**する（8文字なら8分、16文字なら16分、12文字なら三連）。空白は無視、`|` が小節の区切り、`-` は伸ばす、`.` は休む。

| 場面の指定 | 内容 | 文字 |
| --- | --- | --- |
| `p` | 和音（1小節に1つ。空白区切り。必須） | `1`〜`7`。`b7` は借用、後ろに `M` `m` `o`＝長・短・減、`7` `9` `6`＝付加音、`s`＝sus4。`2m7+5M7` で小節を等分。`17` は音階内の7th、`1M7` は属七 |
| `m` / `n` | 主旋律 / 対旋律（小節数を `p` と合わせる） | `1`〜`7`＝音階の度数。後ろに `'`＝1オクターブ上、`,`＝下。前に `#`＝半音上、`b`＝長音階の度数の半音下 |
| `b` | ベース | `r`＝根音、`3` `5` `6` `7`、`8`＝オクターブ上、`l`＝下の5度、`2`＝全音上、`n` `u`＝次の根音の半音下・上、`p`＝主音の保続 |
| `a` | 分散和音 | `1`〜`4`＝根音・3度・5度・7度、`5` `6`＝上の3度・5度、`8`＝上の根音、`0`＝下の5度 |
| `c` | 和音の刻み | `c`、強くは `C` |
| `d` | ドラム `{レーン: 型}` | レーン `K` `S` `H` `C`(手拍子) `R`(ライド) `M`(リム) `T`(タム)。`x`＝強、`o`＝弱、`O`＝開いたハイハット |
| `fill` | 最後の小節の締め | `roll` `tom` `stop` `half` `build` |
| ほか | `crash=1`、`v`（強さの倍率）、`lead` / `counter`（場面だけの音色）、`oct` / `noct`（旋律・対旋律のオクターブ）、`gate`（音の長さ）、`src`（別の場面を下敷きにして違う所だけ書く） | |

- `b` `a` `c` `d` は小節数が足りなければ `|` の順に繰り返す。
- 調は `C Db D Eb E F F# G Ab A Bb B`、旋法は `major minor dorian lydian mixolydian phrygian harmonic_minor`。
- `fx` の `parts` に使う名前は `Lead Counter Bass Arp Comp Kick Snare Hat OpenHat Clap Ride Rim Tom Crash`。
- 全体の指定は `swing`（0〜0.17ほど）、`oct`、`mix`（パートごとの dB）、`loop=False, end="1"`（一度きりの曲。最後の和音で終わる）。
- `id` の最初の `_` より前が `category` になる（`category=` で指定もできる）。強さと音量の目安は `preset`（`talk` `drive` `op` `ed` `summary` `short`）で選ぶ。省くと `category` と同じ名前のもの、なければ `talk`。
