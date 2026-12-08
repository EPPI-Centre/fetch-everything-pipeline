"""Define file I/O operations for the fetch everything pipeline."""

import csv
from pathlib import Path

from loguru import logger
from pydantic import BaseModel, ValidationError

from fetch_everything_pipeline.models import PipelineResult

RESULT_FIELDS = tuple(PipelineResult.model_fields)
OPTIONAL_RESULT_FIELDS = frozenset(
    name
    for name, field in PipelineResult.model_fields.items()
    if not field.is_required()
)


class InputFileError(Exception):
    """Raised when the input file cannot be read or holds no identifiers."""


class PDFPathError(Exception):
    """Raised when a fetched PDF is not inside the output directory."""


class IdentifierDOIPair(BaseModel):
    """Represents a pair of item ID and DOI."""

    item_id: str
    doi: str


class ResultsProcessingError(Exception):
    """Raised when a results file cannot be processed."""


class EmptyResultSetError(Exception):
    """Raised when there are no valid results to write."""


def is_header_row(item_id: str, doi: str) -> bool:
    """
    Determine if a row is a header rather than data.

    Match `item_id` or `itemid` and `doi`, ignoring case and whitespace.

    Args:
        item_id (str): An item ID for a work.
        doi (str): A DOI for the work.

    Returns:
        bool: Does the row look like a header?

    """
    return item_id.strip().casefold() in {
        "item_id",
        "itemid",
    } and doi.strip().casefold() in {"doi"}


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

    The first non-blank row is skipped with a warning if its first two
    columns match `item_id` or `itemid`, and `doi`, case-insensitively.
    Other header labels are treated as data. Only the first non-blank row
    is checked, and invalid DOIs are kept.

    Fields are handled literally, quote characters included.
    A leading byte order mark is ignored if present for Windows users.

    A file with no tabs at all is rejected, as it is almost certainly not
    tab-separated (e.g. an editor replaced the tabs with spaces).

    Args:
        input_file_path (Path): Path of the input file.

    Returns:
        list[IdentifierDOIPair]: The item ID and DOI pairs in the order presented
            in the file. Duplicates and invalid DOIs are preserved.

    Raises:
        InputFileError: If the file can't be read, holds no identifiers, or
            has no tabs.

    """
    try:
        with input_file_path.open(encoding="utf-8-sig") as f:
            reader = csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE)
            lines = list(reader)
    except (OSError, UnicodeDecodeError, csv.Error) as read_error:
        error_message = f"Cannot read input file {input_file_path}: {read_error}"
        raise InputFileError(error_message) from read_error

    identifier_doi_pairs = parse_file_contents(lines, input_file_path)
    if not identifier_doi_pairs:
        error_message = f"No identifiers found in input file {input_file_path}"
        raise InputFileError(error_message)
    if not any(len(line) > 1 for line in lines):
        error_message = (
            f"No tabs found in input file {input_file_path}: item IDs and DOIs must "
            "be separated by a tab."
        )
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


def write_results(results: list[PipelineResult], path: Path) -> None:
    """
    Write results to a CSV file.

    The header row holds the field names in `RESULT_FIELDS` order, followed by
    one row per result. Missing values are written as empty cells.

    Args:
        results (list[PipelineResult]): Results to write.
        path (Path): Path to the CSV file to write.

    Raises:
        EmptyResultSetError: If there are no results.
        ResultsProcessingError: If the file can't be written.

    """
    if not results:
        error_message = f"No valid results to write to {path}"
        raise EmptyResultSetError(error_message)
    try:
        with path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=RESULT_FIELDS)
            writer.writeheader()
            writer.writerows(result.model_dump(mode="json") for result in results)
    except OSError as result_write_error:
        error_message = f"Failed to write results to {path}: {result_write_error}"
        raise ResultsProcessingError(error_message) from result_write_error


def empty_cells_to_none(row: dict[str, str]) -> dict[str, str | None]:
    """
    Turn the empty cells of optional fields in a CSV row into None.

    CSV can't tell an empty string from a missing value, so `write_results`
    writes None as an empty cell. Required fields keep their empty strings, so
    an empty `input_doi` reads back as written.

    Args:
        row (dict[str, str]): A row from `csv.DictReader`.

    Returns:
        dict[str, str | None]: The row, with None for empty optional fields.

    """
    return {
        key: None if value == "" and key in OPTIONAL_RESULT_FIELDS else value
        for key, value in row.items()
    }


def read_results(path: Path) -> list[PipelineResult]:
    """
    Read results from a CSV file written by `write_results`.

    Ignores blank lines. This uses the default field size limit
    for the csv module, which limits the maximum size of fields
    it can read to 131072 characters and raises a
    ResultsProcessingError if a field exceeds this limit.

    Args:
        path (Path): Path of the CSV file to read.

    Returns:
        list[PipelineResult]: The results, in file order.

    Raises:
        ResultsProcessingError: If the file can't be read or parsed, or a row
            isn't a valid result.

    """
    try:
        with path.open(encoding="utf-8", newline="") as f:
            return [
                PipelineResult.model_validate(empty_cells_to_none(row))
                for row in csv.DictReader(f, strict=True)
            ]
    except (OSError, UnicodeDecodeError) as result_read_error:
        error_message = f"Failed to read results from {path}: {result_read_error}"
        raise ResultsProcessingError(error_message) from result_read_error
    except csv.Error as result_parse_error:
        error_message = f"Failed to parse results from {path}: {result_parse_error}"
        raise ResultsProcessingError(error_message) from result_parse_error
    except ValidationError as result_validation_error:
        error_message = (
            f"Failed to validate results from {path}: {result_validation_error}"
        )
        raise ResultsProcessingError(error_message) from result_validation_error
