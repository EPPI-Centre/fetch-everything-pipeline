"""Tests for fetch orchestration."""

import asyncio
from json import JSONDecodeError
from pathlib import Path
from typing import Any

import pytest
from far.fetch_abstract import AbstractFetcher
from fer.data_models.generic import ExternalAPI as FERExternalAPI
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
    AbstractAPI,
    OutputDirectoryError,
    Status,
    abstract_fetch,
    build_fetcher,
    enabled_providers,
    fetch_fulltexts,
    prepare_output_dir,
)
from fetch_everything_pipeline.file_io import read_identifiers
from fetch_everything_pipeline.settings import PipelineSettings
from tests.fakes import mock_fetch, pairs

DEFAULT_CHUNK_SIZE = 2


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
    identifiers = pairs(
        "10.1000/a", "not a doi", "10.1000/b", "https://doi.org/10.1000/A", "10.1000/c"
    )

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


@pytest.mark.parametrize("source", list(FERExternalAPI))
async def test_fetch_fulltexts_source_passed_through_from_fer(
    test_fetcher: FullTextBatchFetcher, output_dir: Path, source: FERExternalAPI
):
    test_fetcher.get_many_fulltext_pdfs_cycling_apis.side_effect = mock_fetch(
        {"10.1000/a": source.name}
    )

    [result] = await fetch_fulltexts(pairs("10.1000/a"), output_dir, test_fetcher)

    assert result.status is Status.FETCHED
    assert result.source == source
    assert result.path is not None
    assert result.path.parent == output_dir


async def test_fetch_fulltexts_duplicates_fetched_once_and_share_result(
    test_fetcher: FullTextBatchFetcher, output_dir: Path
):
    test_fetcher.get_many_fulltext_pdfs_cycling_apis.side_effect = mock_fetch(
        {"10.1000/a": "CROSSREF"}
    )

    first, second = await fetch_fulltexts(
        pairs("10.1000/a", "doi:10.1000/A"), output_dir, test_fetcher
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
    results = await fetch_fulltexts(
        pairs("10.1000/a", "10.1000/b", "10.1000/c"),
        output_dir,
        test_fetcher,
        chunk_size=1,
    )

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
        await fetch_fulltexts(pairs("10.1000/a"), output_dir, test_fetcher)


async def test_fetch_fulltexts_failing_chunk_marks_every_input_in_it(
    test_fetcher: FullTextBatchFetcher, output_dir: Path
):
    test_fetcher.get_many_fulltext_pdfs_cycling_apis.side_effect = mock_fetch(
        {}, fail_on=frozenset({"10.1000/b"})
    )

    results = await fetch_fulltexts(
        pairs("10.1000/a", "10.1000/b", "10.1000/a"),
        output_dir,
        test_fetcher,
        chunk_size=2,
    )

    assert [r.status for r in results] == [Status.ERROR] * 3


async def test_fetch_fulltexts_chunks_unique_dois(
    test_fetcher: FullTextBatchFetcher, output_dir: Path
):
    identifiers = pairs(
        "10.1000/0",
        "not a doi",
        "https://doi.org/10.1000/0",
        "10.1000/1",
        "10.1000/2",
        "doi:10.1000/1",
        "",
        "10.1000/3",
        "10.1000/A",
        "10.1000/a",
    )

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

    [result] = await fetch_fulltexts(pairs("10.1000/a"), output_dir, test_fetcher)

    assert result.status is Status.ERROR
    assert result.source is None
    assert result.error == "Unexpected source 'Fetch Everything Robot (FER)'"


async def test_fetch_fulltexts_missing_fer_result_is_error(
    test_fetcher: FullTextBatchFetcher, output_dir: Path
):
    test_fetcher.get_many_fulltext_pdfs_cycling_apis.side_effect = None
    test_fetcher.get_many_fulltext_pdfs_cycling_apis.return_value = []

    [result] = await fetch_fulltexts(pairs("10.1000/a"), output_dir, test_fetcher)

    assert result.status is Status.ERROR
    assert result.error == "FER returned no result"


async def test_fetch_fulltexts_all_invalid_skips_fetcher(
    test_fetcher: FullTextBatchFetcher, output_dir: Path
):
    results = await fetch_fulltexts(pairs("bad", ""), output_dir, test_fetcher)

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

    await fetch_fulltexts(pairs("10.1000/a"), output_dir, test_fetcher)

    assert output_dir.is_dir()


async def test_fetch_fulltexts_rejects_non_empty_output_dir(
    test_fetcher: FullTextBatchFetcher, output_dir: Path
):
    output_dir.mkdir()
    (output_dir / "stale.pdf").write_bytes(b"%PDF")

    with pytest.raises(OutputDirectoryError):
        await fetch_fulltexts(pairs("10.1000/a"), output_dir, test_fetcher)
    test_fetcher.get_many_fulltext_pdfs_cycling_apis.assert_not_called()


async def test_fetch_fulltexts_rejects_output_path_that_is_a_file(
    test_fetcher: FullTextBatchFetcher, tmp_path: Path
):
    output_dir = tmp_path / "pdfs"
    output_dir.write_text("not a directory")

    with pytest.raises(OutputDirectoryError):
        await fetch_fulltexts(pairs("10.1000/a"), output_dir, test_fetcher)


@pytest.mark.parametrize("chunk_size", [0, -1])
async def test_fetch_fulltexts_rejects_invalid_chunk_size(
    test_fetcher: FullTextBatchFetcher, output_dir: Path, chunk_size: int
):
    with pytest.raises(ValueError, match="chunk_size"):
        await fetch_fulltexts(
            pairs("10.1000/a"), output_dir, test_fetcher, chunk_size=chunk_size
        )


@pytest.mark.parametrize(
    ("failing", "expected"),
    [
        ({api.name for api in FERExternalAPI}, Status.ERROR),
        ({FERExternalAPI.OPENALEX.name}, Status.NOT_FOUND),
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
    fetcher = build_fetcher(test_settings)

    for api_name in fetcher.all_api_configs["fulltext"]:
        mocker.patch.object(
            fetcher.full_text_fetcher.fetchers[api_name.lower()],
            "fetch_many_full_texts",
            side_effect=BaseAuthError if api_name in failing else None,
            return_value=[],
        )
    with caplog.at_level("WARNING"):
        [result] = await fetch_fulltexts(pairs("10.1000/abc"), output_dir, fetcher)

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
        fetch_fulltexts(pairs("10.1000/a"), failing_dir, fetcher),
        fetch_fulltexts(pairs("10.1000/b"), not_found_dir, fetcher),
    )

    assert failing.status == Status.ERROR
    assert not_found.status == Status.NOT_FOUND
    assert fetcher.full_text_fetcher.fetch == provider_fetch


@pytest.mark.parametrize(
    ("update", "expected"),
    [
        pytest.param(
            {},
            [
                FERExternalAPI.OPENALEX,
                FERExternalAPI.CROSSREF,
                FERExternalAPI.UNPAYWALL,
            ],
            id="scopus-dropped-without-key",
        ),
        pytest.param(
            {"openalex_key": None},
            [FERExternalAPI.CROSSREF, FERExternalAPI.UNPAYWALL],
            id="openalex-and-scopus-dropped-without-keys",
        ),
        pytest.param(
            {"openalex_key": SecretStr("")},
            [FERExternalAPI.CROSSREF, FERExternalAPI.UNPAYWALL],
            id="empty-openalex-key-counts-as-missing",
        ),
        pytest.param(
            {"elsevier_scopus_key": SecretStr("scopus-test-key"), "use_scopus": True},
            [
                FERExternalAPI.OPENALEX,
                FERExternalAPI.CROSSREF,
                FERExternalAPI.UNPAYWALL,
                FERExternalAPI.SCOPUS,
            ],
            id="all-providers-in-priority-order",
        ),
        pytest.param(
            {
                "elsevier_scopus_key": SecretStr("scopus-test-key"),
                "elsevier_scopus_inst_token": SecretStr("scopus-test-token"),
            },
            [
                FERExternalAPI.OPENALEX,
                FERExternalAPI.CROSSREF,
                FERExternalAPI.UNPAYWALL,
            ],
            id="scopus-off-by-default-despite-credentials",
        ),
        pytest.param(
            {"use_scopus": True},
            [
                FERExternalAPI.OPENALEX,
                FERExternalAPI.CROSSREF,
                FERExternalAPI.UNPAYWALL,
            ],
            id="use-scopus-still-needs-key",
        ),
    ],
)
def test_enabled_providers(
    test_settings: PipelineSettings,
    update: dict[str, Any],
    expected: list[FERExternalAPI],
):
    fetcher = build_fetcher(test_settings.model_copy(update=update))

    assert enabled_providers(fetcher) == expected


def test_build_fetcher_passes_credentials(test_settings: PipelineSettings):
    """Storage settings are unset; building the fetcher must still work."""
    fetcher = build_fetcher(test_settings)
    openalex = fetcher.all_api_configs["fulltext"][FERExternalAPI.OPENALEX.name]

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
        fetchers[FERExternalAPI.OPENALEX].wait_time_seconds == test_openalex_wait_time
    )
    assert (
        fetchers[FERExternalAPI.CROSSREF].wait_time_seconds == test_crossref_wait_time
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


def test_abstract_fetch_success(
    tmp_path: Path,
    mocker: MockerFixture,
    test_settings: PipelineSettings,
):
    input_file = tmp_path / "input"
    input_file.write_text("item-1\t10.1000/a\nitem-2\t10.1000/b")
    test_identifiers = read_identifiers(input_file)
    test_dois = [identifier.doi for identifier in test_identifiers]

    processor = mocker.patch(
        "fetch_everything_pipeline.fetch.set_up_processor"
    ).return_value
    mock_abstract_fetch = processor.abstract_fetcher.get_many_abstracts_cycling_apis
    mock_abstract_fetch.return_value = [
        {
            "doi": "10.1000/a",
            "abstract": "A successfully retrieved abstract",
            "source": "CROSSREF",
        },
        {
            "doi": "10.1000/b",
            "abstract": "B successfully retrieved abstract",
            "source": "PUBMED",
        },
    ]

    results = abstract_fetch(test_settings, DEFAULT_CHUNK_SIZE, test_identifiers)

    mock_abstract_fetch.assert_called_once_with(test_dois)

    assert all(
        result.status == Status.FETCHED for result in results
    ), "Expect all successfully retrieved abstracts to pick up a FETCHED status."
    assert all(
        result.abstract is not None for result in results
    ), "Expect all abstracts to be non-None."
    assert [result.abstract for result in results] == [
        "A successfully retrieved abstract",
        "B successfully retrieved abstract",
    ], "Expect all abstracts to contain the value given in the mock."


def test_abstract_fetch_partial_success(
    tmp_path: Path,
    mocker: MockerFixture,
    test_settings: PipelineSettings,
):
    (tmp_path / "input").write_text("item-1\t10.1000/a\nitem-2\t10.1000/b")
    test_identifiers = read_identifiers(tmp_path / "input")
    test_doi_list = [identifier.doi for identifier in test_identifiers]

    processor = mocker.patch(
        "fetch_everything_pipeline.fetch.set_up_processor"
    ).return_value
    mock_abstract_fetch = processor.abstract_fetcher.get_many_abstracts_cycling_apis
    mock_abstract_fetch.return_value = [
        {
            "doi": "10.1000/a",
            "abstract": "A successfully retrieved abstract",
            "source": "CROSSREF",
        },
        {"doi": "10.1000/b", "abstract": None, "source": "PUBMED"},
    ]

    results = abstract_fetch(test_settings, DEFAULT_CHUNK_SIZE, test_identifiers)

    mock_abstract_fetch.assert_called_once_with(test_doi_list)

    assert (
        results[0].status == Status.FETCHED
    ), "Expect at least one successfully retrieved abstract to pick up a FETCHED status."
    assert (
        results[1].status == Status.NOT_FOUND
    ), "Expect at least one failed abstract to pick up a NOT_FOUND status."


@pytest.mark.parametrize(
    ("error_type", "error_text"),
    [
        pytest.param(
            JSONDecodeError("Mock JSON decode error", "", 0),
            "Mock JSON decode error",
            id="json-decode-error",
        ),
        pytest.param(
            UnicodeDecodeError("utf-8", b"\xff", 0, 1, "Mock Unicode decode error"),
            "Mock Unicode decode error",
            id="unicode-decode-error",
        ),
    ],
)
def test_abstract_fetch_json_decode_error(
    tmp_path: Path,
    mocker: MockerFixture,
    test_settings: PipelineSettings,
    error_type: Exception,
    error_text: str,
):
    input_file = tmp_path / "input"
    input_file.write_text("item-1\t10.1000/a\nitem-2\t10.1000/b")
    test_identifiers = read_identifiers(input_file)
    test_doi_list = [identifier.doi for identifier in test_identifiers]

    processor = mocker.patch(
        "fetch_everything_pipeline.fetch.set_up_processor"
    ).return_value
    mock_abstract_fetch = processor.abstract_fetcher.get_many_abstracts_cycling_apis
    mock_abstract_fetch.side_effect = error_type

    results = abstract_fetch(test_settings, DEFAULT_CHUNK_SIZE, test_identifiers)

    mock_abstract_fetch.assert_called_once_with(test_doi_list)

    assert (
        results[0].status == Status.ERROR
    ), f"Expect an error ({error_text}) to pick up an ERROR status."


def test_abstract_fetch_mixed_valid_invalid_dois(
    tmp_path: Path,
    mocker: MockerFixture,
    test_settings: PipelineSettings,
):
    input_file = tmp_path / "input"
    input_file.write_text("item-1\t10.1000/a\nitem-2\tnot-a-real-doi")
    test_identifiers = read_identifiers(input_file)

    test_dois = [identifier.doi for identifier in test_identifiers]

    processor = mocker.patch(
        "fetch_everything_pipeline.fetch.set_up_processor"
    ).return_value
    mock_abstract_fetch = processor.abstract_fetcher.get_many_abstracts_cycling_apis
    mock_abstract_fetch.return_value = [
        {
            "doi": "10.1000/a",
            "abstract": "A successfully retrieved abstract",
            "source": "CROSSREF",
        },
    ]

    results = abstract_fetch(test_settings, DEFAULT_CHUNK_SIZE, test_identifiers)

    mock_abstract_fetch.assert_called_once_with([test_dois[0]])

    assert (
        results[0].status == Status.FETCHED
    ), "Expect a successfully retrieved abstract to pick up a FETCHED status."
    assert (
        results[1].status == Status.INVALID_DOI
    ), "Expect an invalid DOI to pick up an INVALID_DOI status."


@pytest.mark.parametrize(
    ("error_type"),
    [
        pytest.param(
            JSONDecodeError("Mock JSON decode error", "", 0),
            id="json-decode-error",
        ),
        pytest.param(
            UnicodeDecodeError("utf-8", b"\xff", 0, 1, "Mock Unicode decode error"),
            id="unicode-decode-error",
        ),
    ],
)
def test_abstract_fetch_multiple_chunks_with_failures(
    tmp_path: Path,
    mocker: MockerFixture,
    test_settings: PipelineSettings,
    error_type: Exception,
):
    input_file = tmp_path / "input"
    input_file.write_text(
        "item-1\t10.1000/a\n"
        "item-2\t10.1000/b\n"
        "item-3\t10.1000/c\n"
        "item-4\t10.1000/d\n"
        "item-5\t10.1000/e\n"
        "item-6\t10.1000/f\n"
    )
    test_identifiers = read_identifiers(input_file)
    test_dois = [identifier.doi for identifier in test_identifiers]

    processor = mocker.patch(
        "fetch_everything_pipeline.fetch.set_up_processor"
    ).return_value
    mock_abstract_fetch = processor.abstract_fetcher.get_many_abstracts_cycling_apis
    mock_abstract_fetch.side_effect = [
        [
            {
                "doi": test_dois[0],
                "abstract": "A successfully retrieved abstract",
                "source": "CROSSREF",
            },
            {
                "doi": test_dois[1],
                "abstract": "Another successfully retrieved abstract",
                "source": "CROSSREF",
            },
        ],
        error_type,
        [
            {
                "doi": test_dois[4],
                "abstract": "Another successfully retrieved abstract",
                "source": "CROSSREF",
            },
            {
                "doi": test_dois[5],
                "abstract": "Another successfully retrieved abstract",
                "source": "CROSSREF",
            },
        ],
    ]

    results = abstract_fetch(test_settings, DEFAULT_CHUNK_SIZE, test_identifiers)

    assert [
        result.input_doi for result in results
    ] == test_dois, "Expect the input DOIs to match the test DOIs."

    assert (
        [result.status for result in results]
        == [
            Status.FETCHED,
            Status.FETCHED,
            Status.ERROR,
            Status.ERROR,
            Status.FETCHED,
            Status.FETCHED,
        ]
    ), "Expect the first chunk to fetch, the second chunk to fail, and the third chunk to fetch successfully."


@pytest.mark.parametrize("use_scopus", [True, False])
def test_abstract_fetch_provider_respects_scopus_toggle(
    tmp_path: Path,
    mocker: MockerFixture,
    test_settings: PipelineSettings,
    *,
    use_scopus: bool,
):
    input_file = tmp_path / "input"

    input_file.write_text("item-1\t10.1000/a\n")
    test_identifiers = read_identifiers(input_file)

    test_settings = test_settings.model_copy(update={"use_scopus": use_scopus})
    mock_processor_set_up = mocker.patch(
        "fetch_everything_pipeline.fetch.set_up_processor"
    )
    mock_processor_set_up.return_value.abstract_fetcher.get_many_abstracts_cycling_apis.return_value = []

    abstract_fetch(test_settings, DEFAULT_CHUNK_SIZE, test_identifiers)

    expected = None if use_scopus else [AbstractAPI.SCOPUS]
    mock_processor_set_up.assert_called_once_with(test_settings, expected)


@pytest.mark.parametrize(
    ("use_scopus", "scopus_key", "scopus_inst_token", "expected_providers"),
    [
        pytest.param(
            False,
            SecretStr("scopus"),
            SecretStr("scopus"),
            [AbstractAPI.CROSSREF, AbstractAPI.PUBMED],
            id="credentials-present-but-scopus-disabled",
        ),
        pytest.param(
            True,
            None,
            None,
            [AbstractAPI.CROSSREF, AbstractAPI.PUBMED],
            id="scopus-enabled-but-key-missing",
        ),
        pytest.param(
            True,
            SecretStr("scopus"),
            SecretStr("scopus"),
            [AbstractAPI.CROSSREF, AbstractAPI.PUBMED, AbstractAPI.SCOPUS],
            id="scopus-enabled-and-credentials-present",
        ),
    ],
)
def test_real_processor_wires_settings_to_far_providers(
    tmp_path: Path,
    mocker: MockerFixture,
    test_settings: PipelineSettings,
    scopus_key: SecretStr | None,
    scopus_inst_token: SecretStr | None,
    expected_providers: list[AbstractAPI],
    *,
    use_scopus: bool,
):
    settings = test_settings.model_copy(
        update={
            "use_scopus": use_scopus,
            "elsevier_scopus_key": scopus_key,
            "elsevier_scopus_inst_token": scopus_inst_token,
        }
    )
    input_file = tmp_path / "input"
    input_file.write_text("item-1\t10.1000/a\n")
    identifiers = read_identifiers(input_file)
    batch_configs: dict[str, Any] = {}

    def capture_config(
        abstract_fetcher: AbstractFetcher,
        _: list[str],
        *,
        verbose: bool = False,
    ) -> list[dict]:
        batch_configs.update(abstract_fetcher.master_api_config["batch"])
        return []

    mocker.patch.object(
        AbstractFetcher,
        "get_many_abstracts_cycling_apis",
        capture_config,
    )

    abstract_fetch(settings, DEFAULT_CHUNK_SIZE, identifiers)

    assert list(batch_configs) == [provider.name for provider in expected_providers]

    assert (
        batch_configs[AbstractAPI.CROSSREF.name].query_params["mailto"]
        == "pipeline@example.org"
    )
    assert (
        batch_configs[AbstractAPI.PUBMED.name].query_params["email"]
        == "pipeline@example.org"
    )

    if AbstractAPI.SCOPUS.name in batch_configs:
        scopus = batch_configs[AbstractAPI.SCOPUS.name]
        assert scopus.headers["X-ELS-APIKey"] == "scopus"  # pragma: allowlist secret
        assert scopus.headers["X-ELS-Insttoken"] == "scopus"  # pragma: allowlist secret


def test_abstract_fetch_all_invalid_dois(
    tmp_path: Path,
    mocker: MockerFixture,
    test_settings: PipelineSettings,
):
    input_file = tmp_path / "input"
    input_file.write_text("item-1\tan-invalid-doi\nitem-2\tanother-invalid-doi\n")
    test_identifiers = read_identifiers(input_file)

    processor = mocker.patch(
        "fetch_everything_pipeline.fetch.set_up_processor"
    ).return_value
    processor.abstract_fetcher.get_many_abstracts_cycling_apis.return_value = []

    results = abstract_fetch(test_settings, DEFAULT_CHUNK_SIZE, test_identifiers)

    assert all(
        result.status == Status.INVALID_DOI for result in results
    ), "Expect all invalid DOIs to result in INVALID_DOI status."
    processor.abstract_fetcher.get_many_abstracts_cycling_apis.assert_not_called()


def test_abstract_fetch_chunk_size_zero(
    tmp_path: Path,
    mocker: MockerFixture,
    test_settings: PipelineSettings,
):
    input_file = tmp_path / "input"
    input_file.write_text("item-1\t10.1000/a\nitem-2\t10.1000/b\n")
    test_identifiers = read_identifiers(input_file)

    chunk_size_zero = 0
    with pytest.raises(ValueError, match="chunk_size must be at least 1"):
        abstract_fetch(test_settings, chunk_size_zero, test_identifiers)


def test_abstract_fetch_maps_duplicate_and_normalised_responses(
    tmp_path: Path, mocker: MockerFixture, test_settings: PipelineSettings
):
    test_dois = ["10.1000/a", "10.1000/b", "https://doi.org/10.1000/A"]
    input_file = tmp_path / "input"
    input_file.write_text(
        "\n".join(f"item-{i+1}\t{doi}" for i, doi in enumerate(test_dois))
    )
    test_identifiers = read_identifiers(input_file)

    processor = mocker.patch(
        "fetch_everything_pipeline.fetch.set_up_processor"
    ).return_value
    mock_fetch = processor.abstract_fetcher.get_many_abstracts_cycling_apis
    mock_fetch.return_value = [
        {"doi": "10.1000/b", "abstract": "B", "source": "PUBMED"},
        {"doi": "10.1000/A", "abstract": "A", "source": "CROSSREF"},
    ]
    results = abstract_fetch(test_settings, DEFAULT_CHUNK_SIZE, test_identifiers)

    mock_fetch.assert_called_once_with(
        [identifier.doi for identifier in test_identifiers[:2]]
    )
    assert [result.input_id for result in results] == [
        identifier.item_id for identifier in test_identifiers
    ]
    assert [result.input_doi for result in results] == [
        identifier.doi for identifier in test_identifiers
    ]
    assert [result.abstract for result in results] == ["A", "B", "A"]
    assert [result.source for result in results] == [
        AbstractAPI.CROSSREF,
        AbstractAPI.PUBMED,
        AbstractAPI.CROSSREF,
    ]


@pytest.mark.parametrize(
    ("error_type", "error_text"),
    [
        pytest.param(
            JSONDecodeError("Mock JSON decode error", "", 0),
            "Mock JSON decode error",
            id="json-decode-error",
        ),
        pytest.param(
            UnicodeDecodeError("utf-8", b"\xff", 0, 1, "Mock Unicode decode error"),
            "Mock Unicode decode error",
            id="unicode-decode-error",
        ),
    ],
)
def test_abstract_fetch_marks_duplicates_on_chunk_failure(
    tmp_path: Path,
    mocker: MockerFixture,
    test_settings: PipelineSettings,
    error_type: Exception,
    error_text: str,
    caplog: pytest.LogCaptureFixture,
):
    doi_with_url = "https://doi.org/10.1000/A"
    doi_without_url = "10.1000/a"
    test_dois = [doi_without_url, doi_with_url]
    input_file = tmp_path / "input"
    input_file.write_text(
        "\n".join(f"item-{i+1}\t{doi}" for i, doi in enumerate(test_dois))
    )
    test_identifiers = read_identifiers(input_file)

    processor = mocker.patch(
        "fetch_everything_pipeline.fetch.set_up_processor"
    ).return_value
    mock_fetch = processor.abstract_fetcher.get_many_abstracts_cycling_apis
    mock_fetch.side_effect = error_type

    results = abstract_fetch(test_settings, DEFAULT_CHUNK_SIZE, test_identifiers)

    mock_fetch.assert_called_once_with(
        [identifier.doi for identifier in test_identifiers[:1]]
    )
    assert [result.input_id for result in results] == [
        identifier.item_id for identifier in test_identifiers
    ]
    assert [result.input_doi for result in results] == [
        identifier.doi for identifier in test_identifiers
    ]
    assert [result.status for result in results] == [Status.ERROR, Status.ERROR]
    assert all(result.error and error_text in result.error for result in results)
    assert (
        f"Bad response for chunk starting at index 0: {type(error_type).__name__}: {error_type}"
        in caplog.text
    )
