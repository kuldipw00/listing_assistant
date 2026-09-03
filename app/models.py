from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, HttpUrl, field_validator

SourceName = Literal["dar_global", "wasalt"]


class Listing(BaseModel):
    source: SourceName
    url: HttpUrl
    title: str = Field(min_length=2, max_length=300)
    description: str = Field(default="", max_length=8_000)
    location: str | None = Field(default=None, max_length=300)
    price: str | None = Field(default=None, max_length=100)
    bedrooms: str | None = Field(default=None, max_length=50)
    property_type: str | None = Field(default=None, max_length=100)
    image_url: str | None = Field(default=None, max_length=2_000)
    scraped_at: datetime | None = None


class ChatRequest(BaseModel):
    message: str = Field(min_length=2, max_length=1_500)
    source: Literal["all", "dar_global", "wasalt"] = "all"
    history: list["ConversationTurn"] = Field(default_factory=list, max_length=12)

    @field_validator("message")
    @classmethod
    def strip_message(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("message cannot be empty")
        return value


class ConversationTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=1_500)

    @field_validator("content")
    @classmethod
    def normalise_content(cls, value: str) -> str:
        return " ".join(value.split())


class QueryPlan(BaseModel):
    location: str | None = Field(default=None, max_length=100)
    property_type: str | None = Field(default=None, max_length=100)
    bedrooms: int | None = Field(default=None, ge=0, le=100)
    min_price: float | None = Field(default=None, ge=0)
    max_price: float | None = Field(default=None, ge=0)
    sort: Literal["relevance", "price_asc", "price_desc"] = "relevance"
    limit: int = Field(default=6, ge=1, le=10)


class Citation(BaseModel):
    title: str
    url: HttpUrl
    source: SourceName


class ChatResponse(BaseModel):
    answer: str
    citations: list[Citation]
    grounded: bool
