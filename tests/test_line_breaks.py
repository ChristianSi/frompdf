import io
import unittest
from collections import Counter
from dataclasses import replace
from itertools import pairwise

from frompdf.continuations import (
    PageLayout,
    build_page_fragments,
    build_page_layouts,
    join_fragments,
)
from frompdf.line_breaks import (
    centered_layout_column,
    first_word_width,
    hard_line_break_ids,
    is_centered_line_layout,
    is_hard_line_break,
    line_by_line_passages,
)
from frompdf.models import (
    HARD_LINE_BREAK,
    BlockQuote,
    Heading,
    InlineRange,
    Line,
    PageNumber,
    Paragraph,
)
from frompdf.output import markdown_to_text
from frompdf.page_context import ColumnContext, PageContext
from frompdf.scripts import AnnotatedText, collapse_annotated_whitespace
from frompdf.segmentation import segment_lines

BODY_TEXT = 'Ordinary body text filling the whole column width'


def line(
    text: str,
    y1: float,
    *,
    x1: float = 20.0,
    x2: float | None = None,
    font_size: float = 10.0,
    font_name: str = 'Body-Regular',
    avg_weight: float = 400.0,
) -> Line:
    """Build a positioned synthetic line, 4 units per character unless x2 is given."""
    return Line(
        text=text,
        page_no=1,
        block_no=1,
        line_no_on_page=int(y1),
        font_size=font_size,
        x1=x1,
        y1=y1,
        x2=x2 if x2 is not None else x1 + 4.0 * len(text),
        y2=y1 + font_size,
        rel_x=None,
        rel_y=None,
        avg_weight=avg_weight,
        font_name=font_name,
    )


def body_column(top: float = 12.0, count: int = 6, font_size: float = 10.0) -> list[Line]:
    """Build a column of full body lines from x=20 to x=220."""
    return [
        line(BODY_TEXT, top + index * 12, x2=220.0, font_size=font_size) for index in range(count)
    ]


def card_page(block: list[Line]) -> list[Line]:
    """Return a page with a centered block above smaller body text.

    Lines of the body size would form a page column of their own instead.
    """
    return body_column(font_size=8.0) + block


def centered(text: str, y1: float, *, font_size: float = 10.0) -> Line:
    """Build a line centered at x=120, 4 units per character."""
    half_width = 2.0 * len(text)
    return line(text, y1, x1=120.0 - half_width, x2=120.0 + half_width, font_size=font_size)


def card(name_size: float = 12.0) -> list[Line]:
    """Build a centered address card whose name and e-mail lines may be larger."""
    return [
        centered('Ada Lovelace', 100, font_size=name_size),
        centered('Analytical Society of', 112),
        centered('engine builders', 124),
        centered('12345 London', 136),
        centered('ada@example.org', 148, font_size=name_size),
    ]


def front_matter_page() -> tuple[list[Line], list[Line]]:
    """Return a page of body prose and centered front matter, and its affiliations.

    The short centered lines establish a narrow column of their own, as the
    title and affiliations of ceur-open-source-licensing-addition do.
    """
    body = [
        line(
            'A full line of body prose reaching the right margin.',
            20 + index * 12,
            x1=149.4,
            x2=445.9,
            font_size=9.0,
        )
        for index in range(6)
    ]
    card_lines = [
        ('A Proposed Addition to Open-Source Licensing for', 100, 166.2, 428.5),
        ('Improving Freedom of Use', 112, 228.2, 366.5),
        ('Short paper', 124, 269.4, 315.6),
        ('Juhani Naskali', 136, 233.5, 361.3),
        ('Information Systems Science,', 148, 244.0, 351.3),
        ('Turku School of Economics, University of Turku', 160, 209.7, 385.6),
        ('Turku, Finland', 172, 270.9, 324.3),
        ('juhani.naskali@utu.fi', 184, 258.5, 336.1),
    ]
    front_matter = [line(text, y1, x1=x1, x2=x2, font_size=9.0) for text, y1, x1, x2 in card_lines]
    return body + front_matter, front_matter[4:7]


def breaks(block: list[Line], page: list[Line]) -> list[bool]:
    """Return whether each line of block except the last is followed by a hard break."""
    layout = build_page_layouts(page)[1]
    return [is_hard_line_break(left, right, layout) for left, right in pairwise(block)]


def journal_reference(next_font_name: str) -> list[Line]:
    """Build a short line in bold whose journal name is also italic, then a line in a font.

    The next line is bold in Body-Bold, and upright in any other font.
    """
    text = 'Journal of Long Names 2014; 4(14): 2823–'
    first = line(text, 100, x2=150.0, font_name='Body-BoldItalic', avg_weight=300.0)
    first.ranges = (InlineRange(0, 21, 'bold'), InlineRange(0, 21, 'italic'))
    first.ranges += (InlineRange(22, len(text), 'bold'),)
    following = 'Supplementary-material-and-identifiers'
    bold = next_font_name == 'Body-Bold'
    second = line(following, 112, font_name=next_font_name, avg_weight=700.0 if bold else 400.0)
    if bold:
        second.ranges = (InlineRange(0, len(following), 'bold'),)
    return [first, second]


class FirstWordWidthTests(unittest.TestCase):
    def test_estimates_width_from_average_character_width(self) -> None:
        self.assertEqual(first_word_width(line('word and more', 0, x2=72.0)), 16.0)

    def test_no_break_space_joins_first_word(self) -> None:
        self.assertEqual(first_word_width(line('p.\u00a0325 more', 0)), 24.0)


class HardLineBreakTests(unittest.TestCase):
    def test_short_lines_with_room_for_the_next_word_break(self) -> None:
        block = [line('RECEIVED 09/04/21', 100), line('ACCEPTED 13/04/21', 112)]

        self.assertEqual(breaks(block, body_column() + block), [True])

    def test_wrapped_full_lines_do_not_break(self) -> None:
        page = body_column()

        self.assertEqual(breaks(page, page), [False] * 5)

    def test_ragged_line_without_room_for_the_next_word_does_not_break(self) -> None:
        # The line ends 40 units before the margin; the next word needs 48.
        block = [line('ragged text ending', 100, x2=180.0), line('Wordthatlong goes on', 112)]

        self.assertEqual(breaks(block, body_column() + block), [False])

    def test_open_sentence_continuing_in_lower_case_does_not_break(self) -> None:
        block = [line('a short line', 100), line('and its continuation', 112)]

        self.assertEqual(breaks(block, body_column() + block), [False])

    def test_hyphenated_word_does_not_break(self) -> None:
        block = [line('a short hyph-', 100), line('Enated word', 112)]

        self.assertEqual(breaks(block, body_column() + block), [False])

    def test_fragments_with_few_letters_or_digits_do_not_break(self) -> None:
        block = [line('(s,f)', 100), line('0 = 2 + x', 112)]

        self.assertEqual(breaks(block, body_column() + block), [False])

    def test_lines_with_enough_digits_break(self) -> None:
        block = [line('2021-06-07.', 100), line('Retrieved from the web', 112)]

        self.assertEqual(breaks(block, body_column() + block), [True])

    def test_right_aligned_inset_lines_with_room_break(self) -> None:
        block = [
            line('Nature loves to hide', 100, x1=140.0, x2=220.0),
            line('Heraclitus of Ephesus', 112, x1=136.0, x2=220.0),
        ]

        self.assertEqual(breaks(block, body_column() + block), [True])

    def test_indented_first_line_is_not_right_aligned(self) -> None:
        block = [
            line(BODY_TEXT[:45], 100, x1=36.0, x2=220.0),
            line('Next words of the paragraph', 112, x2=220.0),
        ]

        self.assertEqual(breaks(block, body_column() + block), [False])

    def test_style_change_after_short_line_breaks(self) -> None:
        # The address would not fit after the first line, but changes style.
        block = [
            line('Laboratory of Space Studies.', 100, x2=150.0),
            line('someone.with.a.long.address@example.org', 112, font_name='Body-Italic'),
        ]

        self.assertEqual(breaks(block, body_column() + block), [True])

    def test_style_change_on_full_line_does_not_break(self) -> None:
        block = [
            line(BODY_TEXT, 100, x2=220.0, font_name='Body-Italic'),
            line('Ordinary text continues here', 112),
        ]

        self.assertEqual(breaks(block, body_column() + block), [False])

    def test_next_line_keeping_the_face_a_short_line_ends_in_does_not_break(self) -> None:
        # The first line is mostly bold italic, so its font and weight differ
        # from the next line, which continues in the bold that ends it.
        block = journal_reference('Body-Bold')

        self.assertEqual(breaks(block, body_column() + block), [False])

    def test_next_line_in_another_face_than_a_short_line_ends_in_breaks(self) -> None:
        block = journal_reference('Body-Regular')

        self.assertEqual(breaks(block, body_column() + block), [True])

    def test_measure_ignores_wider_lines_in_larger_type(self) -> None:
        title = [line('A Title Spanning The Whole Page', 0, x2=500.0, font_size=20.0)] * 3
        block = [
            line('Abstract text that is justified', 100, x2=220.0),
            line('Following text of the abstract', 112, x2=220.0),
        ]

        self.assertEqual(breaks(block, title + body_column() + block), [False])

    def test_measure_ignores_lines_reaching_into_the_next_column(self) -> None:
        # A sidebar in small type beside the body, above a licence footer in
        # the same type that spans both columns.
        right_column = [line(BODY_TEXT, 12 + index * 12, x1=280.0, x2=480.0) for index in range(6)]
        footer = [
            line('Licence footer text', 300 + index * 10, x2=400.0, font_size=8.0)
            for index in range(3)
        ]
        block = [
            line('Shixiao Yu, Department of Ecology,', 100, x2=140.0, font_size=8.0),
            line('Life Sciences/State Key Laboratory of', 110, x2=112.0, font_size=8.0),
            line('Biocontrol, Sun Yat-sen University,', 120, x2=132.0, font_size=8.0),
            line('Guangzhou 510275, China.', 130, x2=138.0, font_size=8.0),
        ]
        page = body_column() + right_column + block + footer

        self.assertEqual(breaks(block, page), [False] * 3)

    def test_lines_reaching_into_the_next_column_measure_each_other(self) -> None:
        right_column = [line(BODY_TEXT, 12 + index * 12, x1=280.0, x2=480.0) for index in range(6)]
        note = [line(BODY_TEXT, 300 + index * 10, x2=500.0, font_size=8.0) for index in range(3)]
        block = [
            line('relative conspecific tree basal area.', 330, x2=400.0, font_size=8.0),
            line('Significant results are shown in boldface type.', 340, font_size=8.0),
        ]
        page = body_column() + right_column + note + block

        self.assertEqual(breaks(block, page), [True])

    def test_hard_line_break_ids_mark_left_lines(self) -> None:
        block = [line('RECEIVED 09/04/21', 100), line('ACCEPTED 13/04/21', 112)]
        page = body_column() + block

        self.assertEqual(hard_line_break_ids(block, build_page_layouts(page)), {id(block[0])})

    def affiliations(self, x2: float) -> list[Line]:
        """Build an affiliation whose superscript pdftext split off, and the next one."""
        return [
            line('1', 99.0, x2=23.0, font_size=6.0),
            line('Institute of Examples, Country', 100, x1=24.0, x2=x2),
            line('2Another Institute of Examples', 112),
        ]

    def test_piece_after_split_off_superscript_is_measured_from_line_start(self) -> None:
        block = self.affiliations(144.0)
        page = body_column() + block

        self.assertEqual(hard_line_break_ids(block, build_page_layouts(page)), {id(block[1])})

    def test_full_piece_after_split_off_superscript_does_not_break(self) -> None:
        block = self.affiliations(218.0)
        page = body_column() + block

        self.assertEqual(hard_line_break_ids(block, build_page_layouts(page)), set())


class LabeledRecordLineBreakTests(unittest.TestCase):
    def breaks_of(self, block: list[Line]) -> set[int]:
        """Return the hard break IDs of a block below a body column."""
        return hard_line_break_ids(block, build_page_layouts(body_column() + block))

    def swatch(self, x1: float = 120.0, labels: int = 4) -> list[Line]:
        """Build a narrow colour record whose lines all reach about as far right."""
        values = ('Hex: #04a635', 'RGB: 4 166 53', 'HSL: 138 95 33', 'CMYK: 64 0 44 35')
        record = [line('Forest Green', 100, x1=x1, x2=x1 + 52.0)]
        for index, value in enumerate(values):
            text = value if index < labels else value.split(': ')[1]
            record.append(line(text, 112 + 12 * index, x1=x1, x2=x1 + 52.0))
        return record

    def test_lines_starting_with_labels_start_new_lines(self) -> None:
        # As the colour palette in cc-style-guide, too narrow for room left.
        block = self.swatch()

        self.assertEqual(self.breaks_of(block), {id(left) for left in block[:-1]})

    def test_label_after_short_wrapped_line_starts_new_line(self) -> None:
        # As the image credits in cc-style-guide, ending in "BY." on its own.
        block = [
            line('Top: Pombeiro, João. Logo. Retrieved from somewhere online.', 100, x2=220.0),
            line('Middle: (2018, May 08). State of the Commons. Licensed under CC', 112, x2=220.0),
            line('BY.', 124),
            line('Bottom: Burg, Sebastiaan ter. (2019, May 09). Global Summit.', 136, x2=220.0),
        ]

        self.assertEqual(self.breaks_of(block), {id(block[0]), id(block[2])})

    def test_too_few_labels_do_not_start_new_lines(self) -> None:
        self.assertEqual(self.breaks_of(self.swatch(labels=2)), set())

    def test_labels_at_differing_left_edges_do_not_start_new_lines(self) -> None:
        block = self.swatch()
        block[2] = replace(block[2], x1=140.0)

        self.assertEqual(self.breaks_of(block), set())

    def test_label_after_word_break_hyphen_does_not_start_new_line(self) -> None:
        block = self.swatch()
        block[1] = replace(block[1], text='Hex: #04a635 hyphen-')

        self.assertNotIn(id(block[1]), self.breaks_of(block))


class ListItemLineBreakTests(unittest.TestCase):
    def test_lines_right_of_item_text_follow_a_break(self) -> None:
        # As cc-style-guide's examples, after a line leaving room for them.
        block = [
            line('• Clauses should be strung together with a hyphen.', 100, x2=180.0),
            line('For example: CC BY-NC-ND', 112, x1=56.0),
            line('wrapped item text', 124, x1=38.0),
        ]
        layouts = build_page_layouts(body_column() + block)

        self.assertEqual(hard_line_break_ids(block, layouts, 38.0), {id(block[0])})
        self.assertEqual(hard_line_break_ids(block, layouts), set())

    def test_continuations_indented_past_item_text_after_full_lines_do_not_break(self) -> None:
        # As in bibliographies whose items wrap onto lines indented past the
        # text after their dash markers.
        block = [
            line('– Anonyme, Un flibustier français dans la mer des', 100, x2=220.0),
            line('Manuscrit inédit du début du siècle publié par', 112, x1=47.0, x2=220.0),
            line('Paris, 1987.', 124, x1=47.0),
        ]
        layouts = build_page_layouts(body_column() + block)

        self.assertEqual(hard_line_break_ids(block, layouts, 30.0), set())

    def test_first_line_is_measured_from_item_text(self) -> None:
        # The marker lines of the list are all short, as in ceur-semtab's
        # dataset items, a name and URL above their description.
        block = [
            line('• Dataset https://doi.org/10.5281', 100, x1=36.0, x2=150.0),
            line('This dataset comprises tables of many kinds', 112, x1=54.0, x2=220.0),
            line('and ends here.', 124, x1=54.0),
        ]
        layouts = build_page_layouts(body_column() + block)

        self.assertEqual(hard_line_break_ids(block, layouts, 54.0), {id(block[0])})
        self.assertEqual(hard_line_break_ids(block, layouts), set())

    def test_hanging_continuations_at_item_text_do_not_break(self) -> None:
        block = [
            line('• An item filling the whole line of its column', 100, x1=36.0, x2=220.0),
            line('and continuing at the text', 112, x1=54.0),
        ]
        layouts = build_page_layouts(body_column() + block)

        self.assertEqual(hard_line_break_ids(block, layouts, 54.5), set())


class CenteredLineLayoutTests(unittest.TestCase):
    def test_centered_short_lines_of_differing_widths_qualify(self) -> None:
        block = card()
        layout = build_page_layouts(card_page(block))[1]

        self.assertTrue(is_centered_line_layout(block, layout))

    def test_equal_widths_do_not_qualify(self) -> None:
        block = [centered('Same width line', 100 + index * 12) for index in range(3)]
        layout = build_page_layouts(card_page(block))[1]

        self.assertFalse(is_centered_line_layout(block, layout))

    def test_left_aligned_ragged_lines_do_not_qualify(self) -> None:
        block = [line('Short', 100), line('Somewhat longer line', 112), line('Medium line', 124)]
        layout = build_page_layouts(card_page(block))[1]

        self.assertFalse(is_centered_line_layout(block, layout))

    def test_two_lines_do_not_qualify(self) -> None:
        block = card()[:2]
        layout = build_page_layouts(card_page(block))[1]

        self.assertFalse(is_centered_line_layout(block, layout))

    def test_lines_filling_most_of_the_column_do_not_qualify(self) -> None:
        block = [
            centered('Centered Prose Of An Abstract Spanning', 100),
            centered('Most Of The Column Width In Lines', 112),
            centered('Of Differing Widths Throughout', 124),
        ]
        layout = build_page_layouts(card_page(block))[1]

        self.assertFalse(is_centered_line_layout(block, layout))

    def test_one_deliberate_break_extends_to_other_line_ends(self) -> None:
        block = card()
        layouts = build_page_layouts(card_page(block))

        # The lower-case continuation stays joined. The lone e-mail address
        # does not count as one.
        self.assertEqual(
            hard_line_break_ids(block, layouts), {id(block[0]), id(block[2]), id(block[3])}
        )

    def test_centered_layout_alone_extends_breaks_to_other_line_ends(self) -> None:
        block = card(name_size=10.0)
        layouts = build_page_layouts(card_page(block))

        # The lower-case continuation stays joined. The lone e-mail address
        # does not count as one.
        self.assertEqual(
            hard_line_break_ids(block, layouts), {id(block[0]), id(block[2]), id(block[3])}
        )

    def test_blocks_not_set_line_by_line_still_need_a_deliberate_break(self) -> None:
        block = [centered('Same width line', 100 + index * 12) for index in range(3)]
        layouts = build_page_layouts(card_page(block))

        self.assertFalse(is_centered_line_layout(block, layouts[1]))
        self.assertEqual(hard_line_break_ids(block, layouts), set())

    def test_centered_front_matter_measured_against_its_body_column(self) -> None:
        page, affiliations = front_matter_page()
        layouts = build_page_layouts(page)
        context = layouts[1].context
        extents = [(item.x1, item.x2) for item in affiliations]

        self.assertEqual(len(context.columns), 2)
        self.assertEqual(centered_layout_column(extents, context), context.columns[0])
        self.assertTrue(is_centered_line_layout(affiliations, layouts[1]))

    def test_centered_front_matter_keeps_its_line_breaks(self) -> None:
        page, affiliations = front_matter_page()
        layouts = build_page_layouts(page)

        self.assertEqual(
            hard_line_break_ids(affiliations, layouts),
            {id(affiliations[0]), id(affiliations[1])},
        )

    def test_no_column_spanning_centered_lines_gives_no_layout(self) -> None:
        page, affiliations = front_matter_page()
        context = PageContext(9.0, None, 0, (ColumnContext(20.0, 100.0, 6),), ())
        layout = PageLayout(context, tuple(page))
        extents = [(item.x1, item.x2) for item in affiliations]

        self.assertIsNone(centered_layout_column(extents, context))
        self.assertFalse(is_centered_line_layout(affiliations, layout))

    def test_centered_card_straddling_two_columns_keeps_its_layout(self) -> None:
        # The middle author card of ceur-elearning-system-datenbanken.
        card_lines = [
            line('Pia-Katharina Habekost', 100, x1=241.8, x2=368.0, font_size=12.0),
            line('Hochschule Harz', 112, x1=266.9, x2=342.8, font_size=10.0),
            line('Friedrichstraße 57-59', 124, x1=257.4, x2=352.3, font_size=10.0),
            line('38855 Wernigerode', 136, x1=261.1, x2=348.6, font_size=10.0),
            line('u36775@hs-harz.de', 148, x1=250.6, x2=359.1, font_size=12.0),
        ]
        context = PageContext(
            9.0,
            None,
            0,
            (ColumnContext(53.8, 292.9, 44), ColumnContext(316.8, 555.9, 55)),
            (),
        )
        layout = PageLayout(context, tuple(card_lines))
        extents = [(item.x1, item.x2) for item in card_lines]

        self.assertIsNone(centered_layout_column(extents, context))
        self.assertTrue(is_centered_line_layout(card_lines, layout))


VERSE = [
    'Open the borders, open them wide.',
    'Be open to all who suffer pain.',
    'So it has always been,',
    'so the spirit of old remains.',
]


def verse(top: float = 90.0, *, x2: float | None = None, font_size: float = 9.0) -> list[Line]:
    """Build lines of verse in smaller type, inset 15 units from the body margin."""
    return [
        line(text, top + index * 11, x1=35.0, x2=x2, font_size=font_size)
        for index, text in enumerate(VERSE)
    ]


def passages(page: list[Line]) -> dict[int, int]:
    return line_by_line_passages(build_page_layouts(page))


class LineByLinePassageTests(unittest.TestCase):
    def test_inset_verse_in_smaller_type_is_a_passage(self) -> None:
        stanza = verse()
        page = body_column() + stanza + body_column(top=140.0, count=3)

        self.assertEqual(passages(page), {id(line_obj): id(stanza[0]) for line_obj in stanza})

    def test_gap_separates_stanzas(self) -> None:
        first, second = verse(), verse(top=148.0)
        page = body_column() + first + second + body_column(top=200.0, count=3)

        found = passages(page)
        self.assertEqual({found[id(line_obj)] for line_obj in first}, {id(first[0])})
        self.assertEqual({found[id(line_obj)] for line_obj in second}, {id(second[0])})

    def test_wrapped_inset_prose_is_not_a_passage(self) -> None:
        page = body_column() + verse(x2=220.0) + body_column(top=140.0, count=3)

        self.assertEqual(passages(page), {})

    def test_inset_lines_in_body_type_are_not_a_passage(self) -> None:
        # Such lines might start indented paragraphs instead.
        page = body_column() + verse(font_size=10.0) + body_column(top=150.0, count=3)

        self.assertEqual(passages(page), {})

    def test_text_must_resume_after_a_passage(self) -> None:
        self.assertEqual(passages(body_column() + verse()), {})

    def test_passage_lines_form_a_block_of_their_own(self) -> None:
        stanza = verse()
        before, after = body_column(), body_column(top=140.0, count=3)
        page = before + stanza + after

        groups = segment_lines(page, passage_lines=passages(page))

        self.assertIn(stanza, groups)

    def test_passage_breaks_lines_continuing_a_sentence_in_lower_case(self) -> None:
        stanza = verse()
        layouts = build_page_layouts(body_column() + stanza + body_column(top=140.0, count=3))

        self.assertEqual(
            hard_line_break_ids(stanza, layouts, passage=True),
            {id(stanza[0]), id(stanza[1]), id(stanza[2])},
        )

    def test_passage_measure_reaches_as_far_right_as_it_is_inset(self) -> None:
        # Only the verse itself starts at its left edge, so the longest line
        # would bound the measure without knowing that it forms a passage.
        stanza = verse()
        layouts = build_page_layouts(body_column() + stanza + body_column(top=140.0, count=3))

        self.assertEqual(hard_line_break_ids(stanza, layouts), set())
        self.assertIn(id(stanza[1]), hard_line_break_ids(stanza, layouts, passage=True))


class HardLineBreakTextTests(unittest.TestCase):
    def test_marker_keeps_hyphenated_words_apart(self) -> None:
        block = [line('Smith-', 100), line('Jones Ltd.', 112)]
        page = PageNumber(1, None)

        fragments = build_page_fragments(block, {1: page}, Counter(), set(), set(), {id(block[0])})

        self.assertEqual(join_fragments(fragments).text, f'Smith-{HARD_LINE_BREAK}\nJones Ltd.')

    def test_markers_render_as_backslashes(self) -> None:
        page = PageNumber(1, None)
        blocks = [
            Paragraph(f'RECEIVED{HARD_LINE_BREAK}\nACCEPTED', page, page),
            BlockQuote(f'Quote{HARD_LINE_BREAK}\nAuthor', page, page),
        ]
        output = io.StringIO()

        markdown_to_text(blocks, output)

        self.assertEqual(output.getvalue(), 'RECEIVED\\\nACCEPTED\n\n> Quote\\\n> Author\n')

    def test_heading_whitespace_collapse_removes_markers(self) -> None:
        collapsed = collapse_annotated_whitespace(AnnotatedText(f'Title{HARD_LINE_BREAK}\nPart'))
        page = PageNumber(1, None)
        output = io.StringIO()

        markdown_to_text([Heading(collapsed.text, page, page)], output)

        self.assertEqual(output.getvalue(), '# Title Part\n')


if __name__ == '__main__':
    unittest.main()
