"""Define models for the fetch everything pipeline."""

from enum import StrEnum, auto
from pathlib import Path

from fer.config import ExternalAPI
from pydantic import BaseModel, ConfigDict, Field


class Status(StrEnum):
    """
    Detail the outcome of processing a single input DOI.

    Attributes:
        FETCHED: A full-text file was retrieved.
        NOT_FOUND: No provider returned a full-text file.
        INVALID_DOI: The input could not be normalised to a valid DOI.
        ERROR: An unexpected error occurred while fetching.
        UPLOAD_FAILED: The file was fetched but could not be uploaded.

    """

    FETCHED = auto()
    NOT_FOUND = auto()
    INVALID_DOI = auto()
    ERROR = auto()
    UPLOAD_FAILED = auto()


class PipelineResult(BaseModel):
    """
    Result for one input DOI.

    Attributes:
        index: Position of the input in the input list.
        input_id: The item ID exactly as supplied.
        input_doi: The DOI string exactly as supplied.
        normalised_doi: The normalised DOI, or None if the input was invalid.
        status: Outcome of processing this input.
        source: External API that supplied the full text, when fetched.
        path: Path of the fetched file, when fetched. The CLI writes it
            relative to the output directory.
        blob_name: Name of the uploaded blob, when uploaded.
        error: Error message, when processing failed.

    """

    model_config = ConfigDict(frozen=True)

    index: int = Field(ge=0)
    input_id: str
    input_doi: str
    normalised_doi: str | None = None
    status: Status
    source: ExternalAPI | None = None
    path: Path | None = None
    blob_name: str | None = None
    error: str | None = None
