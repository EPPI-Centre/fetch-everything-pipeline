"""Define file I/O operations for the fetch everything pipeline."""

import csv
from pathlib import Path

from fer.utils import InvalidDOIError, validate_doi
from loguru import logger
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


def is_header_row(item_id: str, doi: str) -> bool:
    """
    Determine if a row is a header rather than data.

    Header rows have both columns filled.
    The DOI column is rejected as a valid DOI in header rows by
    the FER DOI validation.

    This uses the same validation as the rest of the
    pipeline for consistency.

    Args:
        item_id (str): An item ID for a work.
        doi (str): A DOI for the work.

    Returns:
        bool: Does the row look like a header?

    """
    if not item_id or not doi:
        return False
    try:
        validate_doi(doi)
    except InvalidDOIError:
        return True
    return False


def parse_file_contents(
    lines: list[list[str]], input_path: Path
) -> list[IdentifierDOIPair]:
    """
    Parse the contents of a tab-separated file and extract item ID and DOI pairs.

    Files are loaded with the CSV library using tab delimiters and QUOTE_NONE.
    QUOTE_NONE means that each row is treated as a single line of the file
    and quote characters are not interpreted specially.

    Args:
        lines (list[list[str]]): The lines of the file.
        input_path (Path): The path of the input file.

    Returns:
        list[IdentifierDOIPair]: Item ID and DOI pairs extracted from the file.

    """
    identifier_doi_pairs = []
    is_first_row = True
    for line_number, line in enumerate(lines, start=1):
        item_id = line[0].strip() if len(line) > 0 else ""
        doi = line[1].strip() if len(line) > 1 else ""
        if not item_id and not doi:
            continue
        if is_first_row:
            is_first_row = False
            if is_header_row(item_id, doi):
                logger.warning(
                    f"Skipping header row on line {line_number} of {input_path}: {line}"
                )
                continue
        if not item_id:
            logger.warning(
                f"No item ID on line {line_number} of {input_path}: the result for DOI "
                f"{doi} can't be matched to an item"
            )
        identifier_doi_pairs.append(IdentifierDOIPair(item_id=item_id, doi=doi))
    return identifier_doi_pairs


def read_identifiers(input_file_path: Path) -> list[IdentifierDOIPair]:
    """
    Read identifiers from a tab-separated file with item ID and DOI columns.

    The behaviour is handled as follows:

    Surrounding whitespace is removed from each column.
    Columns after the second are ignored.
    Rows with neither an item ID nor a DOI are skipped.
    Missing item IDs or DOIs are kept as empty strings, so the row still gets a
    result in the output file(an empty DOI becomes `invalid_doi`).
    A warning is logged for a missing item ID as that result
    can't be matched to an item.

    The first non-blank row is skipped with a warning if `is_header_row`
    flags that it is a header based on DOI validity.
    Only the first row is checked, so invalid DOIs on
    later rows are kept.

    Fields are handled literally, quote characters included.
    A leading byte order mark is ignored if present for Windows users.

    Args:
        input_file_path (Path): Path of the input file.

    Returns:
        list[IdentifierDOIPair]: The item ID and DOI pairs in the order presented
            in the file. Duplicates and invalid DOIs are preserved.

    Raises:
        InputFileError: If the file can't be read or holds no identifiers.

    """
    try:
        with input_file_path.open(encoding="utf-8-sig") as f:
            reader = csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE)
            lines = list(reader)
    except (OSError, UnicodeDecodeError) as read_error:
        error_message = f"Cannot read input file {input_file_path}: {read_error}"
        raise InputFileError(error_message) from read_error

    identifier_doi_pairs = parse_file_contents(lines, input_file_path)
    if not identifier_doi_pairs:
        error_message = f"No identifiers found in input file {input_file_path}"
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
