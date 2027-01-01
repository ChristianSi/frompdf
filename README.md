# frompdf

frompdf is a fast command-line tool that converts PDFs into clean,
structured Markdown.

Rather than dumping text line by line, frompdf reconstructs the structure of
a document from its layout and typography: paragraphs flowing across columns
and pages, headings at several levels, lists, block quotes, tables, pictures
with their captions, footnotes, bold and italic text, and superscripts and
subscripts. Running headers and footers are removed, words hyphenated at
line ends are rejoined, and page numbers can be kept as markers in the text.
Scanned documents with an OCR text layer are supported as well.

The result is well suited for
[RAG](https://en.wikipedia.org/wiki/Retrieval-augmented_generation) and
similar workflows, for reading and searching, and for turning read-only PDFs
into editable text.

frompdf works with the text and drawings that a PDF contains, using
carefully tuned heuristics rather than machine-learning models. It runs
quickly on an ordinary CPU, needs no GPU or model downloads, and gives the
same output on every run. ML-based tools such as
[Docling](https://www.docling.ai/) may handle some layouts better, but at a
considerably higher computational cost.

frompdf is released under the permissive MIT License. This can make it easier
to use, modify, and integrate than tools based on
[PyMuPDF](https://github.com/pymupdf/PyMuPDF), which is available under the
GNU AGPL or a commercial license.

## What frompdf does

Run `frompdf file.pdf` to convert a PDF. For an input named `file.pdf`,
frompdf writes:

- `file.md` - Markdown output
- `file-img/` - the pictures of the document as image files, if it has any

With diagnostic options, it can also write:

- `file-lines.csv` - extracted line records with page, block, geometry, font
  size, and weight data
- `file-pagenos.csv` - raw PDF page numbers mapped to detected or safely
  inferred visible page labels

If `file.md` already exists, frompdf renames it to `file.md.bak` before
writing the new output. An existing `file-img` directory is renamed to
`file-img.bak` in the same way.

## Markdown features

frompdf detects and renders:

- paragraphs, joined across column and page boundaries, with multi-column
  pages read column by column
- headings at several levels, derived from the document's typography
- subtitles, author names, and chapter labels near a document title, rendered
  as bold paragraphs, so that section headings keep the levels right below
  the title
- block quotes, including epigraphs and quoted verse
- bulleted and numbered lists, rendered as compact Markdown lists
- algorithms and other code listings with line numbers, rendered as fenced
  code blocks
- tables, rendered as pipe tables, including tables continuing across pages
- pictures, such as photos, plots, and diagrams, written as image files and
  referenced from the Markdown output
- captions of figures and tables, kept with them and set in italics
- footnotes, collected into Notes sections
- bold and italic text, rendered as `**bold**` and `*italic*` emphasis
- hyperlinks to web addresses and other absolute URIs, rendered as
  `[text](uri)`; links within the document are left out, and a URL or DOI
  set out in the text, which already shows its target, stays plain text
- inline superscripts and subscripts, preserved as `<sup>` and `<sub>` tags
- math set in TeX fonts and in the fonts of major journal publishers, decoded
  to Unicode, with inline fractions written on one line
- deliberate line breaks, such as in addresses, epigraphs, verse, and tables
  of contents, preserved as hard line breaks (a trailing backslash)
- words hyphenated at line ends, rejoined based on the document's own
  spelling, and URLs and DOIs broken across lines, including URLs without a
  scheme, such as `example.org/path/`, broken after a path separator
- running headers and footers, which are removed, and the visible page
  numbers found in them
- optional page-boundary markers embedded in the Markdown output
- escaping of text that Markdown would otherwise read as syntax

## Requirements

- Python 3.11 or newer
- `pypdfium2`, `Pillow`, and `numpy`, installed through this package's
  dependencies

## Installation

### Install the latest release from PyPI

Install the latest published version with `pip`:

```bash
pip install frompdf
```

For an isolated command-line installation, use `uv`:

```bash
uv tool install frompdf
```

Alternatively, use `pipx`:

```bash
pipx install frompdf
```

All three options make the `frompdf` command available in your environment.

### Install from a repository checkout

From a checkout of this repository, install the package in editable mode:

```bash
pip install -e .
```

This makes the `frompdf` command use your local source code, including any
changes you make.

To use `pipx` with a local checkout, install in editable mode as well:

```bash
pipx install -e .
```

## Usage

Convert a PDF:

```bash
frompdf ./document.pdf
```

Example output:

```text
document.md written
```

### Page markers

Use `-m` or its long form `--page-markers` to embed page boundaries in the
Markdown itself:

```bash
frompdf -m ./document.pdf
```

Each source page starts with a marker such as `[[PAGE:7]]`, containing its raw
PDF page number. When a different visible page label was detected or safely
inferred, the marker includes that label too, as in `[[PAGE:7|VISIBLE:9]]`.
The `VISIBLE:` field distinguishes the visible label from the raw page number,
matching the `visible` column of the `-pagenos.csv` file, including for
compound visible labels such as `[[PAGE:2|VISIBLE:51:2]]`. The markers remain
visible as plain text when the Markdown is rendered. A parenthesis directly
following a marker is escaped as `\(`, so it does not turn the marker into a
link, and `[[PAGE:` occurring in the source text is escaped as `[\[PAGE:`, so
it cannot be mistaken for a marker. Markers are placed after Markdown prefixes
such as `## ` for headings and `> ` for block quotes. A horizontal rule or
code block starting a page follows its marker as a separate paragraph, since
it would not be recognized on the marker's line. A paragraph or block
quote continuing on the next page contains the marker where that page's text
starts; a word split across the boundary stays on its starting page. Collected
notes retain their source pages, so markers can move backward in page order
and can occur inside a continued note. In tables, a marker starts the first
header cell, or the text of a cell where a table continues on the next page,
with its pipe escaped as in `[[PAGE:7\|VISIBLE:9]]`.

### Footnotes

Detected footnotes are collected in endnote-style "Notes" sections, with their
original numbers. A single uninterrupted numbering sequence is placed at the
document end under H2. When numbering restarts, each group prefers a following
heading at the level of the shallowest section it covers. This keeps notes
spanning several sections out of individual subsections. Notes numbered anew
on each page, or marked by symbols such as `*` and `†`, follow the last
paragraph starting on their page instead.

A boundary before the next group starts takes priority over a later major
heading. Nearby restarts can also place old notes before a mid-page heading
above their footnote area. Without a following heading, notes go at the end.

Generated headings default to H2 for one Notes section or H3 for several.
Before a deeper heading, Notes matches that level so the following section
does not become its child (H4 before H4, for example). A trailing group among
several uses at least the level of the sections it covers. Groups sharing a
destination share one Notes heading, with separate lists to preserve restarts.

Choose a different section title with `-n` or its long form `--notes-title`:

```bash
frompdf -n Anmerkungen -m ./document.pdf
```

### Diagnostic options

Write diagnostic CSV files with `--dump-lines` and `--dump-pagenos`:

```bash
frompdf --dump-lines --dump-pagenos ./document.pdf
```

Example output:

```text
document-lines.csv written
document-pagenos.csv written
document.md written
```

`--dump-lines` writes the extracted line records. `--dump-pagenos` always
writes one mapping row per PDF page. Missing visible labels are written as
`?`; gaps are filled when surrounding Arabic or Roman page labels determine an
unambiguous value. The page-marker and diagnostic options are independent;
they can be combined or used separately, and `--page-markers` and
`--dump-pagenos` use the same page-number mapping.

### Lists

Lines starting with a bullet, dash, or number become Markdown list items,
together with following lines indented past the marker. Bullet glyphs such as
`•` mark list items on their own. Dashes and numbers also start ordinary
wrapped lines, as with a parenthetical dash or a date such as `23. Dezember`,
so they need at least two aligned items with consecutive numbers, and the
first item must follow a deliberate break, such as a short line, a colon, or
extra spacing. Numbers without a period or parenthesis, as in some reference
lists, need at least three items, most of which wrap onto hanging-indented
continuation lines. Numbered lines of code become [listings](#listings)
instead.

Bullets of all kinds become `-`. Numbered items keep their numbers and use
`.`, or `)` where the source has `3)` or `(3)`. Lists are written compactly,
without blank lines between items, and continuation lines are indented to the
item text. Lists are never block quotes, even when they are indented, and
items continue across page boundaries. Bullets that symbol fonts such as
Symbol or Wingdings map to private-use code points are restored.

Nested lists are not recognized; deeper-indented lines continue the item,
after a hard line break, since wrapped text never starts right of the item's
text. Entries with a hanging indent but no marker, as in many bibliographies,
remain separate paragraphs.

### Listings

Algorithms and other code whose lines are numbered become fenced code blocks.
They need at least five lines with consecutive numbers, as `7` or `7:`, whose
text starts at two or more levels of indentation. Comments and wrapped lines
without a number may come in between. Line numbers are kept, since the text
may refer to them, and each level is indented by four spaces. A listing
continuing on the next page is written as two code blocks.

Code blocks cannot hold markup, so bold and italics are dropped, and scripts
are written as in `x_i` and `2^{n+1}`. Captions and lines above the first
numbered one, such as `Input:`, stay ordinary text. Code without line numbers
or without indentation is not recognized.

### Tables

Tables drawn with rules become pipe tables, the table syntax supported most
widely by Markdown renderers. A table needs horizontal and vertical rules
connected to each other, with at least one vertical rule between columns, as
in fully ruled grids or booktabs-style tables with column rules. Columns lie
between vertical rules, and rows between horizontal ones. Where a table has
no rules between its body rows, a header ruled off below forms one row, and
each line with text in the first column starts another.

Tables without vertical rules need a rule above and below their header, of
the same width, and their columns need clear gaps between them, separating
the header labels. Such a table ends at another rule of that width, or
continues on the next page.

A table at the bottom of a page continues at the top of the next one when its
header is repeated there or its columns line up. The repeated header and a
caption such as "Table 1 (continued)" are dropped. A first row without text in
the first column continues the row before it, if no rule closed the table at
the bottom of the page or its text continues in lower case; otherwise it stays
a row of its own.

Pipe tables have a single header row and no cells spanning rows or columns.
Header rows below a header cell spanning several columns are combined with it,
joining its label with each label below. Other cells spanning rows or columns
show their text in their first row and column, leaving the others empty. Rules
dividing a cell's text without lining up with rules in other columns separate
its parts by `<br>` tags, as do paragraphs set with hanging indents within a
cell. Header cells drop bold, which renderers apply to them anyway. Pipes in
cell text, including those of page markers, are escaped as `\|`. Columns are
aligned with spaces unless that makes rows longer than 120 characters.

Tables without any rules are not recognized yet and remain ordinary text.

### Images

The pictures of a document are written as image files to a directory next to
the Markdown output, named like the PDF with `-img` appended. The Markdown
output references them where they occur, without alternative text:

```markdown
![](document-img/p3-1.png)

**Figure 2** *The caption of the picture.*
```

The files are named by the page of the picture and its number on that page.
Both numbers are padded with zeros so that the names sort in order: in a
document of 10 to 99 pages, the first picture on page 3 is `p03-1.png`, and
on a page with 10 or more pictures, they are numbered `01`, `02`, and so on.
Each picture is cut from its page as the PDF shows it, at 300 pixels per
inch: photos, screenshots, vector drawings such as plots and diagrams, and
the text lying within them, such as tick values, axis titles, and legends.
This text is part of the image and therefore left out of the Markdown output.
Pictures made of images only keep the resolution of their images if it is
lower. Photos are written as JPEG files, all other pictures as PNG files.

Pictures are recognized from the drawings of a page, not from their
captions, so they are found in documents of any language. Regions of
drawings count as pictures if they contain an image or vector paths with
curves or diagonal lines, and are not very small. Rules and plain rectangles
alone, as in tables and boxes around text, are no pictures, unless axes, a
horizontal and a vertical rule meeting at a corner, join them into a chart,
as in bar charts. The parts of a
figure that lie close together, such as the panels of a plot, form a single
image. Pictures without a caption must cover at least 12 cm², so small
logos, icons, and other ornaments are skipped; captioned pictures may be
smaller, such as thin strips cut from screenshots.

Text of the document is never cut into an image. Images and other drawings
with running text on them are treated as backgrounds or frames, so that
scanned pages with a text layer, covers, and framed notes stay text. Text
around a picture belongs to it only if it runs vertically, is set in a font
that occurs in pictures only, or consists of numbers or a few characters in
small type, such as tick values. Everything else, such as a caption, ends
the picture and stays text. Logos, rules, and other drawings repeated at the
same place on several pages are skipped as page furniture.

The text directly below a picture is its caption if it is set in smaller
type than the body text, starts in bold or italics, or starts with a figure
label, such as `Fig. 3`, `Figure 2.1`, or `Abb. 4a`. Text beside a picture
is its caption if it is set like one and starts with a figure label.
Captions are set in italics, except for their bold parts, such as a leading
`**Figure 2**`. Pictures and their captions are taken out of the flow of the
text, so a paragraph interrupted by a picture continues past it, and the
picture follows it with its caption.

Use `-I` or its long form `--no-images` to write no image files and no
references to them:

```bash
frompdf -I ./document.pdf
```

The text within pictures is still left out of the Markdown output.

If the directory for the images already exists, frompdf renames it by
appending `.bak`, replacing an older backup. It only does so for directories
that contain nothing but image files as written by frompdf. If a directory
of that name holds anything else, frompdf stops without changing it; rename
it, or use `--no-images`.

Pictures on rotated pages are not written as images yet. Larger logos that
occur only once, as on a first page, are.

### Scanned documents

Many scanned PDFs carry the text recognized by OCR as an invisible text layer
over the page images. frompdf reads this text layer; it does not run OCR
itself, so scans without one need to be processed by an OCR tool such as
[OCRmyPDF](https://ocrmypdf.readthedocs.io/) first.

OCR engines only estimate where their lines start and end and how large
their type is, and often drop hyphens at line ends. frompdf therefore
measures each line of the text layer against the scanned page below it: its
ends, its baseline, and the height of its letters. Paragraphs, headings,
columns, indents, and footnotes are then recognized as in other PDFs, and
words hyphenated at line ends are rejoined where the scan shows a hyphen.
Spaces that the OCR engine inserted within words, as in letter-spaced small
capitals, are removed, and the bold type that OCR engines often guess for
small or heavily inked text is ignored.

### Superscripts and subscripts

Small, raised or lowered characters in running text retain their position
using inline HTML tags, for example `text<sup>2</sup>` and
`GaV<sub>4</sub>S<sub>8</sub>`. Rendering these tags requires a Markdown
viewer that allows HTML. Detected footnote labels are still written as
ordinary numbered list markers, such as `2. `.

Detection uses character size and position relative to nearby ordinary text,
including when a PDF reports placeholder font sizes or mixes scripts into
ordinary spans. Scripts within scripts are nested, as in
`argmax<sub>r∈[R]<sup>s</sup></sub>` and
`n<sup>O(c<sup>2</sup>)</sup>`, and limits set below an operator follow it as
a subscript. Standalone scripts and complex display math may remain plain
text. Diagnostic line CSVs retain plain text and include `ranges` with decoded
character offsets, for scripts as well as bold and italic text.

### Bold and italics

Bold and italic text is recognized by font names, such as `Times-Bold` or
`LMRoman10-Italic`, and the italic flag of PDF fonts. Letters in math italic
fonts, such as TeX variables, are italic as well. Other math fonts, holding
symbols and operators, are ignored even when flagged as italic. A style used
for most of a document's text is its body style and is not marked either.

Some PDFs name their fonts by opaque hashes, such as `AdvOTcb88df00`, and
report no weights. Such a font counts as bold if the strokes of its letters,
measured from their outlines, are at least 1.4 times as wide as those of the
body font. Other fonts whose names tell no style and which report no weight
count as bold if their strokes are at least twice as wide.

Bold and italic parts of paragraphs, block quotes, and notes are rendered as
`**bold**` and `*italic*`, as are completely styled blocks. Headings and the
bold paragraphs used for subtitles and author names never get additional bold,
and italics covering all of their text are dropped; partial italics remain.

Emphasis is adjusted where Markdown would not render it as intended. List and
quote markers stay outside of it, and page markers interrupt it. Punctuation
and symbols at the edges move outside where a delimiter next to a letter could
not open or close, as in `*word*.next` rather than `*word.*next`, and so do
scripts. Where bold and italic ranges partly overlap, the shorter one loses
the overlap. A rare kind of opening delimiter inside a word, which Markdown
could read as closing the surrounding emphasis, is dropped.

## Limitations

PDFs rarely record the structure of a document, so frompdf infers it from
layout and typography. This works well for most books, articles, and reports,
but unusual layouts can still trip it up:

- headings can occasionally be missed, or short emphasized text taken for a
  heading
- nested lists and code without line numbers are not recognized, nor are
  tables without any rules
- heavily designed pages, such as magazine layouts, can come out in an
  awkward reading order
- picture detection can leave a label at a picture's edge in the text, or
  cut it into the image

The diagnostic CSV files make it easy to see why a specific line or block was
classified the way it was.

## Planned direction

Planned next improvements include:

- detection of nested lists and of code without line numbers
- correction of font-encoding and ligature-related text extraction errors
- additional output formats such as HTML, EPUB, ODT, and DOCX

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md) for development setup, style rules,
testing commands, and guidance for contributors and coding agents.

Release history and unreleased changes are recorded in
[CHANGELOG.md](CHANGELOG.md).

## Acknowledgements

Development of frompdf has benefited from assistance by
[GPT](https://developers.openai.com/api/docs/models) in
[Codex](https://learn.chatgpt.com/docs/codex/ide) and
[Claude Opus](https://www.anthropic.com/claude/opus) in
[Claude Code](https://code.claude.com/docs/en/overview), including support
with coding, testing, and documentation.

## License

frompdf is distributed under the MIT license. See [LICENSE.txt](LICENSE.txt).
