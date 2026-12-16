"""短い記譜の展開と、書き出し後の点検のテスト。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))

from music import review
from music.notation import song

DRUMS = {"K": "x...x...x...x...", "H": "..O...O...O...O."}


def make(id="talk_01", m="1.3.5.1'.|7---....", key="C", mode="major", **kw):
    section = dict(p="1 5", m=m, b="r...5...", c="c---....", d=DRUMS)
    args = dict(sounds={}, mood="", style="", desc="", A=section)
    args.update(kw)
    return song(id, "テスト", 120, "4/4", key, mode, "A", **args)


def lead(cue):
    return [(n.start, n.pitch) for n in cue.notes if n.part == "Lead"]


def as_data(cue):
    return {**cue.to_dict(), "key": cue.id}


class NotationTest(unittest.TestCase):
    def test_melody_pitch_and_time(self):
        self.assertEqual(lead(make()), [(0, 60), (1, 64), (2, 67), (3, 72), (4, 71)])
        self.assertEqual(make().validate(), [])

    def test_accidentals_in_minor(self):
        cue = make(m="b7.7.#7...|1-------", key="A", mode="minor")
        self.assertEqual([p for _, p in lead(cue)], [67, 67, 68, 57])

    def test_category_and_preset(self):
        self.assertEqual(make("festival_01").category, "festival")
        self.assertEqual(make(category="bgm", preset="drive").category, "bgm")

    def test_errors_name_the_place(self):
        with self.assertRaisesRegex(ValueError, "talk_01.A.Lead"):
            make(m="1.3.5.1'|7---....")
        with self.assertRaisesRegex(ValueError, "和音は2小節"):
            make(m="1-------")
        with self.assertRaisesRegex(ValueError, "preset"):
            make(preset="none")

    def test_one_shot_ending(self):
        cue = make(loop=False, end="1")
        self.assertFalse(cue.loop)
        self.assertEqual(cue.length_beats, 14)

    def test_review_finds_transposed_melody_and_shared_drums(self):
        tune = "1.3.2.5.4.3.6.5.|1'.7.5.6.4.2.3.1."
        a, b = as_data(make(m=tune)), as_data(make("talk_02", m=tune, key="E"))
        other = as_data(make("talk_03", m="5---3-1-|6-4-2---"))
        shape = review.melody_shapes
        self.assertGreater(review.similarity(shape(a), shape(b)), review.SIMILAR)
        self.assertEqual(review.similarity(shape(a), shape(other)), 0)
        self.assertEqual(review.drum_pattern(a), review.drum_pattern(b))


if __name__ == "__main__":
    unittest.main()
