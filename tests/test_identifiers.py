"""Tests for identifier preparation."""

import pytest
from fer.local.run import generate_study_collection_from_dois

from fetch_everything_pipeline.file_io import IdentifierDOIPair
from fetch_everything_pipeline.identifiers import (
    PreparedIdentifiers,
    prepare_identifiers,
)
from fetch_everything_pipeline.models import Status


def all_indices(prepared: PreparedIdentifiers) -> list[int]:
    """Return a sorted list of all input indices in `prepared`."""
    valid = [i for indices in prepared.input_indices.values() for i in indices]
    invalid = [result.index for result in prepared.invalid]
    return sorted(valid + invalid)


@pytest.mark.parametrize(
    "input_identifiers",
    [
        IdentifierDOIPair(item_id="item1", doi="10.1000/abc"),
        IdentifierDOIPair(item_id="item2", doi="10.1000/ABC"),
        IdentifierDOIPair(item_id="item3", doi="https://doi.org/10.1000/abc"),
        IdentifierDOIPair(item_id="item4", doi="http://doi.org/10.1000/abc"),
        IdentifierDOIPair(item_id="item5", doi="https://dx.doi.org/10.1000/abc"),
        IdentifierDOIPair(item_id="item6", doi="http://dx.doi.org/10.1000/abc"),
        IdentifierDOIPair(item_id="item7", doi="doi:10.1000/abc"),
        IdentifierDOIPair(item_id="item8", doi="DOI: 10.1000/abc"),
        IdentifierDOIPair(item_id="item9", doi="  10.1000/abc  "),
        IdentifierDOIPair(item_id="item10", doi="\t10.1000/abc\n"),
        IdentifierDOIPair(item_id="item11", doi=" https://doi.org/10.1000/abc "),
    ],
)
def test_normalises_prefixes_and_case(input_identifiers: IdentifierDOIPair):
    prepared = prepare_identifiers([input_identifiers])

    assert [study.doi.identifier for study in prepared.studies.studies] == [
        "10.1000/abc"
    ]
    assert prepared.invalid == []


def test_uid_matches_fer():
    """The same DOI must get the same uid, and so the same file name, as in FER."""
    identifiers = [
        IdentifierDOIPair(item_id="item1", doi="10.1000/abc"),
        IdentifierDOIPair(item_id="item2", doi="10.1000/xyz"),
    ]
    dois = [id_pair.doi for id_pair in identifiers]
    fer_uids = [
        study.uid for study in generate_study_collection_from_dois(dois).studies
    ]

    assert [
        study.uid for study in prepare_identifiers(identifiers).studies.studies
    ] == fer_uids


def test_duplicates_share_one_study():
    test_identifiers = [
        IdentifierDOIPair(item_id="item1", doi="10.1000/abc"),
        IdentifierDOIPair(item_id="item2", doi="https://doi.org/10.1000/ABC"),
        IdentifierDOIPair(item_id="item3", doi="10.1000/xyz"),
        IdentifierDOIPair(item_id="item4", doi="doi:10.1000/abc"),
    ]
    prepared = prepare_identifiers(test_identifiers)

    abc, xyz = prepared.studies.studies
    assert abc.doi.identifier == "10.1000/abc"
    assert xyz.doi.identifier == "10.1000/xyz"
    assert prepared.input_indices == {abc.uid: [0, 1, 3], xyz.uid: [2]}


def test_padded_duplicate_shares_study_with_unpadded():
    test_identifier_combo = [
        IdentifierDOIPair(item_id="item1", doi="10.1000/abc"),
        IdentifierDOIPair(item_id="item2", doi=" 10.1000/abc "),
    ]
    prepared = prepare_identifiers(test_identifier_combo)

    [study] = prepared.studies.studies
    assert prepared.input_indices == {study.uid: [0, 1]}


@pytest.mark.parametrize("input_doi", ["not a doi", "", "   ", "https://doi.org/"])
def test_invalid_input_becomes_invalid_doi_result(input_doi: str):
    test_identifier_combo = [
        IdentifierDOIPair(item_id="item1", doi="10.1000/abc"),
        IdentifierDOIPair(item_id="item2", doi=input_doi),
    ]
    prepared = prepare_identifiers(test_identifier_combo)

    assert len(prepared.studies.studies) == 1
    [result] = prepared.invalid
    assert result.index == 1
    assert result.input_id == "item2"
    assert result.input_doi == input_doi
    assert result.normalised_doi is None
    assert result.status is Status.INVALID_DOI
    assert result.error


def test_every_input_accounted_for_once():
    identifiers = [
        IdentifierDOIPair(item_id="item1", doi="10.1000/abc"),
        IdentifierDOIPair(item_id="item2", doi="bad"),
        IdentifierDOIPair(item_id="item3", doi="10.1000/ABC"),
        IdentifierDOIPair(item_id="item4", doi=""),
        IdentifierDOIPair(item_id="item5", doi="10.1000/xyz"),
        IdentifierDOIPair(item_id="item6", doi="bad"),
    ]

    assert all_indices(prepare_identifiers(identifiers)) == list(
        range(len(identifiers))
    )


def test_empty_list():
    prepared = prepare_identifiers([])

    assert prepared.studies.studies == []
    assert prepared.input_indices == {}
    assert prepared.invalid == []
