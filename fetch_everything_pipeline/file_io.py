"""Define file I/O operations for the fetch everything pipeline."""

import csv
from pathlib import Path

from pydantic import BaseModel

from fetch_everything_pipeline.models import PipelineResult


class InputFileError(Exception):
    """Raised when the input file cannot be read or holds no identifiers."""


class PDFPathError(Exception):
    """Raised when a fetched PDF is not inside the output directory."""


class IdentifierDOIPair(BaseModel):
    """Represents a pair of item ID and DOI."""

    item_id: str
    doi: str


def read_identifiers(path: Path) -> list[IdentifierDOIPair]:
    """
    Read identifiers from a tab-separated file with item ID and DOI columns.

    Surrounding whitespace is removed from each column and columns after the
    second are ignored. Rows with neither an item ID nor a DOI are skipped. A
    missing item ID or DOI is kept as an empty string, so the row still gets a
    result (an empty DOI becomes `invalid_doi`).
    A leading byte order mark is ignored if present (for Windows users).

    Args:
        path (Path): Path of the input file.

    Returns:
        list[IdentifierDOIPair]: The item ID and DOI pairs in the order presented
            in the file. Duplicates and invalid DOIs are preserved.

    Raises:
        InputFileError: If the file can't be read or holds no identifiers.

    """
    try:
        with path.open(encoding="utf-8-sig") as f:
            reader = csv.reader(f, delimiter="\t")
            lines = list(reader)
    except (OSError, UnicodeDecodeError) as read_error:
        error_message = f"Cannot read input file {path}: {read_error}"
        raise InputFileError(error_message) from read_error

    identifier_doi_pairs = []
    for line in lines:
        item_id = line[0].strip() if len(line) > 0 else ""
        doi = line[1].strip() if len(line) > 1 else ""
        if not item_id and not doi:
            continue
        identifier_doi_pairs.append(IdentifierDOIPair(item_id=item_id, doi=doi))

    if not identifier_doi_pairs:
        error_message = f"No identifiers found in input file {path}"
        raise InputFileError(error_message)
    return identifier_doi_pairs


def relative_pdf_path(result: PipelineResult, output_dir: Path) -> PipelineResult:
    """
    Make a result's PDF path relative to the output directory.

    A relative `output_dir` and an absolute PDF path compare correctly.

    Args:
        result (PipelineResult): A result whose path, if any, is inside
            `output_dir`.
        output_dir (Path): The output directory the path is made relative to.

    Returns:
        PipelineResult: The result with a relative path, or unchanged if it
            has no path.

    Raises:
        PDFPathError: If the PDF is not inside `output_dir`.

    """
    if result.path is None:
        return result
    try:
        relative_path = result.path.resolve().relative_to(output_dir.resolve())
    except ValueError as path_error:
        error_message = (
            f"PDF {result.path} for {result.input_doi} is not inside the output "
            f"directory {output_dir}"
        )
        raise PDFPathError(error_message) from path_error
    return result.model_copy(update={"path": relative_path})
