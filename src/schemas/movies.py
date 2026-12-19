from decimal import Decimal
from typing import Annotated, Literal

from fastapi import Query
from pydantic import BaseModel, Field, StringConstraints

from src.schemas.common import Text

Reference = Literal["genres", "stars", "directors", "certifications"]


class Movie(BaseModel):
    name: Text
    year: int = Field(ge=1888, le=2200)
    time: int = Field(gt=0)
    imdb: float = Field(ge=0, le=10)
    votes: int = Field(ge=0)
    meta_score: float | None = Field(None, ge=0, le=100)
    gross: float | None = Field(None, ge=0)
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=10000)]
    price: Decimal = Field(ge=0, max_digits=10, decimal_places=2)
    certification_id: int = Field(gt=0)
    genre_ids: set[int] = Field(default_factory=set, max_length=100)
    star_ids: set[int] = Field(default_factory=set, max_length=100)
    director_ids: set[int] = Field(default_factory=set, max_length=100)
    available: bool = True


class Filters(BaseModel):
    q: str | None = Field(None, max_length=255)
    year: int | None = None
    min_imdb: float | None = Field(None, ge=0, le=10)
    genre_id: int | None = Field(None, gt=0)
    sort: Literal["price", "year", "popularity", "imdb", "name"] = "name"
    descending: bool = False
    page: int = Field(1, ge=1, le=1000000)
    page_size: int = Field(20, ge=1, le=100)


class ReferenceBody(BaseModel):
    name: Text


class Reaction(BaseModel):
    value: Literal[-1, 1] | None


class Rating(BaseModel):
    value: int | None = Field(ge=1, le=10)


class Comment(BaseModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    parent_id: int | None = None


FilterQuery = Annotated[Filters, Query()]
