"""Decode the math glyphs of fonts embedded by Advent 3B2 (PTC Arbortext APP).

Many publisher PDFs, as from Elsevier, Wiley, and Nature Communications, set
math in fonts named `Adv…` that clone the layouts of TeX's Computer Modern
math fonts under wrong glyph names. Their Unicode mappings follow these names,
so `=` reads as `¼`, `+` as `þ`, and `(x)` as `ðxÞ`, as in nature-spin's
`κ = ∑ᵢ…`. Glyphs named after character positions, such as `C24`, have no
Unicode mapping at all, and only their font codes are known.

Each glyph's name gives its position in the TeX layout: the extra glyphs of
the symbol fonts, such as `onequarter`, draw what roman type would; names
like `C24` give the position in decimal; and names of ASCII characters, such
as `zero` or `p`, give that character's code, so `zero` is the prime and `p`
the radical of the symbol font. The text fonts of Advent are left alone.

Advent's pi fonts, which set single symbols and Greek letters within text,
also draw their glyphs under the names of other characters, as wiley's `©`
named `ordfeminine` and `×` named `nine`. Their layouts are not known, so only
glyphs seen in documents are decoded.
"""

import re
from collections.abc import Sequence
from pathlib import Path
from unicodedata import normalize

from frompdf.font_encodings import base_font_name, read_font_differences
from frompdf.glyph_repairs import (
    MATH_EXTENSION_ACCENTS,
    MATH_EXTENSION_CHARS,
    overlaps_horizontally,
)
from frompdf.page_records import Char as PdfTextChar
from frompdf.page_records import Page
from frompdf.page_records import Span as PdfTextSpan

# Base names of the clones by TeX layout. Not all of them have been seen in
# PDFs; the others follow zotero-pdf-miner's list.
ADVENT_MATH_FONTS: dict[str, frozenset[str]] = {
    'cmsy': frozenset(
        {
            'AdvMacMthSyN',
            'AdvP4C4E74',
            'AdvMT_SY',
            'AdvMacMthSy',
            'AdvMTSYan',
            'AdvMTSY_A',
            'AdvMathSymb',
            'Advcl-sym',
        }
    ),
    'cmmi': frozenset({'AdvP4C4E51', 'AdvMT_MI', 'AdvMacMthIt', 'AdvMTMI'}),
    'cmex': frozenset({'AdvP4C4E46', 'AdvMT_EX', 'AdvMTEX', 'AdvMathExtr'}),
    'cmr': frozenset({'AdvP4C4E59'}),
}
LAYOUT_BY_FONT = {name: layout for layout, names in ADVENT_MATH_FONTS.items() for name in names}

# Glyphs of TeX positions, from the glyph names in cmsy10.afm, cmmi10.afm, and
# cmr10.afm. Calligraphic capitals become plain ones. The `mapsto` bar and the
# hooks of arrows are pieces of other symbols and drop out.
NEGATION_SLASH = '̸'
CMSY: dict[int, str] = {
    **dict(enumerate('−·×∗÷⋄±∓⊕⊖⊗⊘⊙◯∘∙≍≡⊆⊇≤≥⪯⪰∼≈⊂⊃≪≫≺≻←→↑↓↔↗↘≃⇐⇒⇑⇓⇔↖↙∝′∞∈∋△▽')),
    0x36: NEGATION_SLASH,
    0x37: '',
    **dict(enumerate('∀∃¬∅ℜℑ⊤⊥ℵABCDEFGHIJKLMNOPQRSTUVWXYZ∪∩⊎∧∨⊢⊣⌊⌋⌈⌉{}⟨⟩|‖↕⇕∖≀', start=0x38)),
    **dict(enumerate('√⨿∇∫⊔⊓⊑⊒§†‡¶♣♢♡♠', start=0x70)),
}
CMMI: dict[int, str] = {
    **dict(enumerate('ΓΔΘΛΞΠΣΥΦΨΩαβγδϵζηθικλμνξπρστυϕχψωεϑϖϱςφ↼↽⇀⇁')),
    0x2C: '',
    0x2D: '',
    **dict(enumerate('▹◃0123456789.,</>⋆∂ABCDEFGHIJKLMNOPQRSTUVWXYZ♭♮♯⌣⌢ℓ', start=0x2E)),
    **dict(enumerate('abcdefghijklmnopqrstuvwxyzıȷ℘', start=0x61)),
    0x7E: '',
    0x7F: '',
}
CMR: dict[int, str] = {
    **dict(enumerate('ΓΔΘΛΞΠΣΥΦΨΩ')),
    **dict(enumerate(['ff', 'fi', 'fl', 'ffi', 'ffl'], start=0x0B)),
    **dict(enumerate('ıȷ`´ˇ˘¯˚¸ßæœøÆŒØ', start=0x10)),
    0x20: '',
    **dict(enumerate('!”#$%&’()*+,-./0123456789:;¡=¿?@', start=0x21)),
    **dict(enumerate('ABCDEFGHIJKLMNOPQRSTUVWXYZ[“]ˆ˙‘', start=0x41)),
    **dict(enumerate('abcdefghijklmnopqrstuvwxyz–—˝˜¨', start=0x61)),
}
# The math extension layout adds to the glyphs decoded for TeX fonts the top
# piece of each extensible delimiter and the bottom of the radical. Other
# pieces drop out.
CMEX: dict[int, str] = {
    **dict.fromkeys(range(0x80), ''),
    **MATH_EXTENSION_CHARS,
    **dict(zip((0x30, 0x31, 0x32, 0x33, 0x38, 0x39, 0x74), '()[]{}√', strict=True)),
}
LAYOUTS: dict[str, dict[int, str]] = {'cmsy': CMSY, 'cmmi': CMMI, 'cmex': CMEX, 'cmr': CMR}

# Glyphs outside the TeX layouts, by name. In the symbol fonts, these draw
# what roman type would at their positions. The `ffi` glyph of the extension
# font is the bar over a radical, as in nature-spin's `√(2πN)`.
SPECIAL_GLYPHS: dict[str, dict[str, str]] = {
    'cmsy': {
        'onequarter': '=',
        'thorn': '+',
        'eth': '(',
        'Thorn': ')',
        'onehalf': '[',
        'C138': ']',
    },
    'cmex': {'ffi': ''},
    # The dieresis of the roman font, as wiley's `Tielbörger`, is named `Euro`.
    'cmr': {'Euro': '¨'},
}
# The text that Unicode mappings following these glyph names give them.
SPECIAL_GLYPH_NAMES = {
    '¼': 'onequarter',
    'þ': 'thorn',
    'ð': 'eth',
    'Þ': 'Thorn',
    '½': 'onehalf',
    'ffi': 'ffi',
    'ﬃ': 'ffi',
    '€': 'Euro',
}
POSITION_NAME_PATTERN = re.compile(r'C(\d+)')

# The glyphs of Advent's pi fonts seen in documents, by the text that their
# glyph names give them: wiley's `β`, `γ`, `μ` named `b`, `c`, `l`, `×` named
# `nine`, and `©` named `ordfeminine`, and folie's `©` named `numbersign`.
ADVENT_PI_GLYPHS: dict[str, dict[str, str]] = {
    'AdvPSMP10': {'b': 'β', 'c': 'γ', 'l': 'μ'},
    'AdvTir_symb': {'9': '×'},
    'AdvPSSym': {'ª': '©'},
    'AdvPi3': {'#': '©'},
}
ADVENT_PI_TRANSLATIONS = {name: str.maketrans(glyphs) for name, glyphs in ADVENT_PI_GLYPHS.items()}


def decode_pi_span(span_dict: PdfTextSpan, font_name: str) -> None:
    """Replace the misnamed glyphs of a span in an Advent pi font in place."""
    translation = ADVENT_PI_TRANSLATIONS.get(base_font_name(font_name))
    if translation is None:
        return
    for char in span_dict.get('chars', []):
        char['char'] = char.get('char', '').translate(translation)
    span_dict['text'] = span_dict.get('text', '').translate(translation)


def advent_math_layout(font_name: str) -> str | None:
    """Return the TeX layout cloned by an Advent math font, or None for other fonts."""
    return LAYOUT_BY_FONT.get(base_font_name(font_name))


def decode_glyph(
    layout: str, text: str, code: int | None, differences: dict[int, str]
) -> tuple[int | None, str] | None:
    """Return the TeX position and text of a glyph.

    The font code of a glyph without a Unicode mapping is looked up in the
    font's `/Differences`. The text of other glyphs follows their names.
    Glyphs outside the layout have no position. Return None for unknown
    glyphs.
    """
    if code is not None:
        name = differences.get(code)
    else:
        name = SPECIAL_GLYPH_NAMES.get(text)
    if name is not None:
        special = SPECIAL_GLYPHS.get(layout, {}).get(name)
        if special is not None:
            return None, special
        match = POSITION_NAME_PATTERN.fullmatch(name)
        position = int(match.group(1)) if match else None
    elif code is None and len(text) == 1 and ' ' < text < '\x7f':
        position = ord(text)
    else:
        position = None
    table = LAYOUTS[layout]
    return None if position not in table else (position, table[position])


def span_glyphs(span_dict: PdfTextSpan) -> list[list[PdfTextChar]]:
    """Return the characters of a span grouped by glyph.

    pdftext gives each character of a glyph mapped to several, as `ffi`, the
    glyph's box.
    """
    glyphs: list[list[PdfTextChar]] = []
    for char in span_dict.get('chars', []):
        if (
            glyphs
            and char.get('bbox') == glyphs[-1][0].get('bbox')
            and char.get('char', '').strip()
            and glyphs[-1][0].get('char', '').strip()
        ):
            glyphs[-1].append(char)
        else:
            glyphs.append([char])
    return glyphs


def decode_span(
    span_dict: PdfTextSpan,
    layout: str,
    differences: dict[int, str],
    previous_char: PdfTextChar | None,
) -> PdfTextChar | None:
    """Decode the glyphs of a span in an Advent math font in place.

    Return the last visible character, for wide accents in a following span.
    """
    texts: list[str] = []
    negation = False
    for glyph in span_glyphs(span_dict):
        text = ''.join(char.get('char', '') for char in glyph)
        code = glyph[0].get('code') if len(glyph) == 1 else None
        visible = bool(text.strip()) or code is not None
        result = decode_glyph(layout, text, code, differences) if visible else None
        position, decoded = result if result is not None else (None, None)
        if decoded is None:
            # Font codes without a known glyph are dropped.
            decoded = '' if code is not None else text
        elif layout == 'cmex' and position in MATH_EXTENSION_ACCENTS:
            combining, spacing = MATH_EXTENSION_ACCENTS[position]
            above = previous_char is not None and overlaps_horizontally(glyph[0], previous_char)
            decoded = combining if above else spacing
        elif decoded == NEGATION_SLASH:
            # The slash precedes the symbol it negates, as `≠` from `=`.
            negation = True
            decoded = ''
        if negation and decoded.strip():
            decoded = normalize('NFC', decoded + NEGATION_SLASH)
            negation = False
        glyph[0]['char'] = decoded
        # The decoded glyph is no font code any longer.
        glyph[0].pop('code', None)
        for char in glyph[1:]:
            char['char'] = ''
        texts.append(decoded)
        if decoded.strip():
            previous_char = glyph[0]
    # pdftext reads CRLF as one line end, as in span_char_text_ranges.
    text = ''.join(texts).replace('\r\n', '\n')
    if span_dict.get('text', '').endswith('\n') and not text.endswith('\n'):
        text += '\n'
    span_dict['text'] = text
    return previous_char


def is_advent_math_font(font_name: str) -> bool:
    """Return whether a font is an Advent math font."""
    return advent_math_layout(font_name) is not None


def decode_advent_math_glyphs(page_list: Sequence[Page], input_path: Path | None = None) -> None:
    """Replace the misnamed glyphs of Advent math and pi fonts with the characters they show.

    The page data is changed in place. The font encodings are read from
    input_path, if given, to decode glyphs without a Unicode mapping.
    """
    differences: dict[str, dict[int, str]] | None = None
    for page_dict in page_list:
        for block_dict in page_dict.get('blocks', []):
            for line_dict in block_dict.get('lines', []):
                previous_char: PdfTextChar | None = None
                for span_dict in line_dict.get('spans', []):
                    font_name = span_dict.get('font', {}).get('name')
                    layout = advent_math_layout(font_name) if isinstance(font_name, str) else None
                    if layout is None or not isinstance(font_name, str):
                        if isinstance(font_name, str):
                            decode_pi_span(span_dict, font_name)
                        previous_char = next(
                            (
                                char
                                for char in reversed(span_dict.get('chars', []))
                                if char.get('char', '').strip()
                            ),
                            previous_char,
                        )
                        continue
                    if differences is None:
                        differences = (
                            read_font_differences(input_path, is_advent_math_font)
                            if input_path is not None
                            else {}
                        )
                    previous_char = decode_span(
                        span_dict,
                        layout,
                        differences.get(base_font_name(font_name), {}),
                        previous_char,
                    )
