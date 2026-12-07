"""Tests for fetch orchestration."""

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fer.config import ExternalAPI
from fer.fetch_fulltext import (
    FullTextBatchFetcher,
    RetrievedFullText,
)
from fer.fetching.core import BaseAuthError, DOIStudyCollection
from fer.fetching.crossref import CrossrefFetcher
from fer.fetching.openalex import OpenalexFetcher
from pydantic import SecretStr, ValidationError
from pytest_mock import MockerFixture

from fetch_everything_pipeline.fetch import (
    FER_FETCH_ERRORS,
    OutputDirectoryError,
    build_fetcher,
    enabled_providers,
    fetch_fulltexts,
    prepare_output_dir,
)
from fetch_everything_pipeline.file_io import IdentifierDOIPair
from fetch_everything_pipeline.models import Status
from fetch_everything_pipeline.settings import PipelineSettings
from tests.fakes import mock_fetch


@pytest.fixture
def output_dir(tmp_path: Path) -> Path:
    return tmp_path / "pdfs"


def chunks_passed(test_fetcher: FullTextBatchFetcher) -> list[list[str]]:
    """Return the normalised DOIs passed to the fetcher in each call."""
    return [
        [
            study.doi.identifier
            for study in call.kwargs["input_study_collection"].studies
        ]
        for call in test_fetcher.get_many_fulltext_pdfs_cycling_apis.call_args_list
    ]


async def test_fetch_fulltexts_one_result_per_input_in_input_order(
    test_fetcher: FullTextBatchFetcher, output_dir: Path
):
    test_fetcher.get_many_fulltext_pdfs_cycling_apis.side_effect = mock_fetch(
        {"10.1000/a": "OPENALEX", "10.1000/c": "UNPAYWALL"}
    )
    identifiers = [
        IdentifierDOIPair(item_id="item-0", doi="10.1000/a"),
        IdentifierDOIPair(item_id="item-1", doi="not a doi"),
        IdentifierDOIPair(item_id="item-2", doi="10.1000/b"),
        IdentifierDOIPair(item_id="item-3", doi="https://doi.org/10.1000/A"),
        IdentifierDOIPair(item_id="item-4", doi="10.1000/c"),
    ]

    results = await fetch_fulltexts(identifiers, output_dir, test_fetcher)

    assert [r.index for r in results] == [0, 1, 2, 3, 4]
    assert [r.input_doi for r in results] == [i.doi for i in identifiers]
    assert [r.input_id for r in results] == [i.item_id for i in identifiers]
    assert [r.status for r in results] == [
        Status.FETCHED,
        Status.INVALID_DOI,
        Status.NOT_FOUND,
        Status.FETCHED,
        Status.FETCHED,
    ]
    assert [r.normalised_doi for r in results] == [
        "10.1000/a",
        None,
        "10.1000/b",
        "10.1000/a",
        "10.1000/c",
    ]


@pytest.mark.parametrize("source", list(ExternalAPI))
async def test_fetch_fulltexts_source_passed_through_from_fer(
    test_fetcher: FullTextBatchFetcher, output_dir: Path, source: ExternalAPI
):
    test_fetcher.get_many_fulltext_pdfs_cycling_apis.side_effect = mock_fetch(
        {"10.1000/a": source.name}
    )

    [result] = await fetch_fulltexts(
        [IdentifierDOIPair(item_id="item-0", doi="10.1000/a")], output_dir, test_fetcher
    )

    assert result.status is Status.FETCHED
    assert result.source is source
    assert result.path is not None
    assert result.path.parent == output_dir


async def test_fetch_fulltexts_duplicates_fetched_once_and_share_result(
    test_fetcher: FullTextBatchFetcher, output_dir: Path
):
    test_fetcher.get_many_fulltext_pdfs_cycling_apis.side_effect = mock_fetch(
        {"10.1000/a": "CROSSREF"}
    )

    first, second = await fetch_fulltexts(
        [
            IdentifierDOIPair(item_id="item-0", doi="10.1000/a"),
            IdentifierDOIPair(item_id="item-1", doi="doi:10.1000/A"),
        ],
        output_dir,
        test_fetcher,
    )

    assert chunks_passed(test_fetcher) == [["10.1000/a"]]
    assert first.model_dump(
        exclude={"index", "input_id", "input_doi"}
    ) == second.model_dump(exclude={"index", "input_id", "input_doi"})


@pytest.mark.parametrize(
    "error_type",
    [error for error in FER_FETCH_ERRORS if error is not ValidationError],
)
async def test_fetch_fulltexts_failing_chunk_does_not_affect_other_chunks(
    test_fetcher: FullTextBatchFetcher, output_dir: Path, error_type: type[Exception]
):
    """
    Test that a chunk that raises an error doesn't prevent other chunks from being fetched.

    ValidationError is excluded because it is raised for individual inputs, not the whole chunk.
    """
    test_fetcher.get_many_fulltext_pdfs_cycling_apis.side_effect = mock_fetch(
        {"10.1000/a": "OPENALEX", "10.1000/c": "OPENALEX"},
        fail_on=frozenset({"10.1000/b"}),
        error_type=error_type,
    )
    identifiers = [
        IdentifierDOIPair(item_id="item-0", doi="10.1000/a"),
        IdentifierDOIPair(item_id="item-1", doi="10.1000/b"),
        IdentifierDOIPair(item_id="item-2", doi="10.1000/c"),
    ]

    results = await fetch_fulltexts(identifiers, output_dir, test_fetcher, chunk_size=1)

    assert [r.status for r in results] == [Status.FETCHED, Status.ERROR, Status.FETCHED]
    assert results[1].error is not None
    assert results[1].error.startswith(f"{error_type.__name__}: ")
    assert "Error on 10.1000/b" in results[1].error


async def test_fetch_fulltexts_unexpected_exception_propagates(
    test_fetcher: FullTextBatchFetcher, output_dir: Path
):
    test_fetcher.get_many_fulltext_pdfs_cycling_apis.side_effect = mock_fetch(
        {}, fail_on=frozenset({"10.1000/a"}), error_type=RuntimeError
    )

    with pytest.raises(RuntimeError, match="Error on 10.1000/a"):
        await fetch_fulltexts(
            [IdentifierDOIPair(item_id="item-0", doi="10.1000/a")],
            output_dir,
            test_fetcher,
        )


async def test_fetch_fulltexts_failing_chunk_marks_every_input_in_it(
    test_fetcher: FullTextBatchFetcher, output_dir: Path
):
    test_fetcher.get_many_fulltext_pdfs_cycling_apis.side_effect = mock_fetch(
        {}, fail_on=frozenset({"10.1000/b"})
    )
    identifiers = [
        IdentifierDOIPair(item_id="item-0", doi="10.1000/a"),
        IdentifierDOIPair(item_id="item-1", doi="10.1000/b"),
        IdentifierDOIPair(item_id="item-2", doi="10.1000/a"),
    ]
    results = await fetch_fulltexts(identifiers, output_dir, test_fetcher, chunk_size=2)

    assert [r.status for r in results] == [Status.ERROR] * 3


async def test_fetch_fulltexts_chunks_unique_dois(
    test_fetcher: FullTextBatchFetcher, output_dir: Path
):
    identifiers = [
        IdentifierDOIPair(item_id="item-0", doi="10.1000/0"),
        IdentifierDOIPair(item_id="item-1", doi="not a doi"),
        IdentifierDOIPair(item_id="item-2", doi="https://doi.org/10.1000/0"),
        IdentifierDOIPair(item_id="item-3", doi="10.1000/1"),
        IdentifierDOIPair(item_id="item-4", doi="10.1000/2"),
        IdentifierDOIPair(item_id="item-5", doi="doi:10.1000/1"),
        IdentifierDOIPair(item_id="item-6", doi=""),
        IdentifierDOIPair(item_id="item-7", doi="10.1000/3"),
        IdentifierDOIPair(item_id="item-8", doi="10.1000/A"),
        IdentifierDOIPair(item_id="item-9", doi="10.1000/a"),
    ]

    await fetch_fulltexts(identifiers, output_dir, test_fetcher, chunk_size=2)

    assert chunks_passed(test_fetcher) == [
        ["10.1000/0", "10.1000/1"],
        ["10.1000/2", "10.1000/3"],
        ["10.1000/a"],
    ]


async def test_fetch_fulltexts_unexpected_source_is_error(
    test_fetcher: FullTextBatchFetcher, output_dir: Path
):
    """FER reports `robot_title` for files already on disk; that isn't a provider."""
    test_fetcher.get_many_fulltext_pdfs_cycling_apis.side_effect = mock_fetch(
        {"10.1000/a": "Fetch Everything Robot (FER)"}
    )

    [result] = await fetch_fulltexts(
        [IdentifierDOIPair(item_id="item-0", doi="10.1000/a")], output_dir, test_fetcher
    )

    assert result.status is Status.ERROR
    assert result.source is None
    assert result.error == "Unexpected source 'Fetch Everything Robot (FER)'"


async def test_fetch_fulltexts_missing_fer_result_is_error(
    test_fetcher: FullTextBatchFetcher, output_dir: Path
):
    test_fetcher.get_many_fulltext_pdfs_cycling_apis.side_effect = None
    test_fetcher.get_many_fulltext_pdfs_cycling_apis.return_value = []

    [result] = await fetch_fulltexts(
        [IdentifierDOIPair(item_id="item-0", doi="10.1000/a")], output_dir, test_fetcher
    )

    assert result.status is Status.ERROR
    assert result.error == "FER returned no result"


async def test_fetch_fulltexts_all_invalid_skips_fetcher(
    test_fetcher: FullTextBatchFetcher, output_dir: Path
):
    results = await fetch_fulltexts(
        [
            IdentifierDOIPair(item_id="item-0", doi="bad"),
            IdentifierDOIPair(item_id="item-1", doi=""),
        ],
        output_dir,
        test_fetcher,
    )

    assert [r.status for r in results] == [Status.INVALID_DOI] * 2
    test_fetcher.get_many_fulltext_pdfs_cycling_apis.assert_not_called()


async def test_fetch_fulltexts_empty_input(
    test_fetcher: FullTextBatchFetcher, output_dir: Path
):
    assert await fetch_fulltexts([], output_dir, test_fetcher) == []
    test_fetcher.get_many_fulltext_pdfs_cycling_apis.assert_not_called()


async def test_fetch_fulltexts_creates_missing_output_dir(
    test_fetcher: FullTextBatchFetcher, tmp_path: Path
):
    output_dir = tmp_path / "new" / "pdfs"

    await fetch_fulltexts(
        [IdentifierDOIPair(item_id="item-0", doi="10.1000/a")], output_dir, test_fetcher
    )

    assert output_dir.is_dir()


async def test_fetch_fulltexts_rejects_non_empty_output_dir(
    test_fetcher: FullTextBatchFetcher, output_dir: Path
):
    output_dir.mkdir()
    (output_dir / "stale.pdf").write_bytes(b"%PDF")

    with pytest.raises(OutputDirectoryError):
        await fetch_fulltexts(
            [IdentifierDOIPair(item_id="item-0", doi="10.1000/a")],
            output_dir,
            test_fetcher,
        )
    test_fetcher.get_many_fulltext_pdfs_cycling_apis.assert_not_called()


async def test_fetch_fulltexts_rejects_output_path_that_is_a_file(
    test_fetcher: FullTextBatchFetcher, tmp_path: Path
):
    output_dir = tmp_path / "pdfs"
    output_dir.write_text("not a directory")

    with pytest.raises(OutputDirectoryError):
        await fetch_fulltexts(
            [IdentifierDOIPair(item_id="item-0", doi="10.1000/a")],
            output_dir,
            test_fetcher,
        )


@pytest.mark.parametrize("chunk_size", [0, -1])
async def test_fetch_fulltexts_rejects_invalid_chunk_size(
    test_fetcher: FullTextBatchFetcher, output_dir: Path, chunk_size: int
):
    with pytest.raises(ValueError, match="chunk_size"):
        await fetch_fulltexts(
            [IdentifierDOIPair(item_id="item-0", doi="10.1000/a")],
            output_dir,
            test_fetcher,
            chunk_size=chunk_size,
        )


@pytest.mark.parametrize(
    ("failing", "expected"),
    [
        ({api.name for api in ExternalAPI}, Status.ERROR),
        ({ExternalAPI.OPENALEX.name}, Status.NOT_FOUND),
        (set(), Status.NOT_FOUND),
    ],
    ids=["all-fail", "some-fail", "none-fail"],
)
async def test_fetch_chunk_handles_failed_providers(
    mocker: MockerFixture,
    test_settings: PipelineSettings,
    output_dir: Path,
    failing: set[str],
    expected: Status,
    caplog: pytest.LogCaptureFixture,
):
    test_identifiers = [IdentifierDOIPair(item_id="item-0", doi="10.1000/abc")]
    fetcher = build_fetcher(test_settings)

    for api_name in fetcher.all_api_configs["fulltext"]:
        mocker.patch.object(
            fetcher.full_text_fetcher.fetchers[api_name.lower()],
            "fetch_many_full_texts",
            side_effect=BaseAuthError if api_name in failing else None,
            return_value=[],
        )
    with caplog.at_level("WARNING"):
        [result] = await fetch_fulltexts(test_identifiers, output_dir, fetcher)

    assert result.status == expected
    if expected == Status.ERROR:
        assert result.error == "All fulltext providers failed"
    if failing and expected != Status.ERROR:
        assert "Some fulltext providers failed" in caplog.text


async def test_concurrent_runs_on_shared_fetcher_record_own_failures(
    mocker: MockerFixture, test_settings: PipelineSettings, tmp_path: Path
):
    fetcher = build_fetcher(test_settings)
    failing_dir = tmp_path / "failing"
    not_found_dir = tmp_path / "not_found"
    provider_fetch = fetcher.full_text_fetcher.fetch

    async def fail_in_failing_dir(
        _study_collection: DOIStudyCollection, output_directory: Path, **_: object
    ) -> list[RetrievedFullText]:
        """
        Fail in the `failing_dir` and yield control to allow interleaving.

        Yields with asyncio sleep call.

        """
        await asyncio.sleep(0)
        if output_directory == failing_dir:
            raise BaseAuthError
        return []

    for api_name in fetcher.all_api_configs["fulltext"]:
        mocker.patch.object(
            fetcher.full_text_fetcher.fetchers[api_name.lower()],
            "fetch_many_full_texts",
            side_effect=fail_in_failing_dir,
        )

    [failing], [not_found] = await asyncio.gather(
        fetch_fulltexts(
            [IdentifierDOIPair(item_id="item-0", doi="10.1000/a")], failing_dir, fetcher
        ),
        fetch_fulltexts(
            [IdentifierDOIPair(item_id="item-0", doi="10.1000/b")],
            not_found_dir,
            fetcher,
        ),
    )

    assert failing.status == Status.ERROR
    assert not_found.status == Status.NOT_FOUND
    assert fetcher.full_text_fetcher.fetch == provider_fetch


@pytest.mark.parametrize(
    ("update", "expected"),
    [
        pytest.param(
            {},
            [ExternalAPI.OPENALEX, ExternalAPI.CROSSREF, ExternalAPI.UNPAYWALL],
            id="scopus-dropped-without-key",
        ),
        pytest.param(
            {"openalex_key": None},
            [ExternalAPI.CROSSREF, ExternalAPI.UNPAYWALL],
            id="openalex-and-scopus-dropped-without-keys",
        ),
        pytest.param(
            {"openalex_key": SecretStr("")},
            [ExternalAPI.CROSSREF, ExternalAPI.UNPAYWALL],
            id="empty-openalex-key-counts-as-missing",
        ),
        pytest.param(
            {"elsevier_scopus_key": SecretStr("scopus-test-key"), "use_scopus": True},
            [
                ExternalAPI.OPENALEX,
                ExternalAPI.CROSSREF,
                ExternalAPI.UNPAYWALL,
                ExternalAPI.SCOPUS,
            ],
            id="all-providers-in-priority-order",
        ),
        pytest.param(
            {
                "elsevier_scopus_key": SecretStr("scopus-test-key"),
                "elsevier_scopus_inst_token": SecretStr("scopus-test-token"),
            },
            [ExternalAPI.OPENALEX, ExternalAPI.CROSSREF, ExternalAPI.UNPAYWALL],
            id="scopus-off-by-default-despite-credentials",
        ),
        pytest.param(
            {"use_scopus": True},
            [ExternalAPI.OPENALEX, ExternalAPI.CROSSREF, ExternalAPI.UNPAYWALL],
            id="use-scopus-still-needs-key",
        ),
    ],
)
def test_enabled_providers(
    test_settings: PipelineSettings,
    update: dict[str, Any],
    expected: list[ExternalAPI],
):
    fetcher = build_fetcher(test_settings.model_copy(update=update))

    assert enabled_providers(fetcher) == expected


def test_build_fetcher_passes_credentials(test_settings: PipelineSettings):
    """Storage settings are unset; building the fetcher must still work."""
    fetcher = build_fetcher(test_settings)
    openalex = fetcher.all_api_configs["fulltext"][ExternalAPI.OPENALEX.name]

    assert (
        openalex.headers["api_key"] == "openalex-test-key"  # pragma: allowlist secret
    )
    assert openalex.query_params is not None
    assert openalex.query_params["mailto"] == "pipeline@example.org"


def test_build_fetcher_overrides_fer_wait_times(test_settings: PipelineSettings):
    """The settings' wait times replace the ones FER builds its fetchers with."""
    test_openalex_wait_time = 99.9
    test_crossref_wait_time = 99
    settings = test_settings.model_copy(
        update={
            "wait_time_openalex": test_openalex_wait_time,
            "wait_time_crossref": test_crossref_wait_time,
        }
    )

    fetchers = build_fetcher(settings).full_text_fetcher.fetchers

    assert OpenalexFetcher(settings).wait_time_seconds != test_openalex_wait_time
    assert CrossrefFetcher(settings).wait_time_seconds != test_crossref_wait_time
    assert (
        fetchers[ExternalAPI.OPENALEX.value].wait_time_seconds
        == test_openalex_wait_time
    )
    assert (
        fetchers[ExternalAPI.CROSSREF.value].wait_time_seconds
        == test_crossref_wait_time
    )


def test_prepare_output_dir_success(tmp_path: Path):
    output_dir = tmp_path / "pdfs"
    prepare_output_dir(output_dir)
    assert output_dir.is_dir()
    assert list(output_dir.iterdir()) == []


@pytest.mark.parametrize(
    "error_type",
    [
        FileExistsError("file exists"),
        OSError("os error"),
    ],
)
def test_prepare_output_dir_errors_caught(
    mocker: MockerFixture,
    tmp_path: Path,
    error_type: Exception,
):
    output_dir = tmp_path / "pdfs"
    mocker.patch("pathlib.Path.mkdir", side_effect=error_type)

    with pytest.raises(OutputDirectoryError):
        prepare_output_dir(output_dir)


def test_prepare_output_dir_directory_initially_not_empty(
    tmp_path: Path,
):
    output_dir = tmp_path / "pdfs"
    output_dir.mkdir()
    (output_dir / "dummy.pdf").write_text("dummy")

    with pytest.raises(OutputDirectoryError) as not_empty_error:
        prepare_output_dir(output_dir)

    assert f"Output directory {output_dir} is not empty" in str(not_empty_error.value)


def test_prepare_output_dir_accepts_existing_empty_directory(tmp_path: Path):
    output_dir = tmp_path / "pdfs"
    output_dir.mkdir()

    prepare_output_dir(output_dir)

    assert list(output_dir.iterdir()) == []
