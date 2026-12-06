"""What a knowledge source answers: ``stateway.knowledge.v1``."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

__all__ = ["KNOWLEDGE_SCHEMA", "USER_META", "Passage", "SearchResults"]

KNOWLEDGE_SCHEMA = "stateway.knowledge.v1"

USER_META = "stateway/on-behalf-of"
"""The key in a call's MCP ``_meta`` under which the gateway names the verified user."""


class Passage(BaseModel):
    """One piece of a document that matched."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(min_length=1, max_length=512)
    """Names this passage within the source, so an answer can cite it."""
    title: str = Field(max_length=300)
    text: str = Field(min_length=1, max_length=8000)
    uri: str | None = Field(default=None, max_length=2048)
    """Where a person can open the document, when the source has such a place."""


class SearchResults(BaseModel):
    """The reply of a knowledge source's search tool. A wire format: it carries content and
    is never stored."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    format: Literal["stateway.knowledge.v1"] = "stateway.knowledge.v1"
    results: tuple[Passage, ...] = Field(default=(), max_length=50)
