# Contributing

This project is early and heuristic-heavy. Good changes are usually small,
easy to inspect, and checked against real PDFs.

These notes are for contributors working on the project.

## Development setup

Use Python 3.11 or newer.

From the repository root, install in editable mode:

```bash
pip install -e .
```

For an isolated CLI install with `pipx`, use editable mode if you want local
code changes to be picked up:

```bash
pipx install -e .
```

## Coding style

The project uses Ruff and basedpyright. Important local style settings are in
`pyproject.toml`:

- Python line length: `100`
- Python quote style: single quotes
- Ruff lint rules: `E`/`F` for pycodestyle and Pyflakes checks, `I` for
  import sorting, `UP` for Python syntax upgrades, and `B` for bugbear checks
- basedpyright mode: `standard`

Custom-written Markdown files in the repository should usually be wrapped at
78 characters. Headings, code blocks, tables, URLs, literal paths, and
generated output may be longer.

Use sentence case for Markdown headings, retaining the standard capitalization
of proper nouns and acronyms.

Before considering a code change done, run:

```bash
basedpyright
python -m compileall -q src/frompdf
python -m unittest discover -s tests
ruff format --check src tests
ruff check src tests
```

If formatting is needed:

```bash
ruff format src tests
```

Add notable user-facing changes to the `Unreleased` section of `CHANGELOG.md`.
When preparing a release, rename that section to the new version and release
date, then add a fresh `Unreleased` section above it.

## Running unit tests

The complete unit test suite can also be run from the `tests` directory:

```bash
cd tests
make
```

This Makefile is independent of the corpus conversion targets in
`tests/pdf-corpus`.

## Adding unit tests

There is no need to redundantly unit-test high-level extraction behavior that
is already covered by comparisons against expected files in `tests/pdf-corpus`.
Instead, add focused unit tests for helper functions, especially for corner
cases and details that high-level PDF-based tests might not cover.

When adding unit tests:

- Include both positive cases and conservative negative cases for heuristics.
- Prefer small synthetic fixtures that make the relevant inputs and expected
  behavior easy to understand.
- Keep tests deterministic and use temporary directories for generated files;
  do not write into `tests/pdf-corpus`.
- Follow the existing `unittest` structure and use descriptive test names.
- Run `cd tests && make` before submitting changes.

## Testing with the PDF corpus

The semi-manual corpus lives in `tests/pdf-corpus`.

Run conversions:

```bash
cd tests/pdf-corpus
make extract
```

Compare generated outputs with opt-in expected files:

```bash
make diff
```

Show full diffs:

```bash
make vdiff
```

Calling `make` runs `extract` and then `diff`.

Expected files use `.expected.` in the filename. For example:

```text
file.expected.md
file.md
```

Only files with expected counterparts are checked by `make diff`. Other
generated files are useful for visual inspection and debugging.

## Working with corpus outputs

Be careful with generated corpus files. They are often used for manual
comparison, not only automated pass/fail testing.

Do not regenerate or overwrite corpus outputs unless that is part of the task.
For quick checks, copy a PDF to `/tmp` and run `frompdf` there:

```bash
cp tests/pdf-corpus/example.pdf /tmp/example.pdf
frompdf /tmp/example.pdf
```

## Heuristic guidelines

Prefer conservative recognition. Missing a heading, quote, or special block is
usually easier to fix later than incorrectly converting ordinary body text.

When changing a heuristic:

- inspect the relevant `-lines.csv` output
- check the raw page data from `text_extraction.py` when the CSV is not
  enough
- test at least one positive example and one likely regression example
- document new constants or thresholds close to the code that uses them
- keep the behavior explainable from line geometry, font size, font weight,
  repetition, or page metadata

Avoid adding broad rules based on one PDF unless the rule is guarded by
signals that make sense in other documents too.

## Making a release

Only the maintainer makes releases. Contributors don't need to change the
version, tag commits, or upload anything.

The steps below need the `dev` extra (`pip install -e '.[dev]'`), PyPI
credentials in `~/.pypirc`, and a logged-in GitHub CLI (`gh auth login`).
Set the new version once for the commands that follow:

```bash
version=X.Y.Z
```

1. Make sure the working tree is clean, `main` matches `origin/main`, and the
   checks listed under [Coding style](#coding-style) pass, as well as
   `make diff` in `tests/pdf-corpus`.

2. Set the new version in `pyproject.toml`.

3. In `CHANGELOG.md`, rename the `Unreleased` section to the new version and
   release date, as in `## X.Y.Z - YYYY-MM-DD`, then add an empty
   `## [Unreleased]` section above it.

4. Build the distributions into a fresh directory and check them:

   ```bash
   rm -rf /tmp/frompdf-dist
   python -m build --outdir /tmp/frompdf-dist .
   twine check --strict /tmp/frompdf-dist/*
   ```

   The fresh directory keeps files from earlier builds, such as those in
   `dist/`, from being uploaded. Optionally, install the wheel into a new
   virtual environment and convert a PDF with it.

5. Commit, tag, and push:

   ```bash
   git add CHANGELOG.md pyproject.toml
   git commit -m "Release v$version"
   git tag -a "v$version" -m "frompdf $version"
   git push origin main "v$version"
   ```

6. Wait until CI passes for the pushed commit, for example with
   `gh run watch`.

7. Upload to PyPI. A version can't be replaced once it has been uploaded, so
   fix any problems before this step. To try the upload first, add
   `-r testpypi` to upload to TestPyPI instead.

   ```bash
   twine upload /tmp/frompdf-dist/*
   ```

8. Create the GitHub release, using the new changelog section as notes:

   ```bash
   awk -v v="$version" 'index($0, "## " v " ") == 1 {f=1; next} /^## /{f=0} f' \
       CHANGELOG.md | sed '/./,$!d' \
     | gh release create "v$version" --title "v$version" --notes-file -
   ```

9. Check the release by installing it into a new virtual environment with
   `pip install "frompdf==$version"` and running `frompdf --help`. Also check
   that the README renders correctly on the PyPI project page.

## Implementation notes

Keep this section in sync when a change adds or removes modules, changes the
core records or block types, or alters the pipeline stages described below.

The implementation is split into focused modules under `src/frompdf`:

- `advent_fonts.py` decodes the glyphs of Advent 3B2 math fonts, which clone
  TeX's math fonts under wrong glyph names, by their positions in the TeX
  layouts, and joins line records that the text extraction split after
  them. It also decodes the misnamed glyphs of Advent pi fonts that have
  been seen in documents.
- `blocks.py` turns segmented lines into blocks, classifies block quotes and
  headings, and coordinates within-block text repair.
- `cli.py` implements the command-line interface.
- `continuations.py` recognizes text continuing at the top of the next column
  or page and assembles page-aware text fragments for blocks and notes.
- `detached_scripts.py` reattaches scripts that the text extraction set
  apart from their lines and merges the pieces of split denominators.
- `emphasis.py` adjusts bold and italic ranges so their Markdown delimiters
  are valid and nested, and renders scripts and emphasis together.
- `equations.py` recognizes display equations running over several lines,
  set off from the text, with operators or relations at their line breaks,
  or with the rows of cases beside a tall brace.
- `escaping.py` escapes text that Markdown would otherwise read as syntax,
  checking inline characters everywhere and block syntax at line starts.
- `figures.py` recognizes pictures from the regions of the drawings of a
  page, tells their labels from the text of the document, finds the boxes to
  cut from the page, and collects their caption lines.
- `font_encodings.py` reads the glyph names that the `/Differences` of font
  encodings assign to character codes from the raw PDF, including compressed
  object streams.
- `footnotes.py` detects numbered bottom notes, assembles continuations with
  page-aware text, and places numeric groups in Notes sections.
- `front_matter.py` renders subtitles, author names, and chapter labels near
  document titles as bold paragraphs and drops ornaments between them.
- `glyph_repairs.py` reduces glyphs mapped to lists of alternative spaces or
  dashes, or to a math symbol with a variation selector, to one character,
  repairs detached diacritics, removes icon-font glyphs, decodes glyphs of
  TeX math extension fonts and capitals of blackboard bold fonts, replaces
  the stacked pieces of tall delimiters with the delimiter, and restores
  private-use bullets of symbol fonts.
- `glyph_weight.py` recognizes bold fonts whose names do not tell their
  style by the stroke widths of their glyph outlines, compared with those of
  the body font.
- `heading_candidates.py` identifies compact centered titles using caps or
  italic styling, established body columns, which a title may span, and
  surrounding whitespace.
- `images.py` renders the boxes of pictures from their pages with pypdfium2,
  in parallel, and writes them as image files to a directory that is moved
  aside safely if it exists.
- `line_breaks.py` recognizes deliberate line breaks within blocks, where the
  next word would have fit on the line or the font changes after a short line,
  unless the next line keeps the face the short line ends in, extending them
  to all line ends of blocks set line by line in short centered lines. A
  line's measure is the usual right edge of the page's lines sharing its left
  edge, in no visibly larger type, leaving out lines reaching into the next
  column unless the line does so itself; a line split into pieces is measured
  from where its first piece starts. It also finds passages set off from
  the text line by line, such as quoted verse, whose line ends break even
  before a sentence continuing in lower case.
- `line_features.py` compares the font sizes, faces, and styles of lines and
  tells whether pieces lie on the same physical line or line of running text,
  along with other line-level traits such as sentence ends and vertical
  setting.
- `line_scripts.py` recognizes the superscript and subscript ranges of a line,
  judged against the other pieces of its visual line, and marks fraction
  denominators, stacked fractions, and limits stacked below a line.
- `line_typography.py` reads the font sizes, names, weights, and faces of the
  extracted spans, finds bold and italic ranges, and provides the shared box
  and character helpers used by the line modules.
- `lines.py` flattens the extracted page data into line records with geometry,
  typography, words, and inline script, bold, italic, and link ranges, marking
  fraction denominators and limits stacked below a line.
- `links.py` reads the areas of link annotations leading to absolute URIs
  with pypdfium2, and resolves link ranges for serialization: it merges the
  pieces of a link, trims punctuation at its edges, and drops links whose
  text shows their target.
- `listings.py` recognizes listings of code, such as algorithms, by their
  consecutive line numbers and levels of indentation, and writes out their
  lines with both.
- `lists.py` recognizes bulleted and numbered list items and their
  continuation lines, indented past the marker or, for items set as
  paragraphs, at the margin, using marker alignment, consecutive numbering,
  and deliberate breaks before weakly marked lists.
- `models.py` defines line, page-number, and Markdown block records.
- `ocr_models.py` defines the records of the ink of rendered pages and of the
  lines measured from the OCR text layers over them.
- `ocr_scan.py` measures the lines of OCR text layers against the ink of their
  rendered pages, finding their ends, baselines, heights, and line-end
  hyphens, as well as printed rules and dark borders along the edges of a
  scan.
- `ocr_sizes.py` groups the measured sizes of a document around their most
  common values, and remeasures or estimates lines that the text layer
  places far from its typical placement.
- `ocr_text.py` coordinates the repair of OCR text layers, invisible or
  covered by their scans: it replaces their line boxes, font sizes, and
  missing line-end hyphens by what the scan shows, drops the spaces within
  words that the scan shows as one, and sets the text layers in regular
  faces.
- `ocr_words.py` matches the words of a line's text with those of its ink,
  drops spaces within words that the scan shows as one, and inserts spaces
  that it shows between them.
- `output.py` writes diagnostic line and page-number CSV files and serializes
  Markdown output.
- `page_context.py` collects the columns, hanging-indent regions, and line
  rhythm of a page and judges indentation, line fullness, and line spacing
  against them. Hanging-indent regions reaching a page edge continue on the
  adjacent page where its lines at that edge use the same edges.
- `page_edges.py` detects and removes headers and footers, including notices
  running vertically along a side margin, extracts visible page labels, and
  safely completes unambiguous label sequences.
- `page_workers.py` works on the pages of a PDF in parallel worker
  processes, each with the document open, as pdfium is not thread-safe.
  Functions run in workers get copies of their arguments, so changes to
  them only reach the caller through their results.
- `pipeline.py` coordinates extraction and classification.
- `reading_order.py` orders intact extracted blocks within page regions and
  detected columns.
- `rules.py` reads horizontal and vertical rules, such as table borders, from
  the vector paths of each page with pypdfium2, as well as all visible
  drawings: paths with the number of their curves and diagonals, shadings,
  and images with their size in pixels, leaving out fully transparent ones.
- `segmentation.py` combines extracted block hints with page-local geometry
  and typography to find Markdown block boundaries.
- `regrouping.py` regroups the extracted lines and blocks of each page where
  display math sets pieces apart: stacked delimiter pieces, equation numbers,
  and the pieces of display equations.
- `script_groups.py` groups the script glyphs of a visual line that share a
  size and level, along with the symbols and spaces between them, and nests
  the smaller scripts within them, across the records of the line.
- `scripts.py` slices and joins annotated plain text, preserving inline
  ranges through text repair, and renders `<sup>`/`<sub>` tags at serialization.
- `tables.py` recognizes tables framed by connected rules, or ruled off around
  their header with columns separated by gutters, infers their rows, columns,
  and spanning cells, splits lines into the pieces of each cell, and joins
  tables continuing on the next page.
- `text_extraction.py` reads the characters of each page with pypdfium2,
  with their boxes, fonts, and rotations, and groups them into spans, lines,
  and blocks in a rough reading order. It is adapted from `pdftext`, whose
  license is in `LICENSE-pdftext.txt`; keep changes to it minimal and add
  new grouping rules elsewhere, as in `regrouping.py`.
- `unhyphenation.py` repairs words, unspaced dashes, and URLs split across
  physical lines, using document-wide evidence where available. This
  includes the parts of hyphenated compounds, which decide on hyphens within
  compounds.
- `word_spaces.py` inserts spaces that a PDF only shows as gaps between words,
  and drops those that pdfium generates between a script and punctuation
  touching it.

Important concepts:

- `Line` in `models.py` is a flattened record from the extracted page data.
  It records whether the extracted text had whitespace at its edges, which
  tells whether pieces of one visual line need a space between them, whether
  it is the denominator of an inline fraction ending the preceding record, and
  whether it belongs to the limits below the last word of the record before
  them, as under `argmax`. The numerator and denominator of a fraction
  stacked within a line of a display equation have a slot: the box they take
  up in that line, which decides whether they share a visual line with
  other pieces. It also records where the text after its first word
  starts, which is where a list item's text follows its marker, and the
  horizontal extent of each word, which tells the table cells its pieces
  belong to.
- `InlineRange` records superscript, subscript, bold, italic, or link
  offsets in decoded plain text. Ranges of different kinds may overlap. A
  script within a script of the same kind is covered by two ranges of it.
  Lines, blocks, and text fragments retain these ranges until serialization.
  Links are `LinkRange` records, which add the URI they lead to; code
  shifting or clipping ranges copies them with `dataclasses.replace`, so
  links keep their targets.
- `PageNumber` in `models.py` stores the raw page number and optional visible
  page number.
- `Block` in `models.py` is the base Markdown block type.
- `Paragraph`, `StrongParagraph`, `BlockQuote`, `Heading`, `Footnote`,
  `ListItem`, `Listing`, `Table`, and `Image` in `models.py` are supported
  block subclasses. `Listing` holds the verbatim text of a code block,
  including its line numbers and indentation. `Image` holds the path of the
  image file written for a picture. `StrongParagraph` is a paragraph rendered
  in bold. `ListItem` holds its Markdown list marker. `Table` holds
  `TableCell` records with their row and column spans and its number of header
  rows. `TextFragment` retains the source page and preceding whitespace of
  each piece of a block's text, so page markers can occur within paragraphs,
  block quotes, and notes.
- `HARD_LINE_BREAK` in `models.py` marks deliberate line breaks in block text
  until serialization renders them as a trailing backslash, or as `<br>` in
  table cells.
- `Rule` in `rules.py` is a horizontal or vertical rule in the coordinates
  of the extracted text. `TableLayout` in `tables.py` holds a recognized
  table's source lines, its frame on each page, and its cells with the line
  pieces of their parts, which may continue on the next page. `Drawing` in
  `rules.py` is a visible path, image, or shading with its box. `FigureLayout`
  in `figures.py` holds a picture's box on its page, the lines of text within
  it, its caption lines, and the path of its image once written.
- `extract_markdown` in `pipeline.py` returns a list of blocks.
- `markdown_to_text` in `output.py` serializes blocks as Markdown.

The current pipeline is roughly:

1. Read the characters of each page from pdfium. Characters outside the
   Basic Multilingual Plane, which pdfium reports as the two halves of a
   UTF-16 surrogate pair, are combined. Words drawn twice at the same place,
   as for fake bold, are dropped. Characters are grouped into spans, which
   end where the font or rotation changes, after a line break or a line-end
   hyphen, and before a superscript; spans into lines, which end after such
   breaks and before a span starting below the line; and lines into blocks,
   by the distances between their centers compared with the median distances
   on the page. Blocks are sorted top to bottom, then left to right. Then
   lines and blocks are regrouped where display math sets pieces apart,
   taking the lines of each page in the order of the PDF. The stacked
   pieces of a tall delimiter form one line. An equation number set at least
   a line's height beside a line, on a baseline shifted by 0.4 of it, as
   beside a denominator, starts a line of its own. A block continues with a
   block starting right of all of it, within 0.75 of its height, beside its
   last line, as the pieces of a display equation, which pdfium reports as
   lines of their own wherever the baseline changes; a numerator starts
   where its wider denominator below it starts. An equation number beside a
   block belongs to it. Mathematical italic letters of math italic fonts become plain letters,
   as these fonts are rendered in italics. The links, rules, and drawings of
   a page are read along with its text. Steps 1 to 3 work on each page in
   parallel, as far as they need no other pages, see `page_workers.py`.
2. Take the geometry of hidden text over ink, as OCR places it over or
   below scanned pages, from the page rendered at 300 pixels per inch, as
   the OCR geometry is only estimated. Text is hidden if drawn invisibly, or
   painted before an opaque image covering most of its page. The text layer
   is set in the regular faces of its fonts, as the OCR engine only guesses
   bold. A line's OCR size is the most common size of its characters. Each
   line's ink starts near its text and continues across gaps of up to one
   and a half OCR sizes, ending before the next line on the same visual
   line, and before any line overlapping its height that starts right of its
   text, as one across a narrow gutter. Its baseline is where the ink drops
   the most for its share, its top where it rises from the sparse level of
   ascenders, or, in capitals and digits, where it starts, measured in
   segments of a few ems and taken as their medians. Lines mostly in
   lowercase show their x-height, taken as half an em, lines of capitals
   and digits their cap height, taken as 0.7 em; the sizes of the document
   are grouped within 10% around the most common ones. A line of capitals
   or digits closing its extracted block below a lowercase line of about the
   same OCR size, as a year ending a bibliography entry, and other lines
   take the size of the nearest such line of their extracted block or
   column. A bar ending the ink below the x-height, as wide as a hyphen,
   becomes a hyphen unless the text already ends in a dash of any script.
   The words of each line are matched in order with the words of its ink,
   set apart by gaps of at least 0.15 em, by their widths. Marks and
   punctuation outside the middle of the x-height, in the ink and as words
   of the text, belong to the nearer word. Spaces between words with letters
   or digits matched with a single word of the ink are dropped, unless the
   ink shows a separate mark above the letters there, as an apostrophe that
   the OCR engine read as a space, and the characters beside the space do not
   show one. Lines whose measured size is not trusted keep their spaces.
   Line boxes span the ink, with the characters spread along them.
   Decode the glyphs of the math fonts of Advent 3B2, whose Unicode
   mappings follow wrong glyph names, as the characters they show; glyphs
   without a mapping are identified by the glyph names that their font codes
   have in the font's encoding. Join the line records that the text
   extraction split after such a glyph with font code 2, which it takes for a
   hyphen ending the line. Glyphs of Advent's pi fonts, whose layouts are
   unknown, are decoded where they have been seen in documents. Reduce glyphs
   whose Unicode mapping lists alternative characters, all whitespace or all
   dashes, to a space or their first dash, and a math symbol followed by
   VARIATION SELECTOR-1, as TeX's big operators are mapped, to the symbol.
   Repair detached, geometrically positioned diacritics in the raw data,
   including the accents of these fonts, keeping a combining accent where no
   precomposed letter exists, remove glyphs from icon fonts, and decode TeX
   math extension glyphs that the text extraction reports by their font codes.
   Capitals of blackboard bold fonts become double-struck letters. The stacked
   pieces of tall delimiters, such as a brace spanning the rows of cases,
   become the delimiter. Restore bullets of symbol fonts, which the text
   extraction drops as private-use characters. Move scripts that the text
   extraction set apart, in a block of their own or stacked below or above
   another script, back into the line records they belong to; a record mostly
   in script size is measured against its largest glyphs. Merge touching
   records of small glyphs centered below a numerator into one denominator,
   which starts with a radical sign reaching down beside it from the
   numerator's record.
3. Flatten the result into line records with geometry, typography, and
   conservative character-level superscript/subscript annotations. When
   the text extraction puts small glyphs into a line record of their own,
   the other pieces of the same line of running text serve as the ordinary
   reference text, leaving out their own scripts. With real font sizes, these
   are all pieces of the line, in either order, and glyphs of a script's size
   next to the largest ones are small; otherwise, the adjacent pieces must
   mostly be in a larger size. Scripts are measured against the nearest
   ordinary glyph in their own font anywhere on the line, as glyph boxes span
   the ascent and descent of their font, or else the nearest one within reach,
   and the ordinary size is the one in which most of the width of a piece is
   set. Small records centered below small text ending the preceding record,
   with the line continuing after the wider of numerator and denominator, are
   marked as fraction denominators, and so are records in full size centered
   below text ending the preceding record that lies entirely above them, with
   a glyph in full size, as in display equations. In display equations, a
   numerator may also be a record of its own, raised above the line of the
   record before it, with the denominator lowered below that line, both
   larger than scripts and centered on each other, the wider of them starting
   right after the record before. Both then take up a slot within that line.
   Tall delimiters spanning several lines join no line of running text when
   scripts are judged. Neither part of a small
   fraction is a script of the text around it; a numerator in full size keeps
   its own scripts. Whitespace before a numerator centered over a wider
   denominator that starts right after the preceding text is dropped. Records
   of small text centered below a line's last word, which has letters in it,
   with the line continuing after them, are marked as its limits. Bold and
   italic ranges follow font names and the italic font flag. Fonts named by
   opaque hashes are bold if their strokes are at least 1.4 times as wide as
   those of the body font; fonts whose names tell no style and for which no
   weight is reported, if they are at least twice as wide. These fonts are
   found in the whole document before glyphs are repaired and lines are built
   page by page. Letters in math
   italic fonts are italic, with combining marks following them; other math
   fonts are ignored. A style covering most of the document's letters and
   digits is its body style and is dropped. Characters centered within the
   area of a link annotation leading to an absolute URI, other than a script
   or a local file, carry a link range; links within the document are ignored.
   Pieces of a link with the same target join across whitespace and across
   characters within a word that lie outside the link's areas.
4. Optionally dump the unfiltered line records to `-lines.csv`.
5. Detect and remove headers and footers, collecting visible page labels.
   First, vertical lines set entirely beside the horizontal text of their
   page are removed where the same text repeats on several pages, as
   download notices along the margin; pages with as many vertical as
   horizontal lines, as rotated tables, keep them. The remaining lines give
   the vertical text span at whose edges headers and footers are found.
6. Order the remaining lines by page region and detected column. Regions
   are cut at vertical gutters between columns, or else at horizontal gaps
   with columns on one side. Where no single horizontal cut exposes columns,
   as between a title and a footer spanning them, columns found after up to
   two further horizontal cuts count. A block ending where the first line
   of the block before it begins, on the same visual line, moves before
   that block.
7. Safely complete unambiguous page-label sequences and optionally dump them
   to `-pagenos.csv`.
8. Recognize tables framed by connected horizontal and vertical rules, read
   from the page drawings, with a vertical rule inside the frame. Columns lie
   between vertical rules. Horizontal rules separate rows where they bound
   all columns, or all columns subdivided between the same complete
   boundaries; elsewhere they separate parts of a cell's text. Without rules
   between body rows, lines starting in the first column start rows. Cells
   span rows or columns where rules are missing. Below a spanning header cell,
   rows of bold text extend the header. Without vertical rules, a top rule
   and a header rule of the same width frame the header, and the gutters of
   the body just left of header labels separate columns. Shorter rules within
   the header divide it into rows; labels above them span the columns they
   cover and do not separate columns. Without rules between body rows, an
   indented line with text only in the first column continues the row above.
   Such a table ends at a third rule or continues on the next page. Lines
   starting left of the other lines of a cell part, as with hanging indents,
   start parts of their own. A table ending its page joins a table starting
   the next page, after at most a caption marked as continued, if its header
   repeats or its columns line up; the repeated header and the caption are
   dropped. A first row without text in the first column joins the last row
   if the table was not closed by a rule or the row's text starts in lower
   case. Unclosed tables that do not continue are dropped. Tables are left
   out of all other blocks, which are split where a table lies between their
   lines on a page.
   Then recognize pictures, independently of the wording of captions, which
   only helps to tell captions without typographic evidence.
   Drawings repeated at the same place on several pages are page furniture.
   Drawings with running text on them, which is body text or long lines of
   prose set below each other, are backgrounds or frames, as is an image
   covering its page with any text on it. The other drawings closer than a
   few points form regions, which rules join only where they stay near
   them. The axes of a plot, a long horizontal and a long vertical rule
   meeting at a corner or crossing, join the regions within reach of them
   and the rules connected to them, as the bars of a chart and its tick
   values drawn as outlines. A region is a panel if it is at least a few ems large and holds an
   image, a shading, or paths with several curves or diagonals, but neither
   running text nor a table. Lines within a panel are labels, as are lines
   in a figure font, which sets text within panels and hardly any away from
   them. Around a panel, vertical lines are labels, and so are lines
   without letters and short lines in small type unless they continue text
   directly above them. All other lines are text. Each panel grows by the
   labels within a few ems, nearest first, and by drawings touching it that
   reach little beyond it; pictures within a few ems of each other are
   joined. A picture never grows over text or a table. The lines within its
   box belong to the picture. Its caption starts with the nearest line
   shortly below it, if that is set smaller than the body or starts in bold
   or italics at body size, or with a figure label in English, French,
   German, Spanish, Portuguese, Japanese, or Chinese and a number, such as
   `Fig. 3`, `Abb. 4a`, or `図 3`, and starts with a letter or an opening mark. The
   caption continues in lines directly below it in its size, until a
   sentence ends short of its right edge. Once all pictures of a page have
   taken the captions below them, a picture without one takes a caption
   beside it: the nearest line shortly left or right of it, starting at its
   height, that starts with a figure label and is set smaller than the body
   or starts in bold or italics. Pictures are left out of all other
   blocks like tables, together with their captions, which follow them as
   one paragraph. Unless images are turned off, each picture is rendered
   from its page and written as an image file: PNG at 300 pixels per inch,
   or, for pictures of images only, at their resolution if lower, as JPEG
   if their data is compressed with loss. Blank renderings are dropped.
   Pictures with captions are placed where their caption starts, others
   before the first line below them in their column, or after the last line
   above them.
9. Recognize listings of code: at least five lines with consecutive numbers,
   aligned at their left or right edge, whose text starts at two or more
   levels of indentation, the first line at the outermost one. At most a
   fifth of them may read like running text filling its measure, as the lines
   of a manuscript with line numbers do. Up to three lines in a row without a
   number may come in between. Each page's part of a listing forms a block of
   its own, which takes no part in the recognition of other blocks.
   Then detect and extract numbered footnote regions using typography and
   geometry, assembling supported paragraph and adjacent-page continuations.
10. Recognize list items: lines starting with a marker, together with
    following lines indented past it, across page boundaries. Items may also
    be paragraphs whose indented first lines start with the marker,
    continuing below full lines at the margin; all items of a list are set
    alike. Bullet glyphs
    suffice; dashes and numbers need at least two aligned items with
    consecutive numbers after a deliberate break, and numbers without a
    delimiter also most items wrapping onto continuation lines. Marker lines,
    described below, end a list although they are indented past its markers,
    and lines of display equations, also described below, neither start nor
    continue items.
11. Segment each page's body into blocks using the block hints of the text
    extraction, geometry, typography, indentation, and line-spacing evidence.
    Display-sized lines sharing face, alignment, and tight leading stay
    together, as in titles, while a change of both size and face after a short
    line, as between author names and affiliations, starts a new block if one
    of the lines is set larger than body text, or the text returns to body
    size after smaller type, as a heading after an abstract. Confirmed
    centered title candidates override boundaries only at and within those
    titles. Where the text extraction starts a new block after a line split
    into pieces, the left edge of the whole visual line decides whether the
    text continues. Within a line of running text, a new block needs a change
    of size, not just face, and never starts at a short, touching piece in
    script-sized type. Below a line filling its column, regular spacing at the
    same left edge, or at the margin below an indented first line, continues
    the paragraph despite an extracted block edge or a font change explained
    by italics within the lines, unless the next line starts with an item
    label. A visual line ending in a script-sized piece, such as a formula, is
    judged by its start. After a sentence end, this takes the same font, a
    line closely reaching the right edge, and a next line at the margin. A
    line ending in a comma also counts as filling its column if the next
    line's first word would not have fit within its measure, as in a
    ragged-right sidebar narrower than its column. Item labels have at most
    three digits, so a year in parentheses is none. Below a shorter line
    without a sentence end, an extracted block edge is overridden by a next
    line starting in lower case, not with an item label, at the same left
    edge, in the same typography and at regular spacing. Text set line by line
    also continues across an extracted block edge, as in a list of
    affiliations, where the blocks on both sides continue with lines at the
    same left edge and in the same typography, each leaving room for the first
    word of the next, and the edge is spaced like these lines. A line starting
    with an item label does not continue such text. Hanging-indent regions too
    short to establish on their page, as two references ending it, are learned
    from the adjacent page where the region continues, if the lines both start
    and continue an item at its edges. Each list item becomes a block of its
    own, and so does each passage set off line by line: evenly spaced lines in
    smaller type, inset at a shared left edge, most of which leave room for
    the next line's first word, followed by body text on the same page. A gap,
    as between stanzas, ends such a passage. Marker lines, such as ornaments,
    also become blocks of their own: visual lines without letters or digits,
    short and centered in their column. They are never block quotes. Display
    equations running over several lines become blocks of their own as well.
    Their lines, counting a fraction's denominator and the text after it with
    the numerator's line, are set off from the text, indented or ending well
    short of the column's right edge, in one column. The first holds a
    relation, such as `=` or `≤`; each further line starts with an operator or
    relation, or follows a line ending with one, closely and in no larger
    type; the rows of cases starting beside a tall opening delimiter of the
    lines before, within its height, continue it too. An equation number set
    right of a line ends it. They are never block quotes or list items and are
    never joined with other blocks.
12. Join blocks continuing at the top of the next column or page. Similar
    typography, a full last line, a non-indented first line, and consistent
    block-quote classification are required. An open sentence, a lower-case
    continuation, or a missing indent in a document whose paragraphs start
    indented must additionally support the join. An item whose first line
    ends a hanging-indent region continues at the region's continuation edge
    on the next page, if a region there shares that edge, which is not an
    indent and does not make the continuation a block quote. List items join
    exactly where their recognized lines continue.
13. Build paragraph, block-quote, or list-item records, replacing list
    markers with Markdown ones. Blocks inset from their column are block
    quotes if they have at least two lines, or one line in the size of a
    block quote directly before them. Mark deliberate line breaks, including
    before lines of a list item that start right of its text after a line
    leaving room for their first word, after an item's first line where the
    next word would have fit, measured from where the item's text starts,
    wherever a line of a passage set off line by line leaves room for the
    next word, and after each line of a display equation.
    Join the pieces into which the text extraction split a physical line
    with a space or nothing, depending on reported whitespace and the gap
    between them, unless they are too far apart to be running text, and append
    fraction denominators to their numerators after a slash, writing a radical
    over a compound denominator as `√(…)`. Compound denominators, and
    numerators that are records of their own, are parenthesized unless
    delimiters enclose them as a whole, as `|System Annotations|`. Limits
    follow the word above them as a subscript, with their rows separated by
    commas. Then repair words and unspaced dashes split across physical lines
    within each block, preserving script ranges and attributing words joined
    across pages to their starting page. A word after an elided word and its
    apostrophe, as `l’ex-`, is judged by itself. URLs and DOIs broken at a
    line end are joined first, top-down, with the next line's first token if
    it has the structure of a URL within it, is a value after a `=`, or
    consists of three or more hyphenated words alone after a `/`, unless a
    change of script level, as before a note marker, lies between them. A
    token starting another URL only continues a URL ending in `/`. URLs
    without a scheme or `www.`, a domain with a top-level domain of letters
    followed by a path, are only joined where they end in `/`, `_`, `=`, or
    `&`.
14. Reclassify heading-like paragraphs using size and confirmed title
    candidates, which take precedence over block quotes. Text clearly heavier
    than the document's counts as slightly larger; if it is at least 4% larger
    than the body, a semibold weight suffices. Blocks without letters or
    digits never become headings, nor do blocks holding digits or equals signs
    but no two adjacent letters, as equations, unless they are a single number
    or label. In the front matter following the first heading and the first
    top-level heading, render subtitles, author names, and chapter labels in
    bold instead and drop ornaments. Then normalize heading levels.
15. Repair note text while retaining source-page boundaries, group notes when
    numbering restarts, and place a single sequence at the document end.
    Multiple groups prefer boundaries matching the sections they cover,
    limited by intervening restart boundaries. Nearby restarts can associate
    old notes with a preceding mid-page boundary. Groups sharing a boundary
    share one Notes title. Default H2/H3 Notes titles match a deeper following
    heading when necessary to prevent accidental parentage.
16. Serialize the blocks as Markdown in `.md`, including compact numbered notes.
    Text that Markdown would read as syntax is escaped, including list
    markers starting blocks that were not recognized as list items. Only
    paragraphs reading as a thematic break, such as `***`, stay unescaped and
    drop their emphasis; a page marker starting one becomes a paragraph of its
    own, so it does not turn the rule into literal text. Listings are written
    unescaped as fenced code blocks, after a page marker set apart likewise,
    with scripts marked by `^` and `_`.
    Inline scripts become `<sup>`/`<sub>` tags, nesting scripts of the other
    kind within them; consumed footnote labels remain ordinary list markers.
    Bold and italic ranges become `**`/`*` emphasis. Headings and strong
    paragraphs drop bold, and italics covering all of their text. Ranges of
    the same kind separated only by whitespace are merged; list markers stay
    outside and page markers split them. Of partly overlapping ranges, the
    shorter one loses the overlap. Punctuation, symbols, and scripts at range
    edges move outside where a delimiter could not open or close, and
    openers that CommonMark could read as closing the enclosing emphasis are
    adjusted, so the delimiters render as intended. Ranges left with nothing but
    punctuation are dropped.
    Links become `[text](uri)`, with destinations containing whitespace or
    brackets in angle brackets. Pieces of a link with the same target are
    merged across whitespace or within a word, and lose whitespace, trailing
    punctuation, and brackets or quotation marks that have no counterpart
    within the link or enclose all of it. Links whose text shows their target,
    compared without scheme, `www.`, DOI resolver, percent-encoding, and a
    trailing slash, stay plain text, as do links without letters or digits.
    Page markers split links. Emphasis lying within a link or strictly
    enclosing it is kept; other emphasis is split at the link's edges, so
    the two nest. Brackets within link text and an exclamation mark directly
    before a link are escaped.
    Restarted lists sharing a Notes section are separated by an empty HTML
    comment so Markdown renderers preserve their starting numbers.
    List items are written compactly, with page markers after the list
    marker; adjacent lists that Markdown would merge are separated by the
    same comment.
    Images are written as `![](path)` without alternative text, with paths
    containing whitespace or brackets in angle brackets.
    Tables are written as pipe tables, repairing cell text like paragraph
    text. Header rows below a cell spanning columns are combined with it;
    other spanning cells fill their first row and column. Header cells drop
    bold. Pipes are escaped, parts of a cell's text are separated by `<br>`,
    and page markers start the first header cell and the text of cells
    continuing on another page.
