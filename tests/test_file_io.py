"""Test file read and write functionality."""

from collections.abc import Callable
from pathlib import Path

import pytest

from fetch_everything_pipeline.file_io import (
    IdentifierDOIPair,
    InputFileError,
    PDFPathError,
    read_identifiers,
    relative_pdf_path,
)
from fetch_everything_pipeline.models import PipelineResult, Status

PDF_DIR_NAME = "pdfs"


def editable_input_file(tmp_path: Path, doi_content: list[str]) -> Path:
    path = tmp_path / "editable_dois.tsv"
    item_id_doi_combination = [f"item{i+1}\t{doi}" for i, doi in enumerate(doi_content)]
    path.write_text("\n".join(item_id_doi_combination) + "\n")
    return path


def test_read_identifiers_happy_path(input_file: Path):
    result = read_identifiers(input_file)
    assert len(result) == len(
        input_file.read_text().strip().split("\n")
    ), "Should include the entire input file content"
    assert all(
        isinstance(item, IdentifierDOIPair) for item in result
    ), "should return a list of IdentifierPair instances"
    assert result[0] == IdentifierDOIPair(item_id="item1", doi="10.1000/a")
    assert result[1] == IdentifierDOIPair(item_id="item2", doi="not a doi")
    assert result[2] == IdentifierDOIPair(
        item_id="item3", doi="https://doi.org/10.1000/A"
    )
    assert result[3] == IdentifierDOIPair(item_id="item4", doi="10.1000/b")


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


def test_read_identifiers_keeps_rows_with_missing_item_id(tmp_path: Path):
    path = tmp_path / "dois.tsv"
    path.write_text("\t10.1000/a\n")

    assert read_identifiers(path) == [
        IdentifierDOIPair(item_id="", doi="10.1000/a")
    ], "should keep a row with a missing item ID"


def test_read_identifiers_warns_on_missing_item_id(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    path = tmp_path / "dois.tsv"
    path.write_text("item1\t10.1000/a\n\t10.1000/b\n")

    read_identifiers(path)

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
    ], "should skip a first row whose DOI column isn't a DOI"
    assert "Skipping header row" in caplog.text, "should warn about the header"


def test_read_identifiers_only_checks_first_row_for_header(tmp_path: Path):
    path = tmp_path / "dois.tsv"
    path.write_text("item1\t10.1000/a\nItemId\tDOI\n")

    assert read_identifiers(path) == [
        IdentifierDOIPair(item_id="item1", doi="10.1000/a"),
        IdentifierDOIPair(item_id="ItemId", doi="DOI"),
    ], "should keep invalid DOIs after the first row"


def test_read_identifiers_first_row_with_empty_doi_is_not_header(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    path = tmp_path / "dois.tsv"
    path.write_text("item1\t\nitem2\t10.1000/a\n")

    assert read_identifiers(path) == [
        IdentifierDOIPair(item_id="item1", doi=""),
        IdentifierDOIPair(item_id="item2", doi="10.1000/a"),
    ], "should keep a first row with an empty DOI so it is reported as invalid"
    assert "Skipping header row" not in caplog.text


def test_read_identifiers_rejects_file_with_only_header(tmp_path: Path):
    path = tmp_path / "dois.tsv"
    path.write_text("ItemId\tDOI\n")

    with pytest.raises(InputFileError, match="No identifiers found in input file"):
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
    test_doi_list = ["10.1000/a", "not a doi", "10.1000/a"]
    identifier_file = editable_input_file(tmp_path, test_doi_list)
    assert read_identifiers(identifier_file) == [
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
    identifier_file = editable_input_file(tmp_path, ["bad"])
    identifier_file.write_bytes(b"\xff\xfe\x00bad")

    with pytest.raises(InputFileError, match="Cannot read input file"):
        read_identifiers(identifier_file)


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


def test_relative_pdf_path_leaves_results_without_path_unchanged(
    tmp_path: Path, fetched_at: Callable[[Path], PipelineResult]
):
    result = PipelineResult(
        index=0, input_id="item-0", input_doi="10.1000/a", status=Status.NOT_FOUND
    )

    assert relative_pdf_path(result, tmp_path) is result
