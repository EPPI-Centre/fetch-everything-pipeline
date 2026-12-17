"""Tests for the pipeline result contract."""

import csv
from pathlib import Path

import pytest
from fer.config import ExternalAPI as FERExternalAPI
from pydantic import ValidationError

from fetch_everything_pipeline.file_io import write_results
from fetch_everything_pipeline.models import (
    PipelineResult,
    Status,
)


def test_serialised_shape(tmp_path: Path, results: list[PipelineResult]):
    path = tmp_path / "results.csv"
    write_results(results[:2], path)

    with path.open(encoding="utf-8", newline="") as f:
        first, second = csv.DictReader(f)
    assert first == {
        "index": "0",
        "input_id": "item-0",
        "input_doi": "https://doi.org/10.1000/ABC",
        "normalised_doi": "10.1000/abc",
        "status": Status.FETCHED.value,
        "source": FERExternalAPI.OPENALEX,
        "path": str(Path("out/pdfs/abc.pdf")),
        "blob_name": "",
        "abstract": "",
        "error": "",
    }
    assert second == {
        "index": "1",
        "input_id": "item-1",
        "input_doi": "not a doi",
        "normalised_doi": "",
        "status": Status.INVALID_DOI.value,
        "source": "",
        "path": "",
        "blob_name": "",
        "abstract": "",
        "error": "",
    }


def test_status_values():
    assert {s.value for s in Status} == {
        "fetched",
        "not_found",
        "invalid_doi",
        "error",
        "upload_failed",
    }


def test_rejects_unknown_status():
    with pytest.raises(ValidationError):
        PipelineResult(index=0, input_id="item-0", input_doi="10.1/x", status="lost")


@pytest.mark.parametrize("source", list(FERExternalAPI))
def test_accepts_every_external_api_source(source: FERExternalAPI):
    result = PipelineResult(
        index=0,
        input_id="item-0",
        input_doi="10.1/x",
        status=Status.FETCHED,
        source=source.value,
    )
    assert result.source == source


def test_rejects_source_outside_external_api():
    """
    Rejects any source that is not in the ExternalAPI enum.

    This is a safety check to ensure that only valid external APIs are used as sources.
    FER reports `settings.robot_title` for files already on disk
    and that must not get passed as a provider in this case.
    """
    with pytest.raises(ValidationError):
        PipelineResult(
            index=0,
            input_id="item-0",
            input_doi="10.1/x",
            status=Status.FETCHED,
            source="fetch-everything-robot",
        )


def test_rejects_negative_index():
    with pytest.raises(ValidationError):
        PipelineResult(
            index=-1, input_id="item-0", input_doi="10.1/x", status=Status.NOT_FOUND
        )


def test_results_are_immutable(results):
    with pytest.raises(ValidationError):
        results[0].status = Status.ERROR
