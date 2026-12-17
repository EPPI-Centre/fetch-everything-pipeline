"""Fetch Everything Pipeline package."""

import argparse
import asyncio
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from far.utils import VersionInfoNotFoundError as FARVersionInfoNotFoundError
from fer.utils import VersionInfoNotFoundError as FERVersionInfoNotFoundError
from loguru import logger
from pydantic import ValidationError

from fetch_everything_pipeline.fetch import (
    DEFAULT_CHUNK_SIZE,
    OutputDirectoryError,
    abstract_fetch,
    full_text_fetch,
    prepare_output_dir,
)
from fetch_everything_pipeline.file_io import (
    InputFileError,
    PDFPathError,
    ResultsProcessingError,
    read_identifiers,
    relative_pdf_path,
    write_results,
)
from fetch_everything_pipeline.models import (
    PipelineResult,
    Status,
)
from fetch_everything_pipeline.settings import (
    SettingsLoadError,
    load_settings,
)
from fetch_everything_pipeline.upload import (
    ResultsManifestUploadError,
    UploadConfigurationError,
    upload_pdf_results,
    upload_results_manifest,
    validate_upload_settings,
)

PDF_DIR_NAME = "pdfs"
RESULTS_FILE_NAME = "results.csv"


MAIN_ERRORS: tuple[type[Exception], ...] = (
    InputFileError,
    PDFPathError,
    SettingsLoadError,
    ValidationError,
    FARVersionInfoNotFoundError,
    FERVersionInfoNotFoundError,
    OutputDirectoryError,
    ResultsProcessingError,
    UploadConfigurationError,
    ResultsManifestUploadError,
)


def log_summary(results: list[PipelineResult]) -> None:
    """
    Log the number of results with each status.

    Args:
        results (list[PipelineResult]): The results to summarise.

    """
    counts = Counter(result.status for result in results)
    logger.info(f"Processed {len(results)} inputs")
    for status in Status:
        logger.info(f"{status}: {counts[status]}")


def parse_args(input_args: Sequence[str] | None) -> argparse.Namespace:
    """
    Parse the command-line arguments.

    Args:
        input_args (Sequence[str] | None): The arguments,
            or None to use command line arguments.

    Returns:
        argparse.Namespace: The parsed `input`, `output`, `chunk_size` and `upload`.

    Raises:
        SystemExit: If the arguments are invalid, or `--help` is given.

    """
    parser_description = (
        "Fetch full-text PDFs or abstracts for a tab-separated file "
        "of item IDs and DOIs, one pair per row."
    )
    input_arg_description = (
        "Input identifiers file containing one tab-separated "
        "item ID and DOI pair per line."
    )
    parser = argparse.ArgumentParser(
        prog="fetch-pipeline",
        description=parser_description,
    )
    parser.add_argument(
        "--abstract",
        action="store_true",
        help="Fetch abstracts instead of full texts.",
    )
    parser.add_argument(
        "--input",
        type=Path,
        required=True,
        help=input_arg_description,
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help=(
            f"Empty output directory. PDFs go in {PDF_DIR_NAME}/ and results in "
            f"{RESULTS_FILE_NAME}."
        ),
    )
    parser.add_argument(
        "--chunk-size",
        type=int,
        default=DEFAULT_CHUNK_SIZE,
        help="Number of unique DOIs to fetch at once.",
    )
    parser.add_argument(
        "--upload",
        action="store_true",
        help="Upload fetched PDFs to the configured Azure Blob Storage container.",
    )
    args = parser.parse_args(input_args)
    if args.chunk_size < 1:
        parser.error("--chunk-size must be at least 1")
    return args


def main(input_args: Sequence[str] | None = None) -> int:
    """
    Fetch full texts or abstracts for a file of input identifiers.


    Writes results out to file, preserving input item ID.
    Fetch failures for individual DOIs are recorded in the results, not
    reported through the exit code.

    Args:
        input_args (Sequence[str] | None): The arguments,
            or None to use command line arguments.

    Returns:
        int: 0 on success, or 1 on a configuration, input or output error.

    Raises:
        SystemExit: If the arguments are invalid, or `--help` is given.

    """
    args = parse_args(input_args)
    try:
        settings = load_settings()
        if args.upload:
            validate_upload_settings(settings)
        identifiers = read_identifiers(args.input)
        prepare_output_dir(args.output)
        results_path = args.output / RESULTS_FILE_NAME

        if args.abstract:
            logger.info("Abstract mode enabled. Fetching abstracts...")
            results = abstract_fetch(settings, args.chunk_size, identifiers)
        else:
            logger.info("Fetching full texts...")
            results = full_text_fetch(
                settings, args.output, identifiers, PDF_DIR_NAME, args.chunk_size
            )
            if args.upload:
                results = asyncio.run(upload_pdf_results(results, settings))
            results = [relative_pdf_path(result, args.output) for result in results]
        write_results(results, results_path)
        if args.upload:
            asyncio.run(upload_results_manifest(results_path, settings))
    except MAIN_ERRORS as main_error:
        logger.error(f"Error: {main_error}")
        return 1
    log_summary(results)
    return 0
