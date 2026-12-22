"""Build the text of a span from its characters.

Spaces and line ends are normalized and ligatures spelled out. Control,
private-use, and unassigned characters are no text, except for the bullets
that symbol fonts draw at private-use code points. pdfium's mark of a hyphen
ending a line becomes a hyphen and a line break. Glyphs without a Unicode
mapping are kept for later decoding, unless their font code reads as a
control character.
"""

import re
from unicodedata import category

from frompdf.page_records import Span

# A no-break space and the byte order mark, also read the wrong way round,
# are spaces. A carriage return ends a line, as does one before a line feed.
SPACE_CHARS = {'\xa0': ' ', '\ufeff': ' ', '\ufffe': ' '}
LIGATURES = {
    'ﬀ': 'ff',
    'ﬁ': 'fi',
    'ﬂ': 'fl',
    'ﬃ': 'ffi',
    'ﬄ': 'ffl',
    'ﬅ': 'st',
    'ﬆ': 'st',
}
TEXT_TRANSLATION = str.maketrans({**SPACE_CHARS, **LIGATURES, '\r': '\n'})
# Control characters that are text: tabs, line ends, form feeds, and pdfium's
# line-end hyphen mark.
HYPHEN_MARK = '\x02'
TEXT_CONTROL_CHARS = frozenset({'\t', '\n', '\r', '\f', HYPHEN_MARK})

# Symbol and Wingdings fonts map their bullets to private-use code points,
# such as U+F0B7 in schmueck's Literatur section.
SYMBOL_FONT_NAME_PATTERN = re.compile(r'symbol', flags=re.IGNORECASE)
WINGDINGS_FONT_NAME_PATTERN = re.compile(r'wingdings', flags=re.IGNORECASE)
SYMBOL_BULLETS = {'\uf0b7': '•'}
WINGDINGS_BULLETS = {'\uf0a7': '▪', '\uf076': '❖', '\uf0d8': '➢', '\uf0fc': '✓'}


def private_use_bullets(font_name: str) -> dict[str, str]:
    """Return the bullets that a font draws at private-use code points, by code point."""
    if SYMBOL_FONT_NAME_PATTERN.search(font_name):
        return SYMBOL_BULLETS
    if WINGDINGS_FONT_NAME_PATTERN.search(font_name):
        return WINGDINGS_BULLETS
    return {}


def is_text(char: str) -> bool:
    """Return whether a character is text, rather than a control or unassigned character."""
    return not category(char).startswith('C') or char in TEXT_CONTROL_CHARS


def span_text(span: Span) -> str:
    """Return the text of a span from its characters."""
    bullets = private_use_bullets(str(span['font'].get('name') or ''))
    parts: list[str] = []
    for char in span['chars']:
        text = char['char']
        if 'code' in char:
            # pdfium's control characters are never unmapped glyphs.
            parts.append('' if category(text).startswith('C') else text)
        else:
            parts.append(bullets.get(text, text))
    text = ''.join(parts).replace('\r\n', '\n').translate(TEXT_TRANSLATION)
    return ''.join(char for char in text if is_text(char)).replace(HYPHEN_MARK, '-\n')
