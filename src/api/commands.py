"""Request models shared by asset and acquisition/data HTTP adapters."""

from pydantic import BaseModel, Field


class DatasetImportCommand(BaseModel):
    path: str = Field(min_length=1, max_length=4096)
