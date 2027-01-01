import unittest
from typing import cast

from frompdf.line_scripts import line_script_ranges
from frompdf.page_records import Line as PdfTextLine
from frompdf.script_groups import grouped_script_ranges
from frompdf.scripts import AnnotatedText, join_annotated_texts, render_scripts

# Glyphs as (text, top, size, left edge or None to follow the glyph before).
Piece = tuple[str, float, float, float | None]

BASE = 100.0
RAISED = 98.0
LOWERED = 104.5


def glyph_line(*pieces: Piece, x: float = 0.0) -> PdfTextLine:
    """Return a line of glyphs half as wide as their size, with boxes as high as their size.

    Spaces have no width and are followed by a gap of a quarter of their size.
    """
    chars = []
    for text, top, size, left in pieces:
        x = x if left is None else left
        for char in text:
            if char == ' ':
                box = [x, top, x, top]
                x += size * 0.25
            else:
                box = [x, top, x + size / 2, top + size]
                x += size / 2
            chars.append({'char': char, 'bbox': box, 'font': {'size': size}, 'rotation': 0})
    text = ''.join(text for text, *_ in pieces)
    boxes = [char['bbox'] for char in chars]
    return cast(
        PdfTextLine,
        {
            'bbox': [
                min(box[0] for box in boxes),
                min(box[1] for box in boxes),
                max(box[2] for box in boxes),
                max(box[3] for box in boxes),
            ],
            'spans': [{'text': text, 'chars': chars}],
        },
    )


def rendered(*lines: PdfTextLine) -> str:
    """Return the text of the records of one visual line with its grouped scripts."""
    records = [
        (line, line_script_ranges(line, lines, [other for other in lines if other is not line]))
        for line in lines
    ]
    value = join_annotated_texts(
        AnnotatedText(line['spans'][0]['text'], ranges)
        for line, ranges in zip(lines, grouped_script_ranges(records), strict=True)
    )
    return render_scripts(value.text, value.ranges)


class ScriptGroupTests(unittest.TestCase):
    def test_exponent_takes_in_brackets_spaces_and_its_own_subscript(self) -> None:
        line = glyph_line(
            ('at 2', BASE, 10, None),
            ('⌈c', RAISED, 7, None),
            ('1', RAISED + 3.5, 5, None),
            (' log U⌉', RAISED, 7, None),
            (' − 1', BASE, 10, None),
        )

        self.assertEqual(rendered(line), 'at 2<sup>⌈c<sub>1</sub> log U⌉</sup> − 1')

    def test_subscript_takes_in_relation_and_its_own_scripts(self) -> None:
        line = glyph_line(
            ('max', BASE, 10, None),
            ('r', LOWERED, 7, None),
            ('i', LOWERED + 3.5, 5, None),
            ('∈R', LOWERED, 7, None),
            ('(f)', LOWERED - 1.5, 5, None),
            (' of', BASE, 10, None),
        )

        self.assertEqual(rendered(line), 'max<sub>r<sub>i</sub>∈R<sup>(f)</sup></sub> of')

    def test_script_split_into_records_nests_a_script_of_its_kind(self) -> None:
        self.assertEqual(
            rendered(
                glyph_line(('using n', BASE, 10, None)),
                glyph_line(('O(c', RAISED, 7, 35)),
                glyph_line(('2', RAISED - 1.5, 5, 45.5)),
                glyph_line((')', RAISED, 7, 48), (' messages', BASE, 10, None)),
            ),
            'using n<sup>O(c<sup>2</sup>)</sup> messages',
        )

    def test_exponent_in_a_record_of_its_own_nests_its_subscript(self) -> None:
        self.assertEqual(
            rendered(
                glyph_line(('least 1 − U', BASE, 10, None)),
                glyph_line(('2−c', RAISED, 7, 47.5), ('1', RAISED + 3.5, 5, None)),
            ),
            'least 1 − U<sup>2−c<sub>1</sub></sup>',
        )

    def test_scripts_stacked_on_one_base_stay_apart(self) -> None:
        line = glyph_line(
            ('in C', BASE, 10, None),
            ('(s,f)', RAISED, 7, 17.5),
            ('0', LOWERED, 7, 17.5),
            (' = s', BASE, 10, 36),
        )

        self.assertEqual(rendered(line), 'in C<sup>(s,f)</sup><sub>0</sub> = s')

    def test_scripts_of_different_kinds_following_each_other_stay_apart(self) -> None:
        line = glyph_line(
            ('at T', BASE, 10, None),
            ('JT', LOWERED, 7, None),
            ('42', RAISED, 7, None),
            (' text', BASE, 10, None),
        )

        self.assertEqual(rendered(line), 'at T<sub>JT</sub><sup>42</sup> text')

    def test_scripts_of_different_bases_stay_apart(self) -> None:
        line = glyph_line(
            ('GaV', BASE, 10, None),
            ('4', LOWERED, 7, None),
            ('S', BASE, 10, None),
            ('8', LOWERED, 7, None),
        )

        self.assertEqual(rendered(line), 'GaV<sub>4</sub>S<sub>8</sub>')

    def test_small_capitals_after_a_superscript_stay_plain(self) -> None:
        # They share its size, but sit on the baseline of the text.
        line = glyph_line(
            ('Text by', BASE, 10, None), ('1', RAISED, 7, None), ('SMALL', BASE + 2.4, 7, None)
        )

        self.assertEqual(rendered(line), 'Text by<sup>1</sup>SMALL')

    def test_distant_small_symbol_does_not_join_a_script(self) -> None:
        line = glyph_line(('text', BASE, 10, None), ('2', RAISED, 7, None), ('⌉', RAISED, 7, 30))

        self.assertEqual(rendered(line), 'text<sup>2</sup>⌉')

    def test_small_text_without_scripts_stays_plain(self) -> None:
        line = glyph_line(('text ', BASE, 10, None), ('⌈SMALL⌉', BASE + 2.4, 7, None))

        self.assertEqual(rendered(line), 'text ⌈SMALL⌉')


if __name__ == '__main__':
    unittest.main()
