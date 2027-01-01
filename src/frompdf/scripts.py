"""Keep inline ranges, such as scripts and emphasis, in plain text until Markdown serialization."""

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from html import escape

from frompdf.models import InlineRange


def shifted(run: InlineRange, offset: int) -> InlineRange:
    """Return a range moved by offset, keeping its kind and any link target."""
    return replace(run, start=run.start + offset, end=run.end + offset)


@dataclass(frozen=True)
class AnnotatedText:
    text: str
    ranges: tuple[InlineRange, ...] = ()

    def slice(self, start: int = 0, end: int | None = None) -> 'AnnotatedText':
        """Slice text and clip/shift its annotations using ordinary string indices."""
        start, end, _ = slice(start, end).indices(len(self.text))
        return AnnotatedText(
            self.text[start:end],
            tuple(
                replace(run, start=max(run.start, start) - start, end=min(run.end, end) - start)
                for run in self.ranges
                if run.start < end and run.end > start
            ),
        )

    def __add__(self, other: 'AnnotatedText') -> 'AnnotatedText':
        offset = len(self.text)
        return AnnotatedText(
            self.text + other.text,
            self.ranges + tuple(shifted(run, offset) for run in other.ranges),
        )


def join_annotated_texts(parts: Iterable[AnnotatedText], separator: str = '') -> AnnotatedText:
    """Join text pieces without changing which characters carry annotations."""
    texts: list[str] = []
    runs: list[InlineRange] = []
    offset = 0
    for part in parts:
        if texts:
            texts.append(separator)
            offset += len(separator)
        texts.append(part.text)
        runs.extend(shifted(run, offset) for run in part.ranges)
        offset += len(part.text)
    return AnnotatedText(''.join(texts), tuple(runs))


def collapse_annotated_whitespace(value: AnnotatedText) -> AnnotatedText:
    """Normalize heading whitespace while retaining annotations on visible text."""
    return join_annotated_texts(
        (value.slice(match.start(), match.end()) for match in re.finditer(r'\S+', value.text)),
        ' ',
    )


def merged_script_runs(ranges: Iterable[InlineRange]) -> list[InlineRange]:
    """Return the outermost script runs among ranges, merging contiguous runs of the same kind.

    Other runs within a run, as the superscript in the subscript of
    `argmax_{r∈[R]ˢ}`, are nested in it; see nested_script_runs.
    """
    merged: list[InlineRange] = []
    for run in sorted(
        (run for run in ranges if run.is_script), key=lambda run: (run.start, -run.end)
    ):
        if merged and merged[-1].start <= run.start and run.end <= merged[-1].end:
            continue
        if merged and merged[-1].end == run.start and merged[-1].kind == run.kind:
            previous = merged[-1]
            merged[-1] = InlineRange(previous.start, run.end, run.kind)
        else:
            merged.append(run)
    return merged


def nested_script_runs(
    ranges: Iterable[InlineRange], start: int, end: int, kind: str
) -> tuple[InlineRange, ...]:
    """Return the runs nested in the script of a kind from start to end, relative to start.

    Runs of the same kind are nested where they are covered by another one,
    as the `2` in the superscript of `n^O(c²)`. The script may be a piece of
    a run, so runs are clipped to it.
    """
    nested: list[InlineRange] = []
    covered = start
    for run in sorted(
        (run for run in ranges if run.is_script and run.start < end and run.end > start),
        key=lambda run: (run.start, -run.end),
    ):
        run_start, run_end = max(run.start, start), min(run.end, end)
        if run.kind == kind and run_end > covered:
            covered = run_end
        elif run.kind != kind or (run_start, run_end) != (start, end):
            # A script of nothing but a script is a single one.
            nested.append(InlineRange(run_start - start, run_end - start, run.kind))
    return tuple(nested)


def escape_script_text(content: str) -> str:
    """Escape the text of a script for inline HTML within Markdown."""
    content = escape(content, quote=False)
    # Inline HTML contents are still parsed as Markdown. Keep math/marker
    # characters literal rather than accidentally starting emphasis or code.
    # Keep citation brackets readable in the Markdown source.
    for char in '\\`*_':
        content = content.replace(char, f'&#{ord(char)};')
    return content


def render_script(content: str, kind: str, nested: tuple[InlineRange, ...] = ()) -> str:
    """Render the text of a script run as inline HTML, with the script runs nested in it."""
    parts: list[str] = []
    offset = 0
    for run in merged_script_runs(nested):
        parts.append(escape_script_text(content[offset : run.start]))
        inner = nested_script_runs(nested, run.start, run.end, run.kind)
        parts.append(render_script(content[run.start : run.end], run.kind, inner))
        offset = run.end
    parts.append(escape_script_text(content[offset:]))
    return f'<{kind}>{"".join(parts)}</{kind}>'


def render_scripts(text: str, ranges: tuple[InlineRange, ...]) -> str:
    """Render script runs as inline HTML, ignoring other ranges."""
    parts: list[str] = []
    offset = 0
    for run in merged_script_runs(ranges):
        parts.append(text[offset : run.start])
        nested = nested_script_runs(ranges, run.start, run.end, run.kind)
        parts.append(render_script(text[run.start : run.end], run.kind, nested))
        offset = run.end
    parts.append(text[offset:])
    return ''.join(parts)


def plain_scripts(text: str, ranges: tuple[InlineRange, ...]) -> str:
    """Mark script runs by `^` and `_`, for text that cannot hold markup, as in `x_i` or `2^{n+1}`.

    Scripts of more than one character are enclosed in braces. Other ranges
    are ignored.
    """
    parts: list[str] = []
    offset = 0
    for run in merged_script_runs(ranges):
        parts.append(text[offset : run.start])
        nested = nested_script_runs(ranges, run.start, run.end, run.kind)
        content = plain_scripts(text[run.start : run.end], nested)
        parts.append('^' if run.kind == 'sup' else '_')
        parts.append(content if len(content) == 1 else f'{{{content}}}')
        offset = run.end
    parts.append(text[offset:])
    return ''.join(parts)
