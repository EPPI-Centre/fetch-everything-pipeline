"""Fetch Everything Pipeline package."""

import argparse
import asyncio
from collections import Counter
from collections.abc import Sequence
from json import JSONDecodeError
from pathlib import Path

from far.local.config import set_up_processor
from far.provider_data_models.generic import ExternalAPI as AbstractAPI
from far.utils import VersionInfoNotFoundError as FARVersionInfoNotFoundError
from far.utils import normalise_doi
from fer.utils import VersionInfoNotFoundError as FERVersionInfoNotFoundError
from loguru import logger
from pydantic import ValidationError

from fetch_everything_pipeline.fetch import (
    DEFAULT_CHUNK_SIZE,
    OutputDirectoryError,
    build_fetcher,
    enabled_providers,
    fetch_fulltexts,
    prepare_output_dir,
)
from fetch_everything_pipeline.file_io import (
    IdentifierDOIPair,
    InputFileError,
    PDFPathError,
    ResultsProcessingError,
    read_identifiers,
    relative_pdf_path,
    write_results,
)
from fetch_everything_pipeline.identifiers import prepare_identifiers
from fetch_everything_pipeline.models import (
    PipelineResult,
    Status,
)
from fetch_everything_pipeline.settings import (
    PipelineSettings,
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
            f"Fresh output directory; PDFs go in {PDF_DIR_NAME}/ and results in "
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


def abstract_fetch(
    settings: PipelineSettings,
    args: argparse.Namespace,
    identifiers: list[IdentifierDOIPair],
) -> list[PipelineResult]:
    """
    Fetch abstracts using the configured providers.

    Scopus is excluded if `settings.use_scopus` is False.
    The function returns a list of `PipelineResult` objects,
    one for each DOI, indicating whether the abstract was found
    and fetched successfully.

    The call to `set_up_processor` exits with status code 1 if no
    providers remain, bypassing the regularly thrown exceptions checked for.
    In normal circumstances, this can't happen as Crossref and PubMed are
    always available.

    A status of `NOT_FOUND` can also indicate that every provider failed.

    Args:
        settings (PipelineSettings): Pipeline settings.
        args (argparse.Namespace): The parsed command-line arguments.
        identifiers (list[str]): List of input identifiers to fetch abstracts for.

    Returns:
        list[PipelineResult]: The results of the abstract fetch for each DOI.

    """
    chunk_size = args.chunk_size
    if chunk_size < 1:
        error_message = f"chunk_size must be at least 1, got {chunk_size}"
        raise ValueError(error_message)
    excluded_apis = None if settings.use_scopus else [AbstractAPI.SCOPUS]
    processor = set_up_processor(settings, excluded_apis)

    prepared_identifiers = prepare_identifiers(identifiers)

    studies = prepared_identifiers.studies.studies
    results: list[PipelineResult] = list(prepared_identifiers.invalid)
    responses: list[dict] = []
    failed_studies = set()

    for start in range(0, len(studies), chunk_size):
        chunk = studies[start : start + chunk_size]
        try:
            responses.extend(
                processor.abstract_fetcher.get_many_abstracts_cycling_apis(
                    [study.doi.identifier for study in chunk]
                )
            )
        except JSONDecodeError as json_error:
            logger.error(
                f"Bad JSON response for chunk starting at index {start}: {json_error}"
            )
            for study in chunk:
                failed_studies.add(study.uid)
                results.extend(
                    PipelineResult(
                        index=index,
                        input_id=identifiers[index].item_id,
                        input_doi=identifiers[index].doi,
                        normalised_doi=study.doi.identifier,
                        status=Status.ERROR,
                        error=f"JSON decode error: {json_error}",
                    )
                    for index in prepared_identifiers.input_indices[study.uid]
                )

    found = {
        normalise_doi(response["doi"]): response
        for response in responses
        if response.get("abstract")
    }

    for study in studies:
        if study.uid in failed_studies:
            continue
        response = found.get(normalise_doi(study.doi.identifier), {})
        results.extend(
            PipelineResult(
                index=index,
                input_id=identifiers[index].item_id,
                input_doi=identifiers[index].doi,
                normalised_doi=study.doi.identifier,
                status=Status.FETCHED if response else Status.NOT_FOUND,
                source=response.get("source", "").lower() or None,
                abstract=response.get("abstract"),
            )
            for index in prepared_identifiers.input_indices[study.uid]
        )
    return sorted(results, key=lambda result: result.index)


def full_text_fetch(
    settings: PipelineSettings,
    args: argparse.Namespace,
    identifiers: list[IdentifierDOIPair],
) -> list[PipelineResult]:
    """
    Fetch full texts for the given identifiers using the configured providers.

    Args:
        settings (PipelineSettings): Pipeline settings.
        args (argparse.Namespace): The parsed command-line arguments.
        identifiers (list[IdentifierDOIPair]): List of input identifiers to fetch.

    Returns:
        list[PipelineResult]: The results of the full-text fetch for each DOI.

    """
    fetcher = build_fetcher(settings)
    enabled_providers_string = ", ".join(
        provider.name for provider in enabled_providers(fetcher)
    )
    logger.info(f"Enabled providers: {enabled_providers_string}")
    return asyncio.run(
        fetch_fulltexts(
            identifiers, args.output / PDF_DIR_NAME, fetcher, args.chunk_size
        )
    )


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
            results = abstract_fetch(settings, args, identifiers)
        else:
            results = full_text_fetch(settings, args, identifiers)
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
