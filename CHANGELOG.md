# Changelog

All notable, user-visible changes to frompdf are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Algorithms and other code listings with line numbers are written as fenced
  code blocks that keep their line breaks, line numbers, and indentation.

### Changed

- frompdf no longer depends on `pdftext`. Text is now read with its own
  code, adapted from `pdftext`, so `pydantic`, `pydantic-settings`, and
  `click` are no longer installed. `pypdfium2` stays pinned to 5.9.0, as it
  was through `pdftext`, since newer versions change some output.
- Display equations are kept together in reading order instead of being
  scattered over several paragraphs. Fractions set above and below the line
  are written as `a/b`, the rows of cases each on a line of their own, and
  equation numbers follow their equation.
- Conversion is faster, especially of scanned PDFs with OCR text layers,
  which convert up to four times as fast. Pages are read, scans rendered
  and measured, lines built, and pictures written in parallel worker
  processes, and printed rules are found in scans with fewer steps. PNG
  images are compressed with less effort, which makes their files a few
  percent larger. The command-line tool also uses less CPU time to start.

### Fixed

- Glyphs without a Unicode mapping are told apart from text by the PDF
  reader instead of guessed from their characters. A symbol whose font code
  is 2 no longer reads as a hyphen ending the line, and the large delimiters
  of TeX math extension fonts are decoded even where their codes look like
  parentheses or brackets. Bullets of Symbol and Wingdings fonts are kept
  even where they share a span with other text.
- Text drawn scaled within a form, as tables placed as scaled figures, is
  measured at the font size it is drawn at, rather than the size it was set
  at.
- Bottom notes whose superscript labels are fused with their text, as in
  `3While ...` or `1https://...`, are collected into Notes sections instead
  of staying in the body or becoming block quotes.
- Short centered lines in front matter, such as an affiliation card, keep
  their deliberate line breaks even where they establish a narrow column of
  their own.
- Semibold headings only slightly larger than the body text, such as those
  above notes and references, are recognized as headings. Equations read in
  too large a font size no longer become headings.
- URLs broken after their scheme at a line end, as in `https:` before
  `//example.org/`, or before a last part made of hyphenated words, are
  joined without a space.
- Letters with detached accents are no longer separated from a preceding
  quote mark by a stray space.
- Font sizes are read correctly from PDFs that set text at one size and
  scale it to another, as some OCR text layers do. In scans with such text
  layers, ordinary text no longer becomes headings or block quotes, and
  paragraphs are no longer split in the middle. Words in lines of scanned
  text are no longer run together at wide sentence spaces, where the scan
  shows a space that their text layer lacks, or where tight setting leaves
  no gap between them, as in `of the`.
- Lines of scanned text no longer seem to end at dark borders along the
  edge of the scan, or where their text layer sets the spaces after them,
  which broke lines and paragraphs, or to run on across a narrow gutter into
  the next column, which mixed up the order of the columns. Specks along the
  edge of a scan that OCR read as text are dropped.
- Running headers with page numbers misread by OCR, as `l6` or `ig`, are
  removed, and so are page numbers standing alone at the foot of pages
  without running headers, as on the first pages of chapters.
- Superscripts and subscripts of several parts stay in one piece, including
  their brackets, operators, and spaces, and scripts within them are nested,
  as in `2<sup>⌈c<sub>1</sub> log U⌉</sup>` and
  `n<sup>O(c<sup>2</sup>)</sup>`. The parts of small inline fractions keep
  their subscripts, and a script is no longer followed by a stray space
  before punctuation.

## 0.2.0 - 2026-12-05

### Added

- Pictures, such as photos, plots, and diagrams, are written as image files
  to a `file-img` directory and referenced from the Markdown output, followed
  by their captions. Text within pictures, such as axis labels, no longer
  spills into the text. The new option `-I`/`--no-images` skips the images.
- Tables are rendered as pipe tables, both tables drawn with rules and tables
  marked only by rules around their header. Tables continuing on the next
  page are joined, and their captions are kept with them.
- Bulleted and numbered lists are rendered as Markdown lists, including
  references and other items with hanging indents.
- Footnotes are collected into Notes sections, whose title can be set with
  the new option `-n`/`--notes-title`. Notes numbered anew on each page or
  marked by symbols follow the paragraph they belong to.
- Bold and italic text is rendered as Markdown emphasis, superscripts and
  subscripts as `<sup>` and `<sub>`.
- Hyperlinks to web addresses are rendered as Markdown links. Links within
  the document, and URLs already shown in the text, are left as plain text.
- Captions of figures and tables are recognized and set in italics.
- Deliberate line breaks, as in addresses, epigraphs, verse, and multi-line
  equations, are kept as hard line breaks.
- Text that Markdown would read as markup is escaped.
- The new option `-m`/`--page-markers` embeds raw and visible page numbers
  at page boundaries, as in `[[PAGE:7|VISIBLE:9]]`. Missing visible page
  numbers are inferred where the surrounding numbering is unambiguous.
- Scanned documents with an OCR text layer are read with the geometry of
  their scans, so line breaks, paragraphs, headings, columns, footnotes, and
  hyphenated words come out much more reliably. Spaces wrongly inserted
  within words and spurious bold text are removed.

### Changed

- Paragraph detection is much more accurate. Paragraphs continuing in the
  next column or on the next page are joined, and multi-column pages are
  read column by column.
- Words hyphenated at line ends are rejoined, keeping hyphens that belong to
  the word. URLs and DOIs broken across lines are joined, too, including
  URLs without `https://`.
- Headings are recognized more reliably, including titles set in capitals
  or over several lines. Subtitles and author names below a document title
  become bold paragraphs, so section headings keep the levels right below
  the title.
- Fewer paragraphs are wrongly rendered as block quotes.
- Running headers and footers are removed more reliably, including those
  misread by OCR and notices running along the page margin.
- Math and special characters are decoded in many more PDFs, including TeX
  math fonts and the fonts used by Elsevier, Wiley, and Nature
  Communications. Inline fractions and stacked scripts are written on one
  line, and detached accents are combined with their letters.
- `--dump-pagenos` writes one row for every page, and `--dump-lines` writes
  additional columns.

## 0.1.0 - 2026-07-09

### Added

- Initial release.
- PDF-to-Markdown extraction of paragraphs, headings, and indented block
  quotes.
- Detection and removal of repeated headers and footers.
- Tracking of raw PDF page numbers and detected visible page labels.
- Optional line-level and page-number diagnostic CSV files.
