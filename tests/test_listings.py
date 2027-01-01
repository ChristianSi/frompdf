import io
import unittest

from frompdf.blocks import lines_to_markdown_blocks
from frompdf.listings import find_listings
from frompdf.models import InlineRange, Line, Listing, PageNumber, Paragraph, Word
from frompdf.output import markdown_to_text

CHAR_WIDTH = 5.0
NUMBER_RIGHT = 50.0
TEXT_X = 60.0
LEVEL_STEP = 15.0


def line(text: str, y1: float, x1: float, *, size: float = 10.0, page_no: int = 1) -> Line:
    """Build a line whose words are 5 units per character."""
    words: list[Word] = []
    position = 0
    for word in text.split(' '):
        start = x1 + position * CHAR_WIDTH
        words.append(Word(position, position + len(word), start, start + len(word) * CHAR_WIDTH))
        position += len(word) + 1
    return Line(
        text=text,
        page_no=page_no,
        block_no=1,
        line_no_on_page=int(y1),
        font_size=size,
        x1=x1,
        y1=y1,
        x2=words[-1].x2,
        y2=y1 + size,
        rel_x=None,
        rel_y=None,
        avg_weight=400.0,
        font_name='Body-Regular',
        words=tuple(words),
        second_word_x1=words[1].x1 if len(words) > 1 else None,
    )


def numbered(
    label: str, text: str, y1: float, level: float = 0, *, size: float = 10.0, page_no: int = 1
) -> Line:
    """Build a line with a right-aligned number and text at a level of indentation."""
    shift = TEXT_X + level * LEVEL_STEP
    content = line(text, y1, shift, size=size, page_no=page_no)
    number_x1 = NUMBER_RIGHT - len(label) * CHAR_WIDTH
    offset = len(label) + 1
    content.words = (
        Word(0, len(label), number_x1, NUMBER_RIGHT),
        *(Word(w.start + offset, w.end + offset, w.x1, w.x2) for w in content.words),
    )
    content.text = f'{label} {text}'
    content.x1 = number_x1
    content.second_word_x1 = shift
    return content


def program(page_no: int = 1, size: float = 10.0, top: float = 100.0) -> list[Line]:
    """Build a listing of six lines at three levels."""
    rows = [
        ('while true do', 0),
        ('receive a message', 1),
        ('if q = 0 then', 1),
        ('break', 2),
        ('send a message', 1),
        ('return Leader', 0),
    ]
    return [
        numbered(str(index), text, top + index * 12, level, size=size, page_no=page_no)
        for index, (text, level) in enumerate(rows, start=1)
    ]


def listing_text(lines: list[Line]) -> str:
    """Return the text of all lines recognized as listings."""
    return find_listings(lines).text(lines)


class ListingTests(unittest.TestCase):
    def test_keeps_numbers_and_indentation(self) -> None:
        self.assertEqual(
            listing_text(program()),
            '1 while true do\n'
            '2     receive a message\n'
            '3     if q = 0 then\n'
            '4         break\n'
            '5     send a message\n'
            '6 return Leader',
        )

    def test_leaves_out_surrounding_text(self) -> None:
        before = line('Algorithm 1 Election', 90, 40)
        after = line('This process then enters the next phase', 190, 40)
        found = find_listings([before, *program(), after]).first_line
        self.assertEqual(len(found), 6)
        self.assertNotIn(id(before), found)
        self.assertNotIn(id(after), found)

    def test_includes_lines_without_numbers(self) -> None:
        lines = program()
        for following in lines[3:]:
            assert following.y1 is not None and following.y2 is not None
            following.y1 += 12
            following.y2 += 12
        lines.insert(3, line('2 messages later */', 148, TEXT_X + LEVEL_STEP))
        lines.append(line('or nothing', 196, TEXT_X + 8))
        rows = listing_text(lines).split('\n')
        self.assertEqual(rows[3], '      2 messages later */')
        self.assertEqual(rows[-2:], ['6 return Leader', '    or nothing'])

    def test_aligns_numbers_with_colons_and_keeps_blank_lines(self) -> None:
        lines = [
            numbered(f'{number}:', f'step {number}', 100 + number * 12, number % 2)
            for number in range(8, 14)
        ]
        lines[2] = line('10:', 220, NUMBER_RIGHT - 15, size=6.0)
        rows = listing_text(lines).split('\n')
        self.assertEqual(rows[:3], [' 8: step 8', ' 9:     step 9', '10:'])

    def test_joins_pieces_and_marks_scripts(self) -> None:
        lines = program()
        lines[1].text = '2 send xi'
        lines[1].ranges = (InlineRange(8, 9, 'sub'),)
        lines[1].x2 = 110.0
        lines.insert(2, line('// comment', 124, 300))
        self.assertIn('\n2     send x_i // comment\n', listing_text(lines))

    def test_rejects_few_lines(self) -> None:
        self.assertEqual(listing_text(program()[:4]), '')

    def test_rejects_entries_sharing_one_left_edge(self) -> None:
        lines = [numbered(str(n), f'Entry number {n}', 100 + n * 12) for n in range(1, 12)]
        self.assertEqual(listing_text(lines), '')

    def test_rejects_centered_entries(self) -> None:
        lines = [
            numbered(str(n), 'entry', 100 + n * 12, level)
            for n, level in enumerate((1.0, 0.0, 2.1, 0.7, 1.6, 2.8), start=1)
        ]
        self.assertEqual(listing_text(lines), '')

    def test_rejects_manuscript_with_line_numbers(self) -> None:
        full = 'the quick brown fox jumps over the lazy dog again'
        lines = [
            numbered(str(n), full[3:] if n in (4, 8) else full, 100 + n * 12, n in (4, 8))
            for n in range(1, 12)
        ]
        self.assertEqual(listing_text(lines), '')

    def test_rejects_numbers_out_of_sequence(self) -> None:
        lines = program()
        lines[2].text = '7 if q = 0 then'
        self.assertEqual(listing_text(lines), '')

    def test_continues_on_next_page_as_group_of_its_own(self) -> None:
        lines = program()
        for index, line_obj in enumerate(lines[3:]):
            line_obj.page_no = 2
            line_obj.y1 = 20.0 + index * 12
        found = find_listings(lines)
        self.assertEqual(set(found.first_line.values()), {id(lines[0]), id(lines[3])})
        self.assertEqual(
            found.text(lines[3:]), '4         break\n5     send a message\n6 return Leader'
        )


class ListingBlockTests(unittest.TestCase):
    def test_small_listing_at_page_bottom_is_no_footnote(self) -> None:
        text = 'This sentence of body text fills the line up to its right margin here'
        body = [line(text, 20 + n * 12, 40) for n in range(8)]
        lines = [*body, *program(size=8.0, top=500.0)]
        blocks = lines_to_markdown_blocks(lines, {1: PageNumber(1, None)})
        self.assertEqual([type(block) for block in blocks], [Paragraph, Listing])


class ListingOutputTests(unittest.TestCase):
    def render(self, text: str, page_markers: bool = False) -> str:
        page = PageNumber(5, '51:5')
        output = io.StringIO()
        markdown_to_text([Listing(text, page, page)], output, page_markers)
        return output.getvalue()

    def test_text_is_fenced_without_escapes(self) -> None:
        self.assertEqual(self.render('1 a * b * c'), '```\n1 a * b * c\n```\n')

    def test_fence_is_longer_than_backticks_in_the_text(self) -> None:
        self.assertEqual(self.render('1 ```'), '````\n1 ```\n````\n')

    def test_page_marker_precedes_the_fence(self) -> None:
        self.assertEqual(self.render('1 a', True), '[[PAGE:5|VISIBLE:51:5]]\n\n```\n1 a\n```\n')
