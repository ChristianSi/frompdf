import argparse
import gc
import os
from pathlib import Path

# NumPy is used without linear algebra, but its OpenBLAS starts a thread for
# each CPU when loaded, which spin for a while. It reads this when NumPy is
# first imported, so it must be set before the modules using it are.
os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')

from frompdf.images import ImageDirError, build_image_dir_path
from frompdf.models import Image
from frompdf.output import (
    build_csv_output_path,
    build_pagenos_output_path,
    build_text_output_path,
    dump_text,
)
from frompdf.pipeline import extract_markdown


def main() -> int:
    """Run the command-line interface."""
    parser = argparse.ArgumentParser(description='Convert a PDF document to structured Markdown.')
    parser.add_argument(
        '-m',
        '--page-markers',
        action='store_true',
        help='Embed raw and visible page numbers in the Markdown output',
    )
    parser.add_argument(
        '-n',
        '--notes-title',
        default='Notes',
        help='Title for collected footnotes (default: Notes)',
    )
    parser.add_argument(
        '-I',
        '--no-images',
        action='store_true',
        help='Do not write the pictures of the document as image files',
    )
    parser.add_argument(
        '--dump-lines',
        action='store_true',
        help='Write extracted line records to a CSV file',
    )
    parser.add_argument(
        '--dump-pagenos',
        action='store_true',
        help='Write raw and visible page numbers to a CSV file',
    )
    parser.add_argument('pdf_file', type=Path, help='Path to the input PDF file')
    args = parser.parse_args()

    # The text of a document is held in millions of objects, which the garbage
    # collector would go through again and again without finding much to free.
    # Workers forked from this process inherit this.
    gc.disable()

    input_path = args.pdf_file
    if not input_path.exists():
        raise SystemExit(f'File not found: {input_path}')
    if not input_path.is_file():
        raise SystemExit(f'Not a file: {input_path}')

    text_output_path = build_text_output_path(input_path)

    image_dir = None if args.no_images else build_image_dir_path(input_path)

    try:
        block_list = extract_markdown(
            input_path,
            dump_lines=args.dump_lines,
            dump_pagenos=args.dump_pagenos,
            notes_title=args.notes_title,
            image_dir=image_dir,
        )
    except ImageDirError as error:
        raise SystemExit(str(error)) from error
    dump_text(block_list, text_output_path, page_markers=args.page_markers)

    if args.dump_lines:
        print(f'{build_csv_output_path(input_path)} written')
    if args.dump_pagenos:
        print(f'{build_pagenos_output_path(input_path)} written')
    image_count = sum(isinstance(block_obj, Image) for block_obj in block_list)
    if image_dir is not None and image_count:
        noun = 'image' if image_count == 1 else 'images'
        print(f'{image_dir}/ written ({image_count} {noun})')
    print(f'{text_output_path} written')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
