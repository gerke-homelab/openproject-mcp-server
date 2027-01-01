"""Shared base class for tool input models."""

from pydantic import BaseModel, ConfigDict


class ToolInput(BaseModel):
    """Base for every tool input model; rejects keys that the model lacks."""

    model_config = ConfigDict(extra="forbid")
