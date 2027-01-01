import re
from collections import Counter
from collections.abc import Iterable
from itertools import pairwise
from typing import Any
from unicodedata import category, normalize

from frompdf.scripts import AnnotatedText, join_annotated_texts

# These characters can represent a hyphen within an extracted word. Other dash
# and minus characters are deliberately excluded because they generally express
# punctuation or mathematical operators instead of word joining.
VISIBLE_WORD_HYPHENS = {'-', '\u2010', '\u2011'}
SOFT_HYPHEN = '\u00ad'
WORD_HYPHENS = VISIBLE_WORD_HYPHENS | {SOFT_HYPHEN}
EN_DASH = '\u2013'
EM_DASH = '\u2014'
LINE_FINAL_DASHES = {EN_DASH, EM_DASH}
# Apostrophes joining an elided word to the next one, as in French `l'homme`
# or Italian `dell'anno`.
ELISION_APOSTROPHES = {"'", '’'}


# A URL or DOI broken at a line end continues on the next line without a
# space, as in lipics-64's `https://` before `proceedings.mlr.press/…`, or
# `doi:` before `10.1137/…`. The next line's first token continues it if it
# has the structure of a URL within it, or gives the value after a `=`.
# After a `/`, several words joined by hyphens, alone on their line, are a
# path segment too, as ceur-open-source's `…/resources/blog/` before
# `open-source-licenses-trends-and-predictions`.
URL_START_PATTERN = re.compile(r'https?://|www\.|doi:', re.IGNORECASE)
# A network scheme alone at a line end, as in `https:` before
# `//db.in.tum.de/…`, continues only with a following token starting in `//`.
URL_SCHEME_PATTERN = re.compile(r'(?:https?|ftp):', re.IGNORECASE)
# A URL without a scheme, as cc-style-guide's `flickr.com/photos/` before
# `creativecommons/…`, starts with a domain ending in a top-level domain of
# letters and continues with a path. It is only known to continue on the
# next line where it breaks after a separator within its path: `/`, `_`,
# `=`, or `&`, as in `…&utm_` before `campaign=…`.
BARE_URL_PATTERN = re.compile(r'[(<\[]?(?:[^\W_](?:[\w-]*[^\W_])?\.)+[^\W\d_]{2,}/\S*[/_=&]')
URL_STRUCTURE_CHARS = frozenset('/.=&?#%_:@')
URL_TRAILING_PUNCTUATION = '.,;:!?)]}'
URL_SLUG_PATTERN = re.compile(r'[^\W_]+(?:-[^\W_]+){2,}')
# Abbreviations such as `e.g.` start ordinary text after a URL ending a sentence.
ABBREVIATION_PATTERN = re.compile(r'(?:[A-Za-z]\.)+[A-Za-z]?')


class DocumentWordCounts(Counter[str]):
    """Case-folded word counts with evidence on the parts of hyphenated compounds.

    part_counts counts each part of a hyphenated compound and each pair of
    adjacent parts, joined by a hyphen.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.part_counts: Counter[str] = Counter()


def is_word_base(char: str) -> bool:
    """Return whether a character can begin a dictionary word."""
    return char.isalnum()


def is_word_continuation(char: str) -> bool:
    """Return whether a character can continue a dictionary word."""
    return char.isalnum() or category(char).startswith('M')


def canonical_word(word: str) -> str:
    """Return the case-folded dictionary representation of one word."""
    return normalize('NFC', exact_word(word).casefold())


def exact_word(word: str) -> str:
    """Return the case-preserving normalized representation of one word."""
    normalized = normalize('NFC', word)
    return normalize(
        'NFC',
        ''.join(
            '' if char == SOFT_HYPHEN else '-' if char in VISIBLE_WORD_HYPHENS else char
            for char in normalized
        ),
    )


def exact_words_in_text(text: str) -> Iterable[str]:
    """Yield case-preserving words while retaining only word-internal hyphens."""
    char_index = 0

    while char_index < len(text):
        if not is_word_base(text[char_index]):
            char_index += 1
            continue

        word_chars = [text[char_index]]
        char_index += 1

        while char_index < len(text):
            char = text[char_index]
            if is_word_continuation(char):
                word_chars.append(char)
                char_index += 1
                continue
            if (
                char in WORD_HYPHENS
                and char_index + 1 < len(text)
                and is_word_base(text[char_index + 1])
            ):
                word_chars.append(char)
                char_index += 1
                continue
            break

        yield exact_word(''.join(word_chars))


def words_in_text(text: str) -> Iterable[str]:
    """Yield case-folded words while retaining only word-internal hyphens."""
    return (canonical_word(word) for word in exact_words_in_text(text))


def spelling_evidence_text(value: AnnotatedText) -> str:
    """Exclude superscripts and subscripts from document spelling evidence."""
    chars = list(value.text)
    for run in value.ranges:
        if not run.is_script:
            continue
        # Spaces prevent joining unrelated fragments across excluded text.
        # Only the evidence changes; the annotated source retains every character.
        chars[run.start : run.end] = ' ' * (run.end - run.start)
    return ''.join(chars)


def document_word_counts(line_texts: Iterable[str]) -> DocumentWordCounts:
    """Count normalized words and the parts of compounds in the unmodified document text."""
    counts = DocumentWordCounts(word for text in line_texts for word in words_in_text(text))
    for word, count in counts.items():
        parts = word.split('-')
        if len(parts) < 2:
            continue
        for part in parts:
            counts.part_counts[part] += count
        for left, right in pairwise(parts):
            counts.part_counts[left + '-' + right] += count
    return counts


def attested_count(key: str | None, word_counts: Counter[str]) -> int:
    """Return how often a key occurs as a word or, as known, a part of a compound."""
    if key is None:
        return 0
    part_counts = word_counts.part_counts if isinstance(word_counts, DocumentWordCounts) else {}
    return word_counts[key] + part_counts.get(key, 0)


def is_mixed_case_word(word: str) -> bool:
    """Return whether a word has lowercase letters and an uppercase inner letter."""
    return any(char.islower() for char in word) and any(
        char_index > 0 and char.isupper() for char_index, char in enumerate(word)
    )


def document_mixed_case_words(line_texts: Iterable[str]) -> set[str]:
    """Collect exact-case camelCase and PascalCase words from the document."""
    return {
        word
        for text in line_texts
        for word in exact_words_in_text(text)
        if is_mixed_case_word(word)
    }


def document_coordination_tokens(line_texts: Iterable[str]) -> set[str]:
    """Learn link words from explicit same-line forms such as ``input- and output``."""
    coordination_tokens: set[str] = set()

    for text in line_texts:
        tokens = text.split()
        for left_token, link_token, following_token in zip(
            tokens, tokens[1:], tokens[2:], strict=False
        ):
            if not left_token or left_token[-1] not in WORD_HYPHENS:
                continue

            left_fragment = strip_leading_wrapping_punctuation(left_token[:-1])
            exact_link_token = exact_dictionary_candidate(link_token)
            following_fragment = initial_lexical_fragment(
                strip_leading_wrapping_punctuation(following_token)
            )
            if (
                exact_dictionary_candidate(left_fragment) is None
                or exact_link_token is None
                or following_fragment is None
                or any(char in WORD_HYPHENS for char in left_fragment + exact_link_token)
            ):
                continue

            coordination_tokens.add(canonical_word(exact_link_token))

    return coordination_tokens


def strip_leading_wrapping_punctuation(text: str) -> str:
    """Strip punctuation that wraps, rather than belongs to, a left fragment."""
    first_word_index = 0
    while (
        first_word_index < len(text)
        and category(text[first_word_index]).startswith('P')
        and text[first_word_index] not in WORD_HYPHENS
    ):
        first_word_index += 1
    return text[first_word_index:]


def strip_elided_prefix(text: str) -> str:
    """Strip an elided word joined by an apostrophe, as `l'` in French `l'anthropopha-`.

    The word broken at the line end follows the apostrophe, and document
    evidence counts it without the elided word, so only it decides.
    """
    for index in range(len(text) - 2, 0, -1):
        if (
            text[index] in ELISION_APOSTROPHES
            and text[index - 1].isalpha()
            and is_word_base(text[index + 1])
        ):
            return text[index + 1 :]
    return text


def initial_lexical_fragment(text: str) -> str | None:
    """Return a token's initial word fragment without attached annotations."""
    if not text or not is_word_base(text[0]):
        return None

    fragment_end = 1
    while fragment_end < len(text):
        char = text[fragment_end]
        if is_word_continuation(char) or category(char).startswith('S'):
            fragment_end += 1
            continue
        if (
            char in WORD_HYPHENS
            and fragment_end + 1 < len(text)
            and is_word_base(text[fragment_end + 1])
        ):
            fragment_end += 1
            continue
        break

    return text[:fragment_end]


def exact_dictionary_candidate(fragment: str) -> str | None:
    """Return an exact-case key when a candidate is exactly one lexical word."""
    word_list = list(exact_words_in_text(fragment))
    normalized_fragment = exact_word(fragment)
    if len(word_list) != 1 or word_list[0] != normalized_fragment:
        return None
    return word_list[0]


def dictionary_candidate(fragment: str) -> str | None:
    """Return a dictionary key when a candidate is exactly one lexical word."""
    exact_candidate = exact_dictionary_candidate(fragment)
    if exact_candidate is None:
        return None
    return canonical_word(exact_candidate)


def is_all_caps(text: str) -> bool:
    """Return whether all cased letters in text are uppercase."""
    cased_chars = [char for char in text if char.lower() != char.upper()]
    return bool(cased_chars) and all(char.isupper() for char in cased_chars)


def contains_nonletter(text: str) -> bool:
    """Return whether a word fragment contains digits, symbols, or punctuation."""
    return any(
        not category(char).startswith(('L', 'M')) and char not in WORD_HYPHENS for char in text
    )


def should_keep_boundary_hyphen(
    left_fragment: str,
    right_fragment: str,
    boundary_hyphen: str,
    word_counts: Counter[str],
    mixed_case_words: set[str],
) -> bool:
    """Decide whether a line-boundary hyphen belongs to the complete word."""
    if len(left_fragment) == 1 and left_fragment.isalpha() and boundary_hyphen != SOFT_HYPHEN:
        # Hyphenation never breaks a word after its first letter, so a hyphen
        # after a single letter is part of the word, as in nature-spin's
        # `g-tensor`.
        return True
    combined_word = left_fragment + right_fragment
    if right_fragment[0].isupper() and not is_all_caps(combined_word):
        exact_candidate = exact_dictionary_candidate(combined_word)
        if exact_candidate is not None and exact_candidate in mixed_case_words:
            return False
        return boundary_hyphen != SOFT_HYPHEN

    unhyphenated_key = dictionary_candidate(left_fragment + right_fragment)
    hyphenated_key = dictionary_candidate(left_fragment + '-' + right_fragment)
    unhyphenated_count = word_counts[unhyphenated_key] if unhyphenated_key is not None else 0
    hyphenated_count = word_counts[hyphenated_key] if hyphenated_key is not None else 0

    if unhyphenated_count or hyphenated_count:
        # Exact evidence wins; ties retain the source hyphen.
        return hyphenated_count >= unhyphenated_count

    if boundary_hyphen == '\u2011':
        return True
    if boundary_hyphen == SOFT_HYPHEN:
        return False
    if any(char in VISIBLE_WORD_HYPHENS for char in left_fragment + right_fragment):
        return keeps_compound_part_hyphen(left_fragment, right_fragment, word_counts)

    return contains_nonletter(combined_word)


def keeps_compound_part_hyphen(
    left_fragment: str, right_fragment: str, word_counts: Counter[str]
) -> bool:
    """Decide on a line-final hyphen within a hyphenated compound.

    The parts adjoining the boundary decide, as kon and ferenz in
    UNESCO-Kon-ferenz, where Konferenz occurs elsewhere in the document,
    as a word or as part of a compound. Without such evidence, the hyphen
    is kept, as in difficult-to-remove.
    """
    inner_left = exact_word(left_fragment).rsplit('-', 1)[-1]
    inner_right = exact_word(right_fragment).split('-', 1)[0]
    joined_count = attested_count(dictionary_candidate(inner_left + inner_right), word_counts)
    hyphenated_count = attested_count(
        dictionary_candidate(inner_left + '-' + inner_right), word_counts
    )
    if joined_count or hyphenated_count:
        return hyphenated_count >= joined_count
    return True


def is_learned_coordination_boundary(
    left_fragment: str,
    right_fragment: str,
    word_counts: Counter[str],
    coordination_tokens: set[str],
) -> bool:
    """Return whether a learned coordinator should remain after a line-final hyphen."""
    if canonical_word(right_fragment) not in coordination_tokens:
        return False
    if any(char in WORD_HYPHENS for char in left_fragment + right_fragment):
        return False

    left_key = dictionary_candidate(left_fragment)
    right_key = dictionary_candidate(right_fragment)
    if (
        left_key is None
        or right_key is None
        or not word_counts[left_key]
        or not word_counts[right_key]
    ):
        return False

    unhyphenated_key = dictionary_candidate(left_fragment + right_fragment)
    hyphenated_key = dictionary_candidate(left_fragment + '-' + right_fragment)
    return not (
        (unhyphenated_key is not None and word_counts[unhyphenated_key])
        or (hyphenated_key is not None and word_counts[hyphenated_key])
    )


def split_first_token(line: str) -> tuple[str, str] | None:
    """Return a line's first token and the remaining text."""
    stripped_line = line.lstrip()
    if not stripped_line:
        return None

    first_token = stripped_line.split(maxsplit=1)[0]
    remainder = stripped_line[len(first_token) :].lstrip()
    return first_token, remainder


def url_continuation_token(left_line: str, right_line: str) -> tuple[str, str] | None:
    """Return the token continuing a URL that ends the left line, and the rest of the right line.

    A token holding another URL continues only a URL ending in `/`, as in
    archive URLs embedding the archived one; after a sentence end, it
    starts a new reference instead.
    """
    if not left_line or left_line[-1].isspace():
        return None
    left_token = left_line.rsplit(maxsplit=1)[-1]
    scheme_at_end = URL_SCHEME_PATTERN.fullmatch(left_token) is not None
    if (
        not scheme_at_end
        and URL_START_PATTERN.search(left_token) is None
        and BARE_URL_PATTERN.fullmatch(left_token) is None
    ):
        return None
    token_parts = split_first_token(right_line)
    if token_parts is None:
        return None
    first_token, remainder = token_parts
    core = first_token.rstrip(URL_TRAILING_PUNCTUATION)
    if not core or ABBREVIATION_PATTERN.fullmatch(core):
        return None
    if scheme_at_end:
        continues = core.startswith('//')
    elif URL_START_PATTERN.search(core):
        continues = left_token.endswith('/')
    else:
        continues = (
            any(char in URL_STRUCTURE_CHARS for char in core)
            or left_token.endswith('=')
            or (
                left_token.endswith('/')
                and not remainder
                and URL_SLUG_PATTERN.fullmatch(core) is not None
            )
        )
    return (first_token, remainder) if continues else None


def join_broken_urls(lines: list[AnnotatedText]) -> list[AnnotatedText]:
    """Move the pieces of URLs broken at line ends onto the lines they start on.

    Lines are worked top-down, so a URL broken over several lines grows line
    by line. Lines left empty are dropped. A change of script level at the
    boundary, as before a note marker, ends the URL.
    """
    joined: list[AnnotatedText] = []
    for line in lines:
        while joined and line.text:
            url_parts = url_continuation_token(joined[-1].text, line.text)
            if url_parts is None:
                break
            token, remainder = url_parts
            token_start = len(line.text) - len(line.text.lstrip())
            if script_kind_at(joined[-1], len(joined[-1].text) - 1) != script_kind_at(
                line, token_start
            ):
                break
            joined[-1] += line.slice(token_start, token_start + len(token))
            line = line.slice(len(line.text) - len(remainder))
        if line.text or not joined:
            joined.append(line)
    return joined


def unspaced_dash_token(left_line: str, right_line: str) -> tuple[str, str] | None:
    """Return the token to move across an unspaced en/em-dash boundary."""
    token_parts = split_first_token(right_line)
    if token_parts is None:
        return None

    first_token, remainder = token_parts
    if (
        len(left_line) >= 2
        and left_line[-1] in LINE_FINAL_DASHES
        and left_line[-2].isalnum()
        and first_token[0].isalnum()
    ):
        return first_token, remainder

    if (
        left_line
        and left_line[-1].isalnum()
        and len(first_token) >= 2
        and first_token[0] == EM_DASH
        and first_token[1].isalnum()
    ):
        return first_token, remainder

    return None


def split_boundary_fragments(left_line: str, right_line: str) -> tuple[str, str, str, str] | None:
    """Return the fragments and right token at an eligible line boundary."""
    if not left_line or left_line[-1] not in WORD_HYPHENS:
        return None

    left_without_hyphen = left_line[:-1]
    if not left_without_hyphen or left_without_hyphen[-1].isspace():
        return None

    left_token_start = len(left_without_hyphen)
    while left_token_start and not left_without_hyphen[left_token_start - 1].isspace():
        left_token_start -= 1
    raw_left_fragment = left_without_hyphen[left_token_start:]
    left_fragment = strip_elided_prefix(strip_leading_wrapping_punctuation(raw_left_fragment))
    if not left_fragment or not any(is_word_base(char) for char in left_fragment):
        return None

    token_parts = split_first_token(right_line)
    if token_parts is None:
        return None
    raw_right_token, _ = token_parts
    right_fragment = initial_lexical_fragment(raw_right_token)
    if right_fragment is None:
        return None

    return left_fragment, right_fragment, left_line[-1], raw_right_token


def script_kind_at(value: AnnotatedText, index: int) -> str | None:
    """Return the script kind of one character, or ``None`` for normal text."""
    return next(
        (run.kind for run in value.ranges if run.is_script and run.start <= index < run.end), None
    )


def script_bounded_fragments(
    left: AnnotatedText, right: AnnotatedText, left_fragment: str, right_fragment: str
) -> tuple[str, str]:
    """Cut boundary fragments at script changes, which delimit words like spaces do."""
    left_end = len(left.text) - 1
    right_start = len(right.text) - len(right.text.lstrip())
    script_kind = script_kind_at(left, left_end - 1)
    if script_kind != script_kind_at(right, right_start):
        # A change at the line boundary itself leaves no word to compare.
        return left_fragment, right_fragment

    start = left_end - 1
    while start > left_end - len(left_fragment) and script_kind_at(left, start - 1) == script_kind:
        start -= 1
    end = right_start + 1
    while end < right_start + len(right_fragment) and script_kind_at(right, end) == script_kind:
        end += 1
    return left.text[start:left_end], right.text[right_start:end]


def unhyphenate_block_lines(
    line_texts: Iterable[str],
    word_counts: Counter[str],
    mixed_case_words: set[str],
    coordination_tokens: set[str],
) -> str:
    """Normalize wrapped words and unspaced dashes within one Markdown block."""
    return unhyphenate_annotated_lines(
        (AnnotatedText(text) for text in line_texts),
        word_counts,
        mixed_case_words,
        coordination_tokens,
    ).text


def unhyphenate_annotated_lines(
    line_texts: Iterable[AnnotatedText],
    word_counts: Counter[str],
    mixed_case_words: set[str],
    coordination_tokens: set[str],
) -> AnnotatedText:
    """Repair boundaries using plain text, moving annotations with the source tokens."""
    rewritten_lines = join_broken_urls(list(line_texts))
    consumed_line_indexes: set[int] = set()

    # Work upward so resolving one boundary cannot consume a line before its
    # boundary with the following line has been considered.
    for line_index in range(len(rewritten_lines) - 2, -1, -1):
        dash_parts = unspaced_dash_token(
            rewritten_lines[line_index].text, rewritten_lines[line_index + 1].text
        )
        if dash_parts is not None:
            dash_token, right_remainder = dash_parts
            right = rewritten_lines[line_index + 1]
            token_start = len(right.text) - len(right.text.lstrip())
            rewritten_lines[line_index] += right.slice(token_start, token_start + len(dash_token))
            rewritten_lines[line_index + 1] = right.slice(len(right.text) - len(right_remainder))
            if not right_remainder:
                consumed_line_indexes.add(line_index + 1)
            continue

        fragments = split_boundary_fragments(
            rewritten_lines[line_index].text, rewritten_lines[line_index + 1].text
        )
        if fragments is None:
            continue

        left_fragment, right_fragment, boundary_hyphen, raw_right_token = fragments
        left = rewritten_lines[line_index]
        right = rewritten_lines[line_index + 1]
        # The whole raw token still moves, keeping its scripts; only the
        # spelling decision ignores attached markers such as note references.
        left_fragment, right_fragment = script_bounded_fragments(
            left, right, left_fragment, right_fragment
        )
        if is_learned_coordination_boundary(
            left_fragment,
            right_fragment,
            word_counts,
            coordination_tokens,
        ):
            continue

        keep_hyphen = should_keep_boundary_hyphen(
            left_fragment,
            right_fragment,
            boundary_hyphen,
            word_counts,
            mixed_case_words,
        )
        token_start = len(right.text) - len(right.text.lstrip())
        token = right.slice(token_start, token_start + len(raw_right_token))
        rewritten_lines[line_index] = (left if keep_hyphen else left.slice(0, -1)) + token

        token_parts = split_first_token(right.text)
        assert token_parts is not None
        _, right_remainder = token_parts
        rewritten_lines[line_index + 1] = right.slice(len(right.text) - len(right_remainder))
        if not right_remainder:
            consumed_line_indexes.add(line_index + 1)

    return join_annotated_texts(
        (
            line_text
            for line_index, line_text in enumerate(rewritten_lines)
            if line_index not in consumed_line_indexes or line_text.text
        ),
        '\n',
    )
