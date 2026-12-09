import io
import unittest
from typing import cast

from frompdf.escaping import link_destination
from frompdf.lines import line_link_ranges
from frompdf.links import (
    LinkArea,
    is_external_target,
    resolve_links,
    runs_of_targets,
    shows_target,
    trimmed_link_text,
)
from frompdf.models import (
    InlineRange,
    LinkRange,
    PageNumber,
    Paragraph,
    Table,
    TableCell,
    TextFragment,
)
from frompdf.output import markdown_to_text
from frompdf.scripts import AnnotatedText
from frompdf.text_extraction import Line as PdfTextLine

URI = 'https://example.org/page'


def link(start: int, end: int, target: str = URI) -> LinkRange:
    return LinkRange(start, end, 'link', target)


def rendered(text: str, *ranges: InlineRange, fragments: list[TextFragment] | None = None) -> str:
    page = PageNumber(raw=1, visible=None)
    block = Paragraph(text, page, page, ranges=ranges, fragments=fragments or [])
    output = io.StringIO()
    markdown_to_text([block], output, page_markers=bool(fragments))
    return output.getvalue().rstrip('\n')


class LinkTargetTests(unittest.TestCase):
    def test_only_absolute_uris_outside_the_pdf_are_external(self) -> None:
        for uri in ('https://example.org/', 'http://x.org', 'mailto:a@b.org', 'ftp://x.org/f'):
            with self.subTest(uri):
                self.assertTrue(is_external_target(uri))
        for uri in ('page.html', '#section', '../other.pdf', 'javascript:print()', 'file:///x'):
            with self.subTest(uri):
                self.assertFalse(is_external_target(uri))

    def test_text_shows_its_target_without_scheme_www_resolver_or_trailing_slash(self) -> None:
        for text, target in (
            ('flickr.com/photos/x/', 'https://www.flickr.com/photos/x/'),
            ('https://example.org', 'https://example.org/'),
            ('sg.ayudas@fega.es', 'mailto:sg.ayudas@fega.es'),
            ('10.1145/3588689', 'http://dx.doi.org/10.1145/3588689'),
            ('doi:10.1145/3588689', 'https://doi.org/10.1145/3588689'),
            ('example.org/[p]/ {z}', 'https://example.org/%5bp%5d/%20%7bz%7d'),
            ('https://example.org/a-\nb', 'https://example.org/a-b'),
        ):
            with self.subTest(text):
                self.assertTrue(shows_target(text, target))

    def test_other_text_does_not_show_its_target(self) -> None:
        for text, target in (
            ('here', 'https://example.org/'),
            ('https://example.org/wms', 'https://example.org/wms?request=GetCapabilities'),
            ('example.org', 'https://example.com'),
            ('', 'https://example.org/'),
        ):
            with self.subTest(text):
                self.assertFalse(shows_target(text, target))

    def test_destinations_with_spaces_or_brackets_use_angle_brackets(self) -> None:
        self.assertEqual(link_destination(URI), URI)
        self.assertEqual(link_destination('https://x.org/a_(b)'), '<https://x.org/a_(b)>')
        self.assertEqual(link_destination('a b<c>'), '<a b\\<c\\>>')


class LinkTextTests(unittest.TestCase):
    def test_trims_punctuation_and_unmatched_or_enclosing_brackets(self) -> None:
        for text, expected in (
            (' here. ', 'here'),
            ('Visor SIGPAC Nacional:', 'Visor SIGPAC Nacional'),
            ('(online | PDF)', 'online | PDF'),
            ('(https://example.org/wms).', 'https://example.org/wms'),
            ('“Policies”', 'Policies'),
            ('Policies”', 'Policies'),
        ):
            with self.subTest(text):
                start, end = trimmed_link_text(text, 0, len(text))
                self.assertEqual(text[start:end], expected)

    def test_keeps_brackets_with_counterparts_within_the_link(self) -> None:
        for text in ('Commons (CC BY 4.0)', '(a) and (b)', 'Point_of_view_(philosophy)'):
            with self.subTest(text):
                self.assertEqual(trimmed_link_text(text, 0, len(text)), (0, len(text)))

    def test_targets_of_characters_become_runs_joined_within_words(self) -> None:
        text = 'see wp-content here  and there'
        targets = {4: URI, 5: URI, 7: URI, 8: URI, 15: URI, 16: URI, 26: URI}

        self.assertEqual(runs_of_targets(text, targets), [link(4, 9), link(15, 17), link(26, 27)])

    def test_runs_of_different_targets_stay_apart(self) -> None:
        self.assertEqual(
            runs_of_targets('ab', {0: URI, 1: 'https://other.org/'}),
            [link(0, 1), link(1, 2, 'https://other.org/')],
        )

    def test_characters_centered_in_link_areas_carry_their_targets(self) -> None:
        chars = [
            {'char': char, 'bbox': [5.0 * index, 0.0, 5.0 * index + 4.0, 8.0]}
            for index, char in enumerate(' see here.')
        ]
        line_dict = {
            'bbox': [0.0, 0.0, 50.0, 8.0],
            'spans': [{'text': ' see here.', 'chars': chars}],
        }
        # The area covers `here` and reaches just into the period's box.
        areas = [LinkArea(((24.0, -1.0, 46.0, 9.0),), URI)]

        self.assertEqual(line_link_ranges(cast(PdfTextLine, line_dict), areas), (link(5, 9),))
        self.assertEqual(line_link_ranges(cast(PdfTextLine, line_dict), []), ())


class ResolveLinkTests(unittest.TestCase):
    def test_merges_pieces_broken_across_lines(self) -> None:
        value = AnnotatedText('read “Effective\nUse of Color” now', (link(6, 15), link(16, 28)))

        self.assertEqual(resolve_links(value), [link(6, 28)])

    def test_drops_links_showing_their_targets_or_without_letters(self) -> None:
        value = AnnotatedText(
            'from: example.org/page. See ...',
            (link(6, 23), link(28, 31)),
        )

        self.assertEqual(resolve_links(value), [])

    def test_splits_links_at_markers_and_partly_covered_scripts(self) -> None:
        value = AnnotatedText('a long link2', (link(0, 11), InlineRange(10, 12, 'sup')))

        self.assertEqual(resolve_links(value, {2}), [link(0, 1), link(2, 10)])


class LinkRenderingTests(unittest.TestCase):
    def test_renders_links_within_text(self) -> None:
        self.assertEqual(rendered('download it here.', link(12, 17)), f'download it [here]({URI}).')

    def test_emphasis_within_or_around_links_nests(self) -> None:
        self.assertEqual(
            rendered('see here', link(4, 8), InlineRange(4, 8, 'bold')), f'see [**here**]({URI})'
        )
        self.assertEqual(
            rendered('see the page now', link(8, 12), InlineRange(0, 16, 'italic')),
            f'*see the [page]({URI}) now*',
        )

    def test_emphasis_sharing_an_edge_with_a_link_is_split_there(self) -> None:
        self.assertEqual(
            rendered('Open Access', link(5, 11), InlineRange(0, 11, 'bold')),
            f'**Open** [**Access**]({URI})',
        )

    def test_escapes_brackets_in_link_text_and_exclamation_marks_before_links(self) -> None:
        self.assertEqual(
            rendered('wow!see [sic] here', link(4, 18)), f'wow\\![see \\[sic\\] here]({URI})'
        )
        self.assertEqual(rendered('see [sic] here'), 'see [sic] here')

    def test_links_spanning_pages_are_split_at_page_markers(self) -> None:
        first, second = PageNumber(raw=1, visible=None), PageNumber(raw=2, visible=None)
        fragments = [
            TextFragment('a long', first, ranges=(link(2, 6),)),
            TextFragment('link', second, ' ', ranges=(link(0, 4),)),
        ]

        self.assertEqual(
            rendered('', fragments=fragments),
            f'[[PAGE:1]]a [long]({URI}) [[PAGE:2]][link]({URI})',
        )

    def test_renders_links_in_table_cells(self) -> None:
        page = PageNumber(raw=1, visible=None)
        cells = [
            TableCell(0, 0, text='Name'),
            TableCell(1, 0, text='see here', ranges=(link(4, 8, 'https://x.org/a|b'),)),
        ]
        table = Table('', page, page, row_count=2, column_count=1, cells=cells)
        output = io.StringIO()

        markdown_to_text([table], output)

        self.assertEqual(
            output.getvalue(),
            '| Name                           |\n'
            '| ------------------------------ |\n'
            '| see [here](https://x.org/a\\|b) |\n',
        )


if __name__ == '__main__':
    unittest.main()
