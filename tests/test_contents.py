import unittest

from frompdf.blocks import detect_headings
from frompdf.contents import contents_break_ids, find_contents_lines, page_reference_start
from frompdf.models import Heading, Line, PageNumber, Paragraph, Word

CHAR_WIDTH = 5.0
REFERENCE_X = 300.0


def line(
    text: str,
    y1: float,
    *,
    x1: float = 40.0,
    reference: str = '',
    reference_x: float = REFERENCE_X,
    page_no: int = 1,
) -> Line:
    """Build a line whose words are 5 units per character, with a reference set apart."""
    words: list[Word] = []
    position = 0
    x = x1
    for word in text.split(' '):
        words.append(Word(position, position + len(word), x, x + len(word) * CHAR_WIDTH))
        position += len(word) + 1
        x += (len(word) + 1) * CHAR_WIDTH
    full_text = text
    if reference:
        full_text = f'{text} {reference}'
        x = reference_x
        for word in reference.split(' '):
            words.append(Word(position, position + len(word), x, x + len(word) * CHAR_WIDTH))
            position += len(word) + 1
            x += (len(word) + 1) * CHAR_WIDTH
    return Line(
        text=full_text,
        page_no=page_no,
        block_no=1,
        line_no_on_page=int(y1),
        font_size=10.0,
        x1=x1,
        y1=y1,
        x2=words[-1].x2,
        y2=y1 + 10.0,
        rel_x=None,
        rel_y=None,
        avg_weight=400.0,
        font_name='Body-Regular',
        words=tuple(words),
    )


def texts(line_list: list[Line]) -> list[str]:
    """Return the texts of the lines recognized as tables of contents."""
    found = find_contents_lines(line_list)
    return [line_obj.text for line_obj in line_list if id(line_obj) in found]


def cc_contents() -> list[Line]:
    """Build a table of contents as in cc-style-guide, below its title and above body text."""
    return [
        line('Table of Contents', 10),
        line('Introduction', 40, reference='3 - 4'),
        line('Mood Board', 60, reference='5'),
        line('Logo(s)', 80, x1=60.0),
        line('Publications Style', 100, reference='9 - 14'),
        line('Tone', 120, x1=60.0),
        line('Abbreviations', 140, x1=60.0),
    ]


class PageReferenceTests(unittest.TestCase):
    def test_reference_set_apart_starts_column(self) -> None:
        self.assertEqual(page_reference_start(line('Introduction', 0, reference='3 - 4')), 300.0)

    def test_number_ending_prose_is_no_reference(self) -> None:
        self.assertIsNone(page_reference_start(line('as published in 2019', 0)))

    def test_number_without_words_before_it_is_no_reference(self) -> None:
        self.assertIsNone(page_reference_start(line('1 0', 0, reference='48')))


class ContentsTests(unittest.TestCase):
    def test_recognizes_entries_and_following_section_entries(self) -> None:
        self.assertEqual(
            texts(cc_contents()),
            [
                'Introduction 3 - 4',
                'Mood Board 5',
                'Logo(s)',
                'Publications Style 9 - 14',
                'Tone',
                'Abbreviations',
            ],
        )

    def test_stops_at_line_starting_elsewhere(self) -> None:
        page = [*cc_contents(), line('Body text resumes here', 160, x1=20.0)]

        self.assertNotIn('Body text resumes here', texts(page))

    def test_too_few_entries_are_no_contents(self) -> None:
        self.assertEqual(texts(cc_contents()[:4]), [])

    def test_references_out_of_column_are_no_contents(self) -> None:
        page = cc_contents()
        page[2] = line('Mood Board', 60, reference='5', reference_x=360.0)

        self.assertEqual(texts(page), [])

    def test_line_reaching_the_column_between_entries_rules_out_contents(self) -> None:
        page = cc_contents()
        page[3] = line('A long line of ordinary prose reaching into the column', 80)

        self.assertEqual(texts(page), [])

    def test_contents_stay_on_their_page(self) -> None:
        page = [*cc_contents(), line('Writing Tips', 20, x1=60.0, page_no=2)]

        self.assertNotIn('Writing Tips', texts(page))

    def test_breaks_after_each_entry(self) -> None:
        page = cc_contents()[1:4]

        self.assertEqual(contents_break_ids(page), {id(page[0]), id(page[1])})


class ContentsHeadingTests(unittest.TestCase):
    def test_contents_in_large_type_are_no_heading(self) -> None:
        page = PageNumber(1, None)
        blocks = [Paragraph('Introduction 3 - 4', page, page, font_size=15) for _ in range(2)]

        converted = detect_headings(blocks, 10, 400, contents_indices={1})

        self.assertIsInstance(converted[0], Heading)
        self.assertIsInstance(converted[1], Paragraph)


if __name__ == '__main__':
    unittest.main()
