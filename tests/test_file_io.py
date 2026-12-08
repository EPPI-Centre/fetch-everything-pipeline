"""Test file read and write functionality."""

import csv
from collections.abc import Callable
from pathlib import Path

import pytest

from fetch_everything_pipeline import PDF_DIR_NAME
from fetch_everything_pipeline.file_io import (
    EmptyResultSetError,
    IdentifierDOIPair,
    InputFileError,
    PDFPathError,
    ResultsProcessingError,
    empty_cells_to_none,
    read_identifiers,
    read_results,
    relative_pdf_path,
    write_results,
)
from fetch_everything_pipeline.models import PipelineResult, Status


def read_rows(path: Path) -> list[list[str]]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.reader(f))


def test_read_identifiers_happy_path(input_file: Path):
    assert read_identifiers(input_file) == [
        IdentifierDOIPair(item_id="item1", doi="10.1000/a"),
        IdentifierDOIPair(item_id="item2", doi="not a doi"),
        IdentifierDOIPair(item_id="item3", doi="https://doi.org/10.1000/A"),
        IdentifierDOIPair(item_id="item4", doi="10.1000/b"),
    ], "should read every row as an item ID and DOI pair, in file order"


def test_read_identifiers_strips_and_skips_blank_lines(tmp_path: Path):
    path = tmp_path / "dois.tsv"
    path.write_text("  item1 \t  10.1000/a  \n\n   \n \t \nitem2\t10.1000/b\r\n")

    assert read_identifiers(path) == [
        IdentifierDOIPair(item_id="item1", doi="10.1000/a"),
        IdentifierDOIPair(item_id="item2", doi="10.1000/b"),
    ], "should strip whitespace and skip blank lines"


@pytest.mark.parametrize("line", ["item1\t", "item1\t   ", "item1"])
def test_read_identifiers_keeps_rows_with_missing_doi(tmp_path: Path, line: str):
    path = tmp_path / "dois.tsv"
    path.write_text(f"item0\t10.1000/a\n{line}\n")

    assert read_identifiers(path) == [
        IdentifierDOIPair(item_id="item0", doi="10.1000/a"),
        IdentifierDOIPair(item_id="item1", doi=""),
    ], "should keep a row with a missing DOI so it is reported as invalid"


def test_read_identifiers_keeps_and_warns_on_missing_item_id(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    path = tmp_path / "dois.tsv"
    path.write_text("item1\t10.1000/a\n\t10.1000/b\n")

    assert read_identifiers(path) == [
        IdentifierDOIPair(item_id="item1", doi="10.1000/a"),
        IdentifierDOIPair(item_id="", doi="10.1000/b"),
    ], "should keep a row with a missing item ID"
    assert "No item ID on line 2" in caplog.text, "should warn about a missing ID"


@pytest.mark.parametrize(
    "content",
    ["ItemId\tDOI\nitem1\t10.1000/a\n", "\n  \nItemId\tDOI\nitem1\t10.1000/a\n"],
)
def test_read_identifiers_skips_header_row(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, content: str
):
    path = tmp_path / "dois.tsv"
    path.write_text(content)

    assert read_identifiers(path) == [
        IdentifierDOIPair(item_id="item1", doi="10.1000/a")
    ], "should skip a first row with recognised header labels"
    assert "Skipping header row" in caplog.text, "should warn about the header"


def test_read_identifiers_only_checks_first_row_for_header(tmp_path: Path):
    path = tmp_path / "dois.tsv"
    path.write_text("item1\t10.1000/a\nItemId\tDOI\n")

    assert read_identifiers(path) == [
        IdentifierDOIPair(item_id="item1", doi="10.1000/a"),
        IdentifierDOIPair(item_id="ItemId", doi="DOI"),
    ], "should keep invalid DOIs after the first row"


@pytest.mark.parametrize("first_doi", ["", "10.123.456"])
def test_read_identifiers_first_row_with_invalid_doi_is_not_header(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, first_doi: str
):
    path = tmp_path / "dois.tsv"
    path.write_text(f"item1\t{first_doi}\nitem2\t10.1000/a\n")

    assert read_identifiers(path) == [
        IdentifierDOIPair(item_id="item1", doi=first_doi),
        IdentifierDOIPair(item_id="item2", doi="10.1000/a"),
    ], "should keep a first row with an invalid DOI so it is reported as invalid"
    assert "Skipping header row" not in caplog.text


def test_read_identifiers_rejects_file_with_only_header(tmp_path: Path):
    path = tmp_path / "dois.tsv"
    path.write_text("ItemId\tDOI\n")

    with pytest.raises(InputFileError, match="No identifiers found in input file"):
        read_identifiers(path)


def test_read_identifiers_rejects_file_without_tabs(tmp_path: Path):
    path = tmp_path / "dois.tsv"
    path.write_text("item1  10.1000/a\nitem2  10.1000/b\n")

    with pytest.raises(InputFileError, match="No tabs found in input file"):
        read_identifiers(path)


def test_read_identifiers_reads_quotes_literally(tmp_path: Path):
    path = tmp_path / "dois.tsv"
    path.write_text('item1\t10.1000/a\n"item2"\t10.1000/"b"\n')

    assert read_identifiers(path)[1] == IdentifierDOIPair(
        item_id='"item2"', doi='10.1000/"b"'
    ), "should treat quote characters as ordinary text"


def test_read_identifiers_ignores_byte_order_mark(tmp_path: Path):
    path = tmp_path / "dois.tsv"
    path.write_text("\ufeffitem1\t10.1000/a\nitem2\t10.1000/b\n", encoding="utf-8")
    assert read_identifiers(path) == [
        IdentifierDOIPair(item_id="item1", doi="10.1000/a"),
        IdentifierDOIPair(item_id="item2", doi="10.1000/b"),
    ], "should ignore a leading byte order mark"


def test_read_identifiers_keeps_duplicates_and_invalid_lines(tmp_path: Path):
    path = tmp_path / "dois.tsv"
    path.write_text("item1\t10.1000/a\nitem2\tnot a doi\nitem3\t10.1000/a\n")

    assert read_identifiers(path) == [
        IdentifierDOIPair(item_id="item1", doi="10.1000/a"),
        IdentifierDOIPair(item_id="item2", doi="not a doi"),
        IdentifierDOIPair(item_id="item3", doi="10.1000/a"),
    ], "should keep duplicates and invalid lines"


@pytest.mark.parametrize("content", ["", "\n  \n"])
def test_read_identifiers_rejects_file_without_dois(tmp_path: Path, content: str):
    path = tmp_path / "dois.tsv"
    path.write_text(content)

    with pytest.raises(InputFileError, match="No identifiers found in input file"):
        read_identifiers(path)


def test_read_identifiers_rejects_missing_file(tmp_path: Path):
    with pytest.raises(InputFileError, match="Cannot read input file"):
        read_identifiers(tmp_path / "missing.tsv")


def test_read_identifiers_rejects_non_utf8_file(tmp_path: Path):
    path = tmp_path / "dois.tsv"
    path.write_bytes(b"\xff\xfe\x00bad")

    with pytest.raises(InputFileError, match="Cannot read input file"):
        read_identifiers(path)


def test_read_identifiers_handles_field_excess_size_limit(tmp_path: Path):
    path = tmp_path / "dois.tsv"
    max_field_limit = 131072
    long_item_id = "item" * max_field_limit
    doi = "10.1000/"
    path.write_text(f"{long_item_id}\t{doi}\n")

    with pytest.raises(InputFileError, match="Cannot read input file"):
        read_identifiers(path)


def test_relative_pdf_path_is_relative_to_output_dir(
    tmp_path: Path, fetched_at: Callable[[Path], PipelineResult]
):
    output = tmp_path / "out"
    result = fetched_at(output / PDF_DIR_NAME / "abc.pdf")

    assert (
        relative_pdf_path(result, output).path == Path(PDF_DIR_NAME) / "abc.pdf"
    ), "should strip the output directory and keep the rest of the path"


def test_relative_pdf_path_keeps_nested_directories(
    tmp_path: Path, fetched_at: Callable[[Path], PipelineResult]
):
    output = tmp_path / "out"
    result = fetched_at(output / PDF_DIR_NAME / "nested" / "abc.pdf")

    assert (
        relative_pdf_path(result, output).path
        == Path(PDF_DIR_NAME) / "nested" / "abc.pdf"
    ), "should keep any directories below the output directory"


def test_relative_pdf_path_handles_relative_output_and_absolute_pdf(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fetched_at: Callable[[Path], PipelineResult],
):
    monkeypatch.chdir(tmp_path)
    result = fetched_at(tmp_path / "out" / PDF_DIR_NAME / "abc.pdf")

    assert (
        relative_pdf_path(result, Path("out")).path == Path(PDF_DIR_NAME) / "abc.pdf"
    ), "should resolve both paths before comparing them"


def test_relative_pdf_path_rejects_pdf_outside_output_dir(
    tmp_path: Path, fetched_at: Callable[[Path], PipelineResult]
):
    result = fetched_at(tmp_path / "elsewhere" / "abc.pdf")

    with pytest.raises(PDFPathError, match="is not inside the output directory"):
        relative_pdf_path(result, tmp_path / "out")


def test_relative_pdf_path_leaves_results_without_path_unchanged(tmp_path: Path):
    result = PipelineResult(
        index=0, input_id="item-0", input_doi="10.1000/a", status=Status.NOT_FOUND
    )

    assert relative_pdf_path(result, tmp_path) is result


def test_write_and_read_round_trip_happy_path(
    tmp_path: Path, results: list[PipelineResult]
):
    path = tmp_path / "results.csv"
    write_results(results, path)
    assert read_results(path) == results


def test_write_results_header_then_one_row_per_result_in_order(
    tmp_path: Path, results: list[PipelineResult]
):
    path = tmp_path / "results.csv"
    write_results(results, path)
    header, *rows = read_rows(path)
    assert header == list(PipelineResult.model_fields)
    assert [row[0] for row in rows] == ["0", "1", "2", "3"]


@pytest.mark.parametrize(
    "error",
    [
        "HTTPError: 503, retry later",
        'Unexpected source "robot"',
        "line one\nline two",
    ],
)
def test_write_and_read_round_trip_csv_handles_special_characters(
    tmp_path: Path, error: str
):
    result = PipelineResult(
        index=0,
        input_id="item-0",
        input_doi="10.1000/a,b",
        normalised_doi="10.1000/a,b",
        status=Status.ERROR,
        error=error,
    )
    path = tmp_path / "results.csv"
    write_results([result], path)
    assert read_results(path) == [result]


def test_round_trip_keeps_empty_input_doi(tmp_path: Path):
    result = PipelineResult(
        index=0, input_id="item-0", input_doi="", status=Status.INVALID_DOI
    )
    path = tmp_path / "results.csv"
    write_results([result], path)
    [read_back] = read_results(path)
    assert read_back.input_doi == ""
    assert read_back == result


def test_empty_cells_to_none_only_changes_empty_optional_fields():
    row = {
        "index": "0",
        "input_doi": "",
        "status": "invalid_doi",
        "source": "",
        "error": "test_error",
    }
    assert empty_cells_to_none(row) == {
        "index": "0",
        "input_doi": "",
        "status": "invalid_doi",
        "source": None,
        "error": "test_error",
    }


def test_write_overwrites_existing_file(tmp_path: Path, results: list[PipelineResult]):
    path = tmp_path / "results.csv"
    write_results(results, path)
    write_results(results[:1], path)
    assert read_results(path) == results[:1]


def test_write_results_raises_on_error(
    mocker, tmp_path: Path, results: list[PipelineResult]
):
    path = tmp_path / "results.jsonl"
    mocker.patch("pathlib.Path.open", side_effect=OSError("test error"))
    with pytest.raises(ResultsProcessingError):
        write_results(results, path)


def test_empty_results(tmp_path: Path):
    path = tmp_path / "results.csv"
    with pytest.raises(EmptyResultSetError):
        write_results([], path)


def test_write_reports_unwritable_path(tmp_path: Path, results: list[PipelineResult]):
    with pytest.raises(ResultsProcessingError, match="Failed to write results"):
        write_results(results, tmp_path / "missing" / "results.csv")


def test_read_skips_blank_lines(tmp_path: Path, results: list[PipelineResult]):
    path = tmp_path / "results.csv"
    write_results(results[:1], path)
    header, row = path.read_text(encoding="utf-8").splitlines()
    path.write_text(f"{header}\n\n{row}\n\n", encoding="utf-8")
    assert read_results(path) == results[:1]


def test_read_rejects_invalid_row(tmp_path: Path):
    path = tmp_path / "results.csv"
    path.write_text("index\n0\n", encoding="utf-8")
    with pytest.raises(ResultsProcessingError, match="Failed to validate"):
        read_results(path)


def test_read_rejects_unparseable_file(tmp_path: Path):
    path = tmp_path / "results.csv"
    path.write_text("index\n" + "x" * (csv.field_size_limit() + 1), encoding="utf-8")
    with pytest.raises(ResultsProcessingError, match="Failed to parse"):
        read_results(path)


def test_read_rejects_unterminated_quote(tmp_path: Path, results: list[PipelineResult]):
    path = tmp_path / "results.csv"
    write_results(results, path)
    header, first, *rest = path.read_text(encoding="utf-8").splitlines()
    path.write_text(
        "\n".join([header, f'{first}"unterminated', *rest]) + "\n", encoding="utf-8"
    )
    with pytest.raises(ResultsProcessingError, match="Failed to parse"):
        read_results(path)


def test_read_reports_missing_file(tmp_path: Path):
    with pytest.raises(ResultsProcessingError, match="Failed to read"):
        read_results(tmp_path / "missing.csv")


def test_read_identifiers_ignores_extra_columns(tmp_path: Path):
    path = tmp_path / "dois.tsv"
    test_header = "item_id\tdoi\textra"
    path.write_text(f"{test_header}\nitem1\t10.1000/a\tignored\n")

    assert read_identifiers(path) == [
        IdentifierDOIPair(item_id="item1", doi="10.1000/a")
    ], "should ignore columns after the second"
