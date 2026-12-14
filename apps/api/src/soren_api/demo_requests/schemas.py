"""Public demo request payload and response."""

import re
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

System = Literal["sap", "salesforce", "google-cloud", "other"]
EMAIL = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
# The privacy policy version shown on the landing when the form is submitted.
CONSENT_VERSION = "2026-12-14"


class DemoRequestIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: Annotated[str, Field(min_length=1, max_length=200)]
    email: Annotated[str, Field(min_length=3, max_length=254)]
    company: Annotated[str, Field(min_length=1, max_length=200)]
    role: Annotated[str, Field(min_length=1, max_length=200)]
    systems: Annotated[list[System], Field(min_length=1, max_length=4)]
    phone: Annotated[str | None, Field(max_length=50)] = None
    message: Annotated[str | None, Field(max_length=2000)] = None
    consent: Literal[True]
    website: Annotated[str | None, Field(max_length=200)] = None
    locale: Literal["pt-BR", "en"] = "pt-BR"

    @field_validator("name", "company", "role")
    @classmethod
    def text_not_blank(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("blank")
        return text

    @field_validator("email")
    @classmethod
    def email_valid(cls, value: str) -> str:
        text = value.strip().lower()
        if not EMAIL.fullmatch(text):
            raise ValueError("invalid email")
        return text

    @field_validator("systems")
    @classmethod
    def systems_unique(cls, value: list[System]) -> list[System]:
        if len(set(value)) != len(value):
            raise ValueError("duplicate system")
        return value

    @field_validator("phone", "message", "website")
    @classmethod
    def optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        return text or None


class DemoRequestAccepted(BaseModel):
    id: UUID
