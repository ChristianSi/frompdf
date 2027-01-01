import io
import unittest
from collections import Counter
from typing import cast

from frompdf.blocks import detect_headings
from frompdf.continuations import subscript
from frompdf.emphasis import render_inline
from frompdf.footnotes import DetectedNote, build_footnote, numbered_line
from frompdf.line_scripts import line_script_ranges
from frompdf.lines import iter_lines
from frompdf.models import BlockQuote, Heading, InlineRange, Line, PageNumber, Paragraph
from frompdf.output import markdown_to_text
from frompdf.page_records import Line as PdfTextLine
from frompdf.page_records import Page
from frompdf.scripts import (
    AnnotatedText,
    collapse_annotated_whitespace,
    plain_scripts,
    render_scripts,
)
from frompdf.unhyphenation import unhyphenate_annotated_lines


def pdf_line(
    text: str,
    positions: dict[int, tuple[float, float]],
    size: float = 10,
    flagged_sup: bool = False,
    x: float = 0,
) -> PdfTextLine:
    """Put all characters in one span, starting at x, with selected reduced/shifted glyphs."""
    chars = []
    for index, char in enumerate(text):
        top, height = positions.get(index, (10, 10))
        chars.append(
            {
                'char': char,
                'bbox': [x + index * 5, top, x + index * 5 + 5, top + height],
                'font': {'size': size if index not in positions else size * height / 10},
                'rotation': 0,
            }
        )
    return cast(
        PdfTextLine,
        {
            'bbox': [
                x,
                min(c['bbox'][1] for c in chars),
                x + len(text) * 5,
                max(c['bbox'][3] for c in chars),
            ],
            'spans': [
                {'text': text, 'chars': chars, 'superscript': flagged_sup, 'subscript': False}
            ],
        },
    )


def source_line(text: str, scripts: tuple[InlineRange, ...], page: int = 1) -> Line:
    return Line(text, page, 1, 1, 8, 0, 100, 200, 108, None, None, 400, ranges=scripts)


def repaired(*parts: AnnotatedText) -> AnnotatedText:
    return unhyphenate_annotated_lines(parts, Counter(), set(), set())


class ScriptDetectionTests(unittest.TestCase):
    def test_detects_formula_digits_inside_one_span(self) -> None:
        line = pdf_line('GaV4S8', {3: (14.5, 6.7), 5: (14.5, 6.7)})
        self.assertEqual(
            render_scripts('GaV4S8', line_script_ranges(line)), 'GaV<sub>4</sub>S<sub>8</sub>'
        )

    def test_corrects_wrong_upstream_direction_and_ignores_whitespace_geometry(self) -> None:
        line = pdf_line('at TC ', {4: (14.5, 6.7)}, flagged_sup=True)
        line['spans'][0]['chars'][-1]['bbox'] = [30, 30, 30, 30]  # type: ignore[typeddict-item]
        self.assertEqual(render_scripts('at TC ', line_script_ranges(line)), 'at T<sub>C</sub> ')

    def test_groups_citation_range_without_consuming_ordinary_period(self) -> None:
        line = pdf_line('text1–4.', {i: (8.3, 8) for i in (4, 5, 6)})
        self.assertEqual(
            render_scripts('text1–4.', line_script_ranges(line)), 'text<sup>1–4</sup>.'
        )

    def test_detects_multiple_letters_and_moderately_raised_graf_style_marker(self) -> None:
        for text, positions, expected in (
            ('32nd text', {2: (8, 6.7), 3: (8, 6.7)}, '32<sup>nd</sup> text'),
            ('word.1', {5: (10.4, 5.8)}, 'word.<sup>1</sup>'),
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    render_scripts(text, line_script_ranges(pdf_line(text, positions))), expected
                )

    def test_detects_mathematical_subscript_over_several_spans(self) -> None:
        line = pdf_line('p j+1 text', {i: (14, 7) for i in (2, 3, 4)}, size=10)
        span = line['spans'][0]
        line['spans'] = [
            {**span, 'text': span['text'][a:b], 'chars': span['chars'][a:b]}
            for a, b in [(0, 2), (2, 3), (3, 5), (5, 10)]
        ]
        self.assertEqual(
            render_scripts('p j+1 text', line_script_ranges(line)), 'p <sub>j+1</sub> text'
        )

    def test_dominant_size_is_the_one_most_width_is_set_in(self) -> None:
        # The narrow subscript glyphs outnumber those of the base, `1 − p`.
        text = '1 − pijk'
        line = pdf_line(text, {5: (14, 7), 6: (14, 7), 7: (14, 7)}, size=10)
        for index, char in enumerate(line['spans'][0]['chars'][5:]):
            char['bbox'] = [25 + index * 2, 14, 27 + index * 2, 21]

        self.assertEqual(render_scripts(text, line_script_ranges(line)), '1 − p<sub>ijk</sub>')

    def test_scripts_are_measured_against_glyphs_of_their_own_font(self) -> None:
        # A symbol font's taller glyph boxes would make the subscript seem unshifted.
        text = 'γspecies denotes'
        line = pdf_line(text, {index: (14, 7) for index in range(1, 8)}, size=10)
        for index, char in enumerate(line['spans'][0]['chars']):
            char['font']['name'] = 'Symbol' if index == 0 else 'Text'
        line['spans'][0]['chars'][0]['bbox'] = [0, 8, 5, 21.5]

        self.assertEqual(
            render_scripts(text, line_script_ranges(line)), 'γ<sub>species</sub> denotes'
        )

    def test_scripts_are_measured_against_their_own_font_far_along_the_line(self) -> None:
        # The last subscript lies more than six glyph heights from `cept`.
        text = 'cept. β1, β2, β3, β4'
        subscripts = [index for index, char in enumerate(text) if char.isdigit()]
        line = pdf_line(text, {index: (14, 7) for index in subscripts}, size=10)
        for index, char in enumerate(line['spans'][0]['chars']):
            char['font']['name'] = 'Symbol' if text[index] == 'β' else 'Text'
            if text[index] == 'β':
                char['bbox'][1], char['bbox'][3] = 8, 21.5

        self.assertEqual(
            render_scripts(text, line_script_ranges(line)),
            'cept. β<sub>1</sub>, β<sub>2</sub>, β<sub>3</sub>, β<sub>4</sub>',
        )

    def test_leaves_small_caps_baseline_digits_and_unshifted_small_text_plain(self) -> None:
        for positions in ({}, {3: (13, 7)}, {3: (11.5, 7)}, {3: (10, 10)}):
            with self.subTest(positions=positions):
                self.assertEqual(
                    line_script_ranges(pdf_line('GaV4S8', positions, flagged_sup=True)), ()
                )

    def test_leaves_standalone_small_character_and_encoded_superscript_plain(self) -> None:
        self.assertEqual(line_script_ranges(pdf_line('1', {0: (8, 7)})), ())
        self.assertEqual(line_script_ranges(pdf_line('word²', {4: (8, 7)})), ())

    def test_rotated_or_unpositioned_candidate_is_not_marked(self) -> None:
        for bad_geometry in ('rotation', 'bbox'):
            line = pdf_line('text1', {4: (8, 7)})
            char = line['spans'][0]['chars'][-1]
            if bad_geometry == 'rotation':
                char['rotation'] = 90
            else:
                char.pop('bbox')
            self.assertEqual(line_script_ranges(line), ())

    def test_decoded_ligature_offsets_are_used(self) -> None:
        line = pdf_line('office1', {6: (8, 7)})
        chars = line['spans'][0]['chars']
        chars[2]['char'] = 'ﬁ'
        del chars[3]
        self.assertEqual(render_scripts('office1', line_script_ranges(line)), 'office<sup>1</sup>')

    def test_stacked_fraction_is_distinguished_from_normal_adjacent_lines(self) -> None:
        line = pdf_line('n log ID', {6: (8, 7), 7: (8, 7)}, size=10)
        denominator = pdf_line('n', {})
        denominator['bbox'] = [30, 16, 35, 23]  # type: ignore[typeddict-item]
        self.assertEqual(line_script_ranges(line, [line, denominator]), ())
        denominator['bbox'] = [0, 24, 35, 34]  # type: ignore[typeddict-item]
        self.assertTrue(line_script_ranges(line, [line, denominator]))

    def test_stacked_fraction_does_not_hide_unrelated_inline_marker(self) -> None:
        line = pdf_line('n log ID text2', {6: (8, 7), 7: (8, 7), 13: (8, 7)}, size=10)
        denominator = pdf_line('n', {})
        denominator['bbox'] = [30, 16, 35, 23]  # type: ignore[typeddict-item]
        self.assertEqual(
            render_scripts('n log ID text2', line_script_ranges(line, [line, denominator])),
            'n log ID text<sup>2</sup>',
        )


class SameLineScriptDetectionTests(unittest.TestCase):
    """Scripts that pdftext puts into line records of their own."""

    def test_raised_marker_fragment_is_judged_against_preceding_text(self) -> None:
        text = pdf_line('insulator OSeO3', {}, size=10)
        marker = pdf_line('51.', {0: (8, 7), 1: (8, 7)}, size=10, x=75)

        self.assertEqual(line_script_ranges(marker, [text, marker]), ())
        self.assertEqual(
            render_scripts('51.', line_script_ranges(marker, [text, marker], [text])),
            '<sup>51</sup>.',
        )

    def test_fragment_keeps_its_own_nested_script(self) -> None:
        text = pdf_line('probability 1 - U', {}, size=10)
        exponent = pdf_line('−c1', {0: (7, 7), 1: (7, 7), 2: (12, 5)}, size=10, x=85)

        self.assertEqual(
            render_scripts('−c1', line_script_ranges(exponent, [text, exponent], [text])),
            '<sup>−c</sup><sub>1</sub>',
        )

    def test_scripts_of_the_neighboring_text_do_not_count_against_its_size(self) -> None:
        # Four ordinary glyphs and three subscripts, as in lipics-64's `xᵢ − xⱼ ≤ 2C`.
        text = pdf_line('xixjykC', {1: (14, 7), 3: (14, 7), 5: (14, 7)}, size=10)
        superscript = pdf_line('(s,f)', {index: (8, 7) for index in range(5)}, size=10, x=35)

        self.assertEqual(
            render_scripts('(s,f)', line_script_ranges(superscript, [text, superscript], [text])),
            '<sup>(s,f)</sup>',
        )

    def test_same_size_fragments_stay_plain(self) -> None:
        text = pdf_line('Budzinauskas', {}, size=10)
        following = pdf_line(', Prashant', {}, size=10, x=60)

        self.assertEqual(line_script_ranges(following, [text, following], [text]), ())

    def test_slightly_raised_smaller_fragment_stays_plain(self) -> None:
        # In Nature's author list, sizes taken from bounding boxes differ, but
        # the text is shifted by less than a tenth of the neighboring height.
        text = pdf_line('Kestutis Budzinauskas', {}, size=1)
        following = pdf_line(', Prashant', {index: (10.1, 8) for index in range(10)}, size=1, x=105)

        self.assertEqual(line_script_ranges(following, [text, following], [text]), ())

    def test_text_beside_a_drop_cap_stays_plain(self) -> None:
        initial = pdf_line('I', {0: (0, 40)}, size=1)
        text = pdf_line('n spin systems', {index: (0, 10) for index in range(14)}, size=1, x=5)

        self.assertEqual(line_script_ranges(text, [initial, text], [initial]), ())

    def test_fragment_beside_a_few_tall_formula_delimiters_keeps_its_own_scripts(self) -> None:
        # Nature reports math parentheses as tall letters next to formula parts
        # of various sizes, so they only form the dominant size by a narrow margin.
        variable = pdf_line('mj', {0: (9, 8.3), 1: (7.8, 5.1)}, size=1)
        argument = pdf_line('r0ðÞ', {0: (14, 5), 1: (13, 6.2), 2: (10, 12.4), 3: (10, 12.4)}, x=10)

        self.assertEqual(
            render_scripts('mj', line_script_ranges(variable, [variable, argument], [argument])),
            'm<sup>j</sup>',
        )

    def test_numerator_fragment_of_a_stacked_fraction_stays_plain(self) -> None:
        text = pdf_line('robust even when <', {}, size=10)
        numerator = pdf_line('1', {0: (8, 6.2)}, size=10, x=95)
        denominator = pdf_line('2', {0: (15.4, 6.2)}, size=10, x=95)

        self.assertTrue(line_script_ranges(numerator, [text, numerator], [text]))
        self.assertEqual(line_script_ranges(numerator, [text, numerator, denominator], [text]), ())

    def test_fragment_is_judged_against_display_whose_subscripts_outnumber_its_letters(
        self,
    ) -> None:
        # As in lipics-64's `‖m_Q − m_R‖₂ ≤ C₀⁽ˢ,ᶠ⁾`, with three subscripts and three letters.
        text = pdf_line('mQmR2C', {1: (14, 7), 3: (14, 7), 4: (14, 7)}, size=10)
        fragment = pdf_line('(s,f)0', {**{i: (8, 7) for i in range(5)}, 5: (14, 7)}, size=10, x=30)

        self.assertEqual(
            render_scripts('(s,f)0', line_script_ranges(fragment, [text, fragment], [text])),
            '<sup>(s,f)</sup><sub>0</sub>',
        )

    def test_fragment_with_more_letters_than_the_text_beside_it_is_a_script(self) -> None:
        text = pdf_line('2C', {}, size=10)
        fragment = pdf_line('(s,f)R', {i: (8, 7) for i in range(6)}, size=10, x=10)

        self.assertEqual(
            render_scripts('(s,f)R', line_script_ranges(fragment, [text, fragment], [text])),
            '<sup>(s,f)R</sup>',
        )

    def test_text_beside_a_drop_cap_with_real_font_sizes_stays_plain(self) -> None:
        initial = pdf_line('I', {0: (0, 40)}, size=10)
        text = pdf_line('n spin', {}, size=10, x=5)

        self.assertEqual(line_script_ranges(text, [initial, text], [initial]), ())

    def page_of_records(self, *records: PdfTextLine) -> Page:
        """Put each record into a pdftext block of its own, with real font sizes."""
        for record in records:
            record['spans'][0]['font'] = {'size': 10}  # type: ignore[typeddict-item]
        return cast(Page, {'blocks': [{'lines': [record]} for record in records]})

    def test_line_records_judge_a_piece_against_its_whole_visual_line(self) -> None:
        # The superscript of `∆^Q` only touches the scripts before it.
        text = pdf_line('mQmR2C', {1: (14, 7), 3: (14, 7), 4: (14, 7)}, size=10)
        fragment = pdf_line('(s,f)0', {**{i: (8, 7) for i in range(5)}, 5: (14, 7)}, size=10, x=30)
        exponent = pdf_line('Q', {0: (8, 7)}, size=10, x=60)

        lines = iter_lines([self.page_of_records(text, fragment, exponent)])

        self.assertEqual(render_scripts(lines[2].text, lines[2].ranges), '<sup>Q</sup>')

    def test_line_records_join_pieces_reported_from_right_to_left(self) -> None:
        text = pdf_line('mQmR2C', {1: (14, 7), 3: (14, 7), 4: (14, 7)}, size=10)
        fragment = pdf_line('(s,f)0', {**{i: (8, 7) for i in range(5)}, 5: (14, 7)}, size=10, x=30)

        lines = iter_lines([self.page_of_records(fragment, text)])

        self.assertEqual(
            render_scripts(lines[0].text, lines[0].ranges), '<sup>(s,f)</sup><sub>0</sub>'
        )

    def test_line_records_keep_a_fused_note_label_of_two_digits_whole(self) -> None:
        record = pdf_line('12While Android allows it.', {0: (8, 7), 1: (8, 7)}, size=10)

        result = numbered_line(iter_lines([self.page_of_records(record)]), 0)

        assert result is not None
        self.assertEqual((result[0], result[1].text), ('12', 'While Android allows it.'))

    def test_line_records_detect_marker_in_another_pdftext_block(self) -> None:
        text = pdf_line('insulator OSeO3', {}, size=10)
        marker = pdf_line('51.', {0: (8, 7), 1: (8, 7)}, size=10, x=75)
        for line in (text, marker):
            line['spans'][0]['font'] = {'size': 10}  # type: ignore[typeddict-item]
        page = cast(Page, {'blocks': [{'lines': [text]}, {'lines': [marker]}]})

        lines = iter_lines([page])

        self.assertEqual(lines[0].ranges, ())
        self.assertEqual(render_scripts(lines[1].text, lines[1].ranges), '<sup>51</sup>.')


class ScriptAnnotationTests(unittest.TestCase):
    def test_scripts_of_the_other_kind_nest_within_a_script(self) -> None:
        text = 'maxr∈Rs, x∈Xn P'
        ranges = (
            InlineRange(3, 13, 'sub'),
            InlineRange(6, 7, 'sup'),
            InlineRange(12, 13, 'sup'),
            InlineRange(14, 15, 'italic'),
        )

        self.assertEqual(
            render_scripts(text, ranges), 'max<sub>r∈R<sup>s</sup>, x∈X<sup>n</sup></sub> P'
        )
        self.assertEqual(
            render_inline(AnnotatedText(text, ranges)),
            'max<sub>r∈R<sup>s</sup>, x∈X<sup>n</sup></sub> *P*',
        )

    def test_scripts_of_the_same_kind_nest_where_ranges_cover_each_other(self) -> None:
        # `n^O(c²)` in one range, and in the ranges of three joined records.
        for ranges in (
            (InlineRange(1, 6, 'sup'), InlineRange(4, 5, 'sup')),
            (
                InlineRange(1, 4, 'sup'),
                InlineRange(4, 5, 'sup'),
                InlineRange(4, 5, 'sup'),
                InlineRange(5, 6, 'sup'),
            ),
        ):
            with self.subTest(ranges=ranges):
                expected = 'n<sup>O(c<sup>2</sup>)</sup>'
                self.assertEqual(render_scripts('nO(c2)', ranges), expected)
                self.assertEqual(render_inline(AnnotatedText('nO(c2)', ranges)), expected)

    def test_adjoining_and_repeated_ranges_of_the_same_kind_do_not_nest(self) -> None:
        for ranges in (
            (InlineRange(1, 2, 'sup'), InlineRange(2, 3, 'sup')),
            (InlineRange(1, 3, 'sup'), InlineRange(1, 3, 'sup')),
        ):
            with self.subTest(ranges=ranges):
                self.assertEqual(render_scripts('x12', ranges), 'x<sup>12</sup>')

    def test_text_inserted_within_a_script_keeps_the_scripts_nested_in_it(self) -> None:
        value = AnnotatedText('nO(c2)', (InlineRange(1, 6, 'sup'), InlineRange(4, 5, 'sup')))

        self.assertEqual(
            render_inline(value, {3: '[[PAGE:2]]'}),
            'n<sup>O(</sup>[[PAGE:2]]<sup>c<sup>2</sup>)</sup>',
        )

    def test_limits_become_a_single_subscript(self) -> None:
        # `r_i∈R`, judged as limits by themselves or as lowered next to their operator.
        for ranges in (
            (InlineRange(1, 2, 'sub'),),
            (InlineRange(0, 4, 'sub'), InlineRange(1, 2, 'sub')),
        ):
            with self.subTest(ranges=ranges):
                value = subscript(AnnotatedText('ri∈R', ranges))
                self.assertEqual(
                    render_scripts(value.text, value.ranges), '<sub>r<sub>i</sub>∈R</sub>'
                )

    def test_slicing_clips_runs_and_whitespace_collapse_retains_heading_scripts(self) -> None:
        value = AnnotatedText(
            '  GaV4S8\n title ', (InlineRange(5, 6, 'sub'), InlineRange(7, 8, 'sub'))
        )
        self.assertEqual(value.slice(5, 6), AnnotatedText('4', (InlineRange(0, 1, 'sub'),)))
        heading = collapse_annotated_whitespace(value)
        self.assertEqual(
            render_scripts(heading.text, heading.ranges), 'GaV<sub>4</sub>S<sub>8</sub> title'
        )

    def test_unhyphenation_moves_script_with_right_token_and_preserves_other_occurrence(
        self,
    ) -> None:
        value = repaired(
            AnnotatedText('word2 inter-'),
            AnnotatedText('national2 rest', (InlineRange(8, 9, 'sup'),)),
        )
        self.assertEqual(
            render_scripts(value.text, value.ranges), 'word2 international<sup>2</sup>\nrest'
        )

    def test_unhyphenation_treats_script_changes_as_word_boundaries(self) -> None:
        for left, right, counts, expected in (
            (
                AnnotatedText('der Men-'),
                AnnotatedText('schen49, und', (InlineRange(5, 7, 'sup'),)),
                Counter({'menschen': 1}),
                'der Menschen<sup>49</sup>,\nund',
            ),
            (
                AnnotatedText('ein Mehr-'),
                AnnotatedText('wert3 hier', (InlineRange(4, 5, 'sup'),)),
                Counter({'mehr-wert': 1}),
                'ein Mehr-wert<sup>3</sup>\nhier',
            ),
            (
                AnnotatedText('x2Ge-', (InlineRange(1, 2, 'sup'),)),
                AnnotatedText('biet'),
                Counter({'gebiet': 1}),
                'x<sup>2</sup>Gebiet',
            ),
            # A script change at the line boundary itself keeps the whole fragments.
            (
                AnnotatedText('Men-'),
                AnnotatedText('schen', (InlineRange(0, 3, 'sup'),)),
                Counter({'menschen': 1, 'men-sch': 2}),
                'Men<sup>sch</sup>en',
            ),
        ):
            with self.subTest(left=left.text, right=right.text):
                value = unhyphenate_annotated_lines((left, right), counts, set(), set())
                self.assertEqual(render_scripts(value.text, value.ranges), expected)

    def test_unspaced_dash_repair_and_consumed_lines_preserve_annotations(self) -> None:
        value = repaired(
            AnnotatedText('word—'), AnnotatedText('other1', (InlineRange(5, 6, 'sup'),))
        )
        self.assertEqual(render_scripts(value.text, value.ranges), 'word—other<sup>1</sup>')

    def test_scripted_hyphen_is_removed_with_the_source_hyphen(self) -> None:
        value = repaired(
            AnnotatedText('inter-', (InlineRange(5, 6, 'sup'),)), AnnotatedText('national')
        )
        self.assertEqual(value, AnnotatedText('international'))

    def test_detected_note_label_loses_annotation_but_note_body_keeps_scripts(self) -> None:
        text = '2 Formula GaV4S8 and text3.'
        line = source_line(
            text,
            (
                InlineRange(0, 1, 'sup'),
                InlineRange(13, 14, 'sub'),
                InlineRange(15, 16, 'sub'),
                InlineRange(25, 26, 'sup'),
            ),
        )
        result = numbered_line([line], 0)
        self.assertIsNotNone(result)
        assert result is not None
        label, body, _ = result
        note = build_footnote(
            DetectedNote(label, [[body]]), {1: PageNumber(1, None)}, Counter(), set(), set()
        )
        output = io.StringIO()
        markdown_to_text([note], output)
        self.assertEqual(
            output.getvalue(), '2. Formula GaV<sub>4</sub>S<sub>8</sub> and text<sup>3</sup>.\n'
        )

    def test_fused_note_label_loses_annotation_but_note_body_keeps_scripts(self) -> None:
        line = source_line(
            '3While Android2 allows it.',
            (InlineRange(0, 1, 'sup'), InlineRange(14, 15, 'sup')),
        )
        result = numbered_line([line], 0)
        self.assertIsNotNone(result)
        assert result is not None
        label, body, consumed = result
        self.assertEqual((label, body.text, consumed), ('3', 'While Android2 allows it.', 1))
        self.assertEqual(body.ranges, (InlineRange(13, 14, 'sup'),))
        note = build_footnote(
            DetectedNote(label, [[body]]), {1: PageNumber(1, None)}, Counter(), set(), set()
        )
        output = io.StringIO()
        markdown_to_text([note], output)
        self.assertEqual(output.getvalue(), '3. While Android<sup>2</sup> allows it.\n')

    def test_cross_page_note_moves_annotations_with_joined_token_and_keeps_page_marker(
        self,
    ) -> None:
        first = source_line('An inter-', ())
        second = source_line(
            'national2 rest3.', (InlineRange(8, 9, 'sup'), InlineRange(14, 15, 'sup')), page=2
        )
        note = build_footnote(
            DetectedNote('1', [[first, second]]),
            {1: PageNumber(1, None), 2: PageNumber(2, None)},
            Counter(),
            set(),
            set(),
        )
        output = io.StringIO()
        markdown_to_text([note], output, page_markers=True)
        self.assertEqual(
            output.getvalue(),
            '1. [[PAGE:1]]An international<sup>2</sup>\n   [[PAGE:2]]rest<sup>3</sup>.\n',
        )

    def test_scripts_survive_heading_conversion_and_output_prefixes(self) -> None:
        page = PageNumber(1, None)
        value = Paragraph(
            ' GaV4S8\n title ',
            page,
            page,
            font_size=20,
            ranges=(InlineRange(4, 5, 'sub'), InlineRange(6, 7, 'sub')),
        )
        heading = detect_headings([value], 10, 400)[0]
        self.assertIsInstance(heading, Heading)
        quote = BlockQuote('text\n1 next', page, page, ranges=(InlineRange(5, 6, 'sup'),))
        output = io.StringIO()
        markdown_to_text([heading, quote], output, page_markers=True)
        self.assertIn('[[PAGE:1]]GaV<sub>4</sub>S<sub>8</sub> title', output.getvalue())
        self.assertIn('> text\n> <sup>1</sup> next', output.getvalue())

    def test_script_content_escapes_html_and_markdown(self) -> None:
        self.assertEqual(
            render_scripts('<&*', (InlineRange(0, 3, 'sup'),)), '<sup>&lt;&amp;&#42;</sup>'
        )

    def test_citation_brackets_are_preserved_literally(self) -> None:
        self.assertEqual(render_scripts('[10]', (InlineRange(0, 4, 'sup'),)), '<sup>[10]</sup>')

    def test_plain_scripts_mark_levels_and_enclose_longer_scripts(self) -> None:
        ranges = (InlineRange(1, 2, 'sub'), InlineRange(4, 7, 'sup'), InlineRange(6, 7, 'sub'))
        self.assertEqual(plain_scripts('xi 2abk*', ranges), 'x_i 2^{ab_k}*')


if __name__ == '__main__':
    unittest.main()
