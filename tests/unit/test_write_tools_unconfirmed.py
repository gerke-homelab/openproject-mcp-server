"""Every write tool reports an unconfirmed write without calling it a failure."""

import importlib
import inspect
import pkgutil
from datetime import date
from types import UnionType
from typing import Literal, Union, get_args, get_origin
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import BaseModel
from tool_failure import failure

import src.server
import src.tools
from src.client import UnconfirmedWriteError
from src.tool_registry import _ALL_TOOLS

VALUES = {
    "container_type": "work_packages",
    "email": "a@example.com",
    "file_content_base64": "YQ==",
    "remind_at": "2027-02-09T09:00:00Z",
    "start_date": "2027-02-09",
    "due_date": "2027-02-10",
    "spent_on": "2027-02-09",
    "type": "follows",
    "status": None,
    "group_id": None,
    "parent_id": 2,
    "role_id": None,
    "sort_by": "id-asc",
}


def _sample(name, annotation):
    if name in VALUES:
        return VALUES[name]
    origin = get_origin(annotation)
    if origin in (Union, UnionType):
        return _sample(name, get_args(annotation)[0])
    if origin is Literal:
        return get_args(annotation)[0]
    if origin is list:
        return [_sample("", get_args(annotation)[0])]
    if origin is dict or annotation is dict:
        return {}
    if inspect.isclass(annotation) and issubclass(annotation, BaseModel):
        return annotation(
            **{
                key: _sample(key, field.annotation)
                for key, field in annotation.model_fields.items()
            }
        )
    return {
        int: 1,
        float: 1.0,
        bool: True,
        str: "sample-text",
        date: date(2027, 2, 9),
    }[annotation]


def _find_tool(name):
    for info in pkgutil.iter_modules(src.tools.__path__):
        module = importlib.import_module(f"src.tools.{info.name}")
        tool = getattr(module, name, None)
        if tool is not None and tool.__module__ == module.__name__:
            return module, tool
    raise LookupError(name)


WRITE_TOOLS = sorted(t.name for t in _ALL_TOOLS.values() if "write" in t.tags)


@pytest.mark.parametrize("name", WRITE_TOOLS)
async def test_unconfirmed_write_is_not_reported_as_failed(name):
    module, tool = _find_tool(name)
    arguments = {
        key: _sample(key, parameter.annotation)
        for key, parameter in inspect.signature(tool, eval_str=True).parameters.items()
    }
    error = UnconfirmedWriteError("Unknown result for /items/403 and /items/404")
    client = type(
        "Client",
        (),
        {
            "__getattr__": lambda self, _: AsyncMock(side_effect=error),
            "get_project": AsyncMock(return_value={"active": True}),
        },
    )()
    with patch.object(module, "get_client", return_value=client):
        text = await failure(tool(**arguments))
    assert str(error) in text
    assert "Tried to" in text
    assert "Failed to" not in text
