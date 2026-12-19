from typing import Literal

from pydantic import BaseModel, EmailStr, Field

from src.schemas.common import Password

Role = Literal["USER", "MODERATOR", "ADMIN"]


class Email(BaseModel):
    email: EmailStr


class Register(Email):
    password: Password


class Login(Email):
    password: str = Field(max_length=128)


class Token(BaseModel):
    token: str = Field(min_length=1, max_length=4096)


class Reset(Token):
    password: Password


class Change(BaseModel):
    old_password: str = Field(max_length=128)
    password: Password




class UserUpdate(BaseModel):
    group: Role | None = None
    is_active: bool | None = None
