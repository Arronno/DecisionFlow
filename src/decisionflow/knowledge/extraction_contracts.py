"""Bounded parser protocol and exact locators into normalized extracted text."""

import hashlib
from importlib.metadata import version
from typing import Self

from pydantic import Field, model_validator

from decisionflow.domain.research import Contract

EXTRACTOR_VERSION = f"text-v1:pypdf-{version('pypdf')}"


class Segment(Contract):
    start: int = Field(ge=0, le=1000000)
    end: int = Field(gt=0, le=1000000)
    page: int | None = Field(default=None, ge=1, le=200)
    heading: str | None = Field(default=None, max_length=200)


class ExtractedText(Contract):
    extractor_version: str = Field(default=EXTRACTOR_VERSION, min_length=1, max_length=40)
    text: str = Field(min_length=1, max_length=1000000)
    text_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    segments: tuple[Segment, ...] = Field(min_length=1, max_length=1000)
    page_count: int | None = Field(default=None, ge=1, le=200)

    @model_validator(mode="after")
    def valid_offsets(self) -> Self:
        if (
            not self.text.strip()
            or "\x00" in self.text
            or self.text_hash != hashlib.sha256(self.text.encode()).hexdigest()
        ):
            raise ValueError("Invalid extracted text or hash")
        previous = 0
        for segment in self.segments:
            if not previous <= segment.start < segment.end <= len(self.text):
                raise ValueError("Invalid segment offsets")
            if (self.page_count is None and segment.page is not None) or (
                self.page_count is not None
                and (segment.page is None or segment.page > self.page_count)
            ):
                raise ValueError("Invalid page locator")
            if self.text[previous : segment.start].strip():
                raise ValueError("Text missing from segments")
            previous = segment.end
        if self.text[previous:].strip():
            raise ValueError("Text missing from segments")
        return self
