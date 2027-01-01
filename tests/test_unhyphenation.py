import unittest
from collections import Counter
from dataclasses import replace

from frompdf.blocks import lines_to_markdown_blocks
from frompdf.models import InlineRange, Line, PageNumber
from frompdf.scripts import AnnotatedText
from frompdf.unhyphenation import (
    document_coordination_tokens,
    document_mixed_case_words,
    document_word_counts,
    spelling_evidence_text,
    unhyphenate_annotated_lines,
    unhyphenate_block_lines,
)


def resolve(lines: list[str], evidence: str = '') -> str:
    """Resolve a synthetic block using its lines and separate document evidence."""
    evidence_lines = [evidence]
    all_lines = [*lines, *evidence_lines]
    return unhyphenate_block_lines(
        lines,
        document_word_counts(all_lines),
        document_mixed_case_words(all_lines),
        document_coordination_tokens(all_lines),
    )


def text_line(text: str, block_no: int, line_no: int) -> Line:
    """Build a minimally positioned synthetic line."""
    return Line(
        text=text,
        page_no=1,
        block_no=block_no,
        line_no_on_page=line_no,
        font_size=10.0,
        x1=20.0,
        y1=float(line_no * 12),
        x2=200.0,
        y2=float(line_no * 12 + 10),
        rel_x=0.0,
        rel_y=12.0,
        avg_weight=400.0,
    )


class DocumentEvidenceTests(unittest.TestCase):
    def test_learns_coordination_tokens_only_from_same_line_patterns(self) -> None:
        tokens = document_coordination_tokens(
            [
                'Korrektur- und Abfragemöglichkeiten',
                'middle- and upper-income',
                'Aufgaben-',
                'oder Challenge-bezogen',
            ]
        )

        self.assertEqual(tokens, {'and', 'und'})

    def test_unhyphenated_document_form_wins_case_insensitively(self) -> None:
        result = resolve(
            ['This prevents dis-', 'crimination in licensing.'],
            evidence='DISCRIMINATION',
        )

        self.assertEqual(result, 'This prevents discrimination\nin licensing.')

    def test_hyphenated_document_form_wins(self) -> None:
        result = resolve(
            ['A 2-edge-', 'connected network is required.'],
            evidence='2-edge-connected',
        )

        self.assertEqual(result, 'A 2-edge-connected\nnetwork is required.')

    def test_more_frequent_form_wins(self) -> None:
        evidence = 'nonprofit nonprofit non-profit'

        self.assertEqual(
            resolve(['A non-', 'profit organization'], evidence), 'A nonprofit\norganization'
        )

    def test_frequency_tie_keeps_hyphen(self) -> None:
        evidence = 'nonprofit non-profit'

        self.assertEqual(
            resolve(['A non-', 'profit organization'], evidence),
            'A non-profit\norganization',
        )

    def test_exact_evidence_precedes_capitalization_fallback(self) -> None:
        result = resolve(['Visit the Online-', 'Shop today.'], evidence='OnlineShop')

        self.assertEqual(result, 'Visit the OnlineShop\ntoday.')

    def test_case_folded_evidence_does_not_override_capitalization_fallback(self) -> None:
        result = resolve(
            ['the Konsent-', 'Prinzip requires consent'],
            evidence='Konsentprinzip',
        )

        self.assertEqual(result, 'the Konsent-Prinzip\nrequires consent')

    def test_exact_mixed_case_evidence_removes_hyphen_before_capital(self) -> None:
        result = resolve(['the Java-', 'Script runtime'], evidence='JavaScript')

        self.assertEqual(result, 'the JavaScript\nruntime')

    def test_elided_word_does_not_hide_document_evidence(self) -> None:
        result = resolve(
            ["avaient abandonné l'anthropopha-", 'gie et'],
            evidence='anthropophagie',
        )

        self.assertEqual(result, "avaient abandonné l'anthropophagie\net")

    def test_elided_word_with_typographic_apostrophe_is_stripped(self) -> None:
        result = resolve(['les accusations d’an-', 'thropophagie'], evidence="l'anthropophagie")

        self.assertEqual(result, 'les accusations d’anthropophagie')

    def test_elided_word_does_not_prevent_default_removal(self) -> None:
        self.assertEqual(resolve(["lors de l'expé-", 'dition']), "lors de l'expédition")

    def test_elided_word_keeps_hyphenated_evidence(self) -> None:
        self.assertEqual(
            resolve(["c'est-", 'à-dire la même'], evidence="c'est-à-dire"),
            "c'est-à-dire\nla même",
        )

    def test_dictionary_keeps_internal_hyphens_and_ignores_surrounding_punctuation(self) -> None:
        counts = document_word_counts(['(E-Learning-Systeme), E‑Learning‑Systeme!'])

        self.assertEqual(counts, Counter({'e-learning-systeme': 2}))

    def test_superscript_suffix_is_separated_from_spelling_evidence(self) -> None:
        value = AnnotatedText(
            'Open-Science-Bewegung81 oder',
            (InlineRange(21, 22, 'sup'), InlineRange(22, 23, 'sup')),
        )

        counts = document_word_counts([spelling_evidence_text(value)])

        self.assertEqual(counts, Counter({'open-science-bewegung': 1, 'oder': 1}))
        self.assertEqual(value.text, 'Open-Science-Bewegung81 oder')

    def test_spelling_evidence_preserves_unannotated_digits(self) -> None:
        self.assertEqual(spelling_evidence_text(AnnotatedText('COVID19')), 'COVID19')

    def test_all_script_text_is_excluded_without_joining_surrounding_words(self) -> None:
        cases = [
            (
                AnnotatedText('GaV4S8', (InlineRange(3, 4, 'sub'), InlineRange(5, 6, 'sub'))),
                Counter({'gav': 1, 's': 1}),
            ),
            (AnnotatedText('32nd', (InlineRange(2, 4, 'sup'),)), Counter({'32': 1})),
            (AnnotatedText('x2y', (InlineRange(1, 2, 'sup'),)), Counter({'x': 1, 'y': 1})),
            (AnnotatedText('wordabc', (InlineRange(4, 7, 'sub'),)), Counter({'word': 1})),
        ]
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(document_word_counts([spelling_evidence_text(value)]), expected)

    def test_scripted_document_evidence_overrides_internal_hyphen_fallback(self) -> None:
        lines = [
            text_line('Open-Science-Bewe-', block_no=1, line_no=1),
            text_line('gung und mehr.', block_no=1, line_no=2),
            text_line('Open-Science-Bewegung81 oder', block_no=2, line_no=3),
        ]
        lines[-1].ranges = (InlineRange(21, 22, 'sup'), InlineRange(22, 23, 'sup'))

        blocks = lines_to_markdown_blocks(lines, {1: PageNumber(raw=1, visible=None)})

        self.assertEqual(blocks[0].text, 'Open-Science-Bewegung\nund mehr.')
        self.assertEqual(blocks[1].text, lines[-1].text)
        self.assertEqual(blocks[1].ranges, lines[-1].ranges)

    def test_dictionary_does_not_join_words_across_arbitrary_punctuation(self) -> None:
        counts = document_word_counts(['foo/bar'])

        self.assertNotIn('foobar', counts)
        self.assertEqual(counts, Counter({'foo': 1, 'bar': 1}))


class FallbackHeuristicTests(unittest.TestCase):
    def test_other_internal_hyphens_keep_boundary_hyphen(self) -> None:
        self.assertEqual(
            resolve(['Top-down-', 'Entscheidungen helfen.']),
            'Top-down-Entscheidungen\nhelfen.',
        )

    def test_initial_capital_keeps_boundary_hyphen(self) -> None:
        self.assertEqual(resolve(['anti-', 'American rhetoric']), 'anti-American\nrhetoric')

    def test_all_caps_word_does_not_trigger_capital_rule(self) -> None:
        self.assertEqual(resolve(['DIS-', 'CRIMINATION']), 'DISCRIMINATION')

    def test_digit_keeps_boundary_hyphen(self) -> None:
        self.assertEqual(resolve(['COVID-', '19 restrictions']), 'COVID-19\nrestrictions')

    def test_other_nonletter_keeps_boundary_hyphen(self) -> None:
        self.assertEqual(resolve(['C++-', 'api bindings']), 'C++-api\nbindings')

    def test_single_letter_keeps_boundary_hyphen(self) -> None:
        self.assertEqual(resolve(['the g-', 'tensor changes']), 'the g-tensor\nchanges')

    def test_single_letter_keeps_hyphen_against_joined_evidence(self) -> None:
        self.assertEqual(resolve(['an e-', 'mail'], 'email'), 'an e-mail')

    def test_single_letter_soft_hyphen_is_removed(self) -> None:
        self.assertEqual(resolve(['a­', 'part']), 'apart')

    def test_default_removes_boundary_hyphen(self) -> None:
        self.assertEqual(
            resolve(['code modifica-', 'tions are allowed']),
            'code modifications\nare allowed',
        )

    def test_soft_hyphen_is_removed_without_other_evidence(self) -> None:
        self.assertEqual(resolve(['modifica\u00ad', 'tions']), 'modifications')

    def test_nonbreaking_hyphen_is_kept_without_other_evidence(self) -> None:
        self.assertEqual(resolve(['word\u2011', 'part']), 'word\u2011part')


class CompoundPartTests(unittest.TestCase):
    def test_counts_parts_of_compounds_and_adjacent_pairs(self) -> None:
        counts = document_word_counts(['christlich-anarchistischen Top-Down-Ansatz'])

        self.assertEqual(
            counts.part_counts,
            Counter(
                {
                    'christlich': 1,
                    'anarchistischen': 1,
                    'christlich-anarchistischen': 1,
                    'top': 1,
                    'down': 1,
                    'ansatz': 1,
                    'top-down': 1,
                    'down-ansatz': 1,
                }
            ),
        )

    def test_joined_parts_at_the_boundary_remove_the_hyphen(self) -> None:
        self.assertEqual(
            resolve(['eine UNESCO-Kon-', 'ferenz in Paris'], 'die Konferenz'),
            'eine UNESCO-Konferenz\nin Paris',
        )

    def test_parts_of_other_compounds_count_as_evidence(self) -> None:
        self.assertEqual(
            resolve(['ein christ-', 'lich-anarchistischer Pfarrer'], 'christlich-pazifistisch'),
            'ein christlich-anarchistischer\nPfarrer',
        )

    def test_hyphenated_parts_at_the_boundary_keep_the_hyphen(self) -> None:
        self.assertEqual(
            resolve(['by women-of-', 'color writers'], 'people-of-color'),
            'by women-of-color\nwriters',
        )

    def test_compound_without_evidence_keeps_the_hyphen(self) -> None:
        self.assertEqual(
            resolve(['difficult-to-', 'remove clauses']), 'difficult-to-remove\nclauses'
        )


class BoundaryRewriteTests(unittest.TestCase):
    def test_moves_trailing_punctuation_with_continuation_word(self) -> None:
        result = resolve(['While, tradi-', 'tionally, licenses differed.'])

        self.assertEqual(result, 'While, traditionally,\nlicenses differed.')

    def test_ignores_quote_and_footnote_suffix_when_deciding(self) -> None:
        result = resolve(
            ['their individual protago-', 'nists”[1]. The genre continues.'],
            evidence='protagonists',
        )

        self.assertEqual(
            result,
            'their individual protagonists”[1].\nThe genre continues.',
        )

    def test_removes_consumed_empty_physical_line(self) -> None:
        result = resolve(['These modifica-', 'tions', 'remain useful.'])

        self.assertEqual(result, 'These modifications\nremain useful.')

    def test_does_not_merge_after_spaced_standalone_hyphen(self) -> None:
        result = resolve(['funded by the European Union -', 'NextGenerationEU through projects'])

        self.assertEqual(
            result,
            'funded by the European Union -\nNextGenerationEU through projects',
        )

    def test_does_not_merge_when_next_line_starts_with_punctuation(self) -> None:
        result = resolve(['unfinished-', '“quoted text”'])

        self.assertEqual(result, 'unfinished-\n“quoted text”')

    def test_keeps_coordination_hyphen_before_conjunction(self) -> None:
        result = resolve(
            ['Organisations-', 'und Zwangsmittel'],
            evidence='Korrektur- und Abfragemöglichkeiten',
        )

        self.assertEqual(result, 'Organisations-\nund Zwangsmittel')

    def test_keeps_coordination_hyphen_before_learned_english_token(self) -> None:
        result = resolve(
            ['middle-', 'and upper-income'],
            evidence='lower- and middle-income',
        )

        self.assertEqual(result, 'middle-\nand upper-income')

    def test_frequent_word_is_not_assumed_to_be_a_coordinator(self) -> None:
        result = resolve(
            ['bei-', 'den Bereichen'],
            evidence='den den den den den den den den den den',
        )

        self.assertEqual(result, 'beiden\nBereichen')

    def test_combined_word_evidence_precedes_learned_coordination(self) -> None:
        result = resolve(
            ['gr-', 'and total'],
            evidence='grand lower- and middle-income',
        )

        self.assertEqual(result, 'grand\ntotal')

    def test_internal_hyphen_excludes_learned_coordination(self) -> None:
        # The synthetic same-line evidence deliberately teaches ``Software`` as
        # a link token; the internal hyphen in ``Open-Source`` must still veto it.
        result = resolve(
            ['Open-Source-', 'Software remains'],
            evidence='Data- Software systems',
        )

        self.assertEqual(result, 'Open-Source-Software\nremains')

    def test_does_not_merge_across_markdown_blocks(self) -> None:
        lines = [
            text_line('first paragraph ends with unfinished-', block_no=1, line_no=1),
            # An indented first line starts the new paragraph.
            replace(text_line('continuation is a new paragraph', block_no=2, line_no=2), x1=35.0),
        ]

        blocks = lines_to_markdown_blocks(lines, {1: PageNumber(raw=1, visible=None)})

        self.assertEqual(
            [block.text for block in blocks],
            ['first paragraph ends with unfinished-', 'continuation is a new paragraph'],
        )


class UnspacedDashTests(unittest.TestCase):
    def test_moves_token_after_line_final_en_dash(self) -> None:
        result = resolve(['Collaboration (pp. 25–', '28). https://example.test/'])

        self.assertEqual(result, 'Collaboration (pp. 25–28).\nhttps://example.test/')

    def test_moves_token_after_line_final_em_dash(self) -> None:
        result = resolve(['witty and relatable—', 'reflecting the broader community.'])

        self.assertEqual(result, 'witty and relatable—reflecting\nthe broader community.')

    def test_moves_line_initial_em_dash_and_its_token_upward(self) -> None:
        result = resolve(['witty and relatable', '—reflecting the broader community.'])

        self.assertEqual(result, 'witty and relatable—reflecting\nthe broader community.')

    def test_leaves_spaced_and_non_alphanumeric_dash_boundaries_unchanged(self) -> None:
        cases = [
            (['word –', 'next'], 'word –\nnext'),
            (['word—', '“next'], 'word—\n“next'),
            (['word', '— next'], 'word\n— next'),
            (['word', '–next'], 'word\n–next'),
            (['word!—', 'next'], 'word!—\nnext'),
            (['word', '—(next'], 'word\n—(next'),
        ]

        for lines, expected in cases:
            with self.subTest(lines=lines):
                self.assertEqual(resolve(lines), expected)

    def test_resolves_neighboring_hyphen_and_dash_boundaries_bottom_up(self) -> None:
        result = resolve(['foo-', 'bar—', 'baz remains.'])

        self.assertEqual(result, 'foobar—baz\nremains.')

    def test_does_not_move_dash_token_across_markdown_blocks(self) -> None:
        lines = [
            text_line('first block ends—', block_no=1, line_no=1),
            replace(text_line('next block begins', block_no=2, line_no=2), x1=35.0),
        ]

        blocks = lines_to_markdown_blocks(lines, {1: PageNumber(raw=1, visible=None)})

        self.assertEqual(
            [block.text for block in blocks],
            ['first block ends—', 'next block begins'],
        )


class BrokenUrlTests(unittest.TestCase):
    def test_joins_url_pieces_without_a_space(self) -> None:
        for name, lines, expected in (
            (
                'after the scheme',
                ['PMLR, April 2023. URL: https://', 'proceedings.mlr.press/v206/x.html.'],
                'PMLR, April 2023. URL: https://proceedings.mlr.press/v206/x.html.',
            ),
            (
                'after the scheme colon',
                [
                    '[1] D. Becher. DB-Normalizer. TU München, 2021. https:',
                    '//db.in.tum.de/teaching/ws2021/grundlagen/.',
                ],
                '[1] D. Becher. DB-Normalizer. TU München, 2021. '
                'https://db.in.tum.de/teaching/ws2021/grundlagen/.',
            ),
            (
                'after doi:',
                ['June 2024. doi:', '10.1137/23M1592420.'],
                'June 2024. doi:10.1137/23M1592420.',
            ),
            (
                'after a slash, keeping the rest of the line',
                ['URL: https://www.usenix.org/atc20/', 'presentation/keahey. Next text'],
                'URL: https://www.usenix.org/atc20/presentation/keahey.\nNext text',
            ),
            (
                'hyphenated words after a slash',
                ['Retrieved from https://example.org/blog/', 'open-source-trends-2021.'],
                'Retrieved from https://example.org/blog/open-source-trends-2021.',
            ),
            (
                'query value',
                ['https://en.wikipedia.org/w/index.php?title=Chick_lit&oldid=', '94749285.'],
                'https://en.wikipedia.org/w/index.php?title=Chick_lit&oldid=94749285.',
            ),
            (
                'archived URL after a slash',
                ['Home. https://web.archive.org/web/2005/', 'http://chicklitbooks.com/.'],
                'Home. https://web.archive.org/web/2005/http://chicklitbooks.com/.',
            ),
            (
                'over three lines',
                [
                    'https://',
                    'en.wikipedia.org/w/index.php?title=Talk:Chick_lit&',
                    'oldid=969364576. Accessed',
                ],
                'https://en.wikipedia.org/w/index.php?title=Talk:Chick_lit&oldid=969364576.\nAccessed',
            ),
        ):
            with self.subTest(name):
                self.assertEqual(resolve(lines), expected)

    def test_joins_urls_without_a_scheme_broken_after_a_path_separator(self) -> None:
        for name, lines, expected in (
            (
                'after a slash',
                ['Retrieved from: flickr.com/photos/', 'creativecommons/4795/in/album-7215/ Next'],
                'Retrieved from: flickr.com/photos/creativecommons/4795/in/album-7215/\nNext',
            ),
            (
                'after an underscore',
                ['canva.com/design/view?utm_content=DAD&utm_', 'campaign=share&utm_medium=link.'],
                'canva.com/design/view?utm_content=DAD&utm_campaign=share&utm_medium=link.',
            ),
            (
                'subdomain after an ampersand',
                ['(stateof.creativecommons.org/view?a=1&', 'b=2).'],
                '(stateof.creativecommons.org/view?a=1&b=2).',
            ),
        ):
            with self.subTest(name):
                self.assertEqual(resolve(lines), expected)

    def test_conservative_negatives_for_urls_without_a_scheme(self) -> None:
        for name, lines in (
            ('path without a domain', ['see src/frompdf/', 'lines.py for details']),
            ('numeric top-level domain', ['the ratios 1.5/', '2.5/3.5 hold']),
            ('ending within a path segment', ['see example.org/photos', 'creativecommons/x']),
            ('domain without a path', ['see example.org', 'docs/index.html']),
            ('word after a slash', ['see example.org/', 'for details']),
        ):
            with self.subTest(name):
                self.assertEqual(resolve(lines), '\n'.join(lines))

    def test_conservative_negatives(self) -> None:
        for name, lines in (
            ('sentence after a URL', ['https://doi.org/10.5281/zenodo.14207232', 'This dataset']),
            ('list number', ['https://sig.mapama.gob.es/geoportal/', '12. Next item']),
            (
                'second DOI after a period',
                ['https://doi.org/10.1109/X.2019.1.', 'doi:10.1109/X.2019.1.'],
            ),
            ('abbreviation', ['see https://example.org/.', 'e.g. this text']),
            ('word after a slash', ['see https://example.org/', 'for details']),
            ('compound after a slash', ['see https://example.org/', 'open-source']),
            ('compound in running text', ['see https://example.org/', 'state-of-the-art tools']),
            ('hyphenated words without a slash', ['see https://example.org/a', 'up-to-date']),
            ('no URL', ['the ratio is 3:', '1.5 and more']),
            ('scheme colon before a single slash', ['see https:', '/example.org/path']),
            ('scheme colon before a plain token', ['see https:', 'example.org/path']),
            ('ordinary colon before slashes', ['Note:', '//not-a-url']),
            ('hard line break', ['https://example.org/a/\u2028', 'b/c.html']),
        ):
            with self.subTest(name):
                self.assertEqual(resolve(lines), '\n'.join(lines))

    def test_note_marker_starts_another_url(self) -> None:
        lines = [
            AnnotatedText('1https://github.com/raisely/NoHarm/', (InlineRange(0, 1, 'sup'),)),
            AnnotatedText('2https://www.gnu.org/selling.html', (InlineRange(0, 1, 'sup'),)),
        ]

        result = unhyphenate_annotated_lines(lines, Counter(), set(), set())

        self.assertEqual(
            result.text, '1https://github.com/raisely/NoHarm/\n2https://www.gnu.org/selling.html'
        )


if __name__ == '__main__':
    unittest.main()
