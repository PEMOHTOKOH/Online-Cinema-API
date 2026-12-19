from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from src.schemas.common import Text


class Profile(BaseModel):
    first_name: Text | None = None
    last_name: Text | None = None
    gender: Literal["MAN", "WOMAN"] | None = None
    date_of_birth: date | None = None
    info: str | None = Field(None, max_length=2000)
