"""Each write of the client compares the answer with the values that it sent.

Ruff's SLF001 keeps the tools out of the private request methods, so a check of
the client covers every tool that writes.
"""

import ast
from pathlib import Path

import pytest

CLIENT = Path(__file__).resolve().parents[2] / "src" / "client.py"

NOT_COMPARED = {
    "_request": "it gives the answer to the method that compares it",
    "_upload_request": "it gives the answer to the method that compares it",
    "add_watcher": "the answer is the user, not the list of watchers",
    "create_file_links": "OpenProject refuses it: the file data is not in originData",
    "execute_custom_action": "it sends no value; the action decides what changes",
    "mark_all_notifications_read": "the answer has no body",
    "mark_notification_read": "the answer has no body",
}


def _argument(call: ast.Call, position: int, name: str) -> ast.expr | None:
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    return call.args[position] if len(call.args) > position else None


def _literal_end(node: ast.expr | None) -> str:
    """Return a string literal, or the literal text at the end of an f-string."""
    if isinstance(node, ast.JoinedStr) and node.values:
        node = node.values[-1]
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return ""


def _is_write(node: ast.AST) -> bool:
    """Tell whether a call sends values; a form request stores nothing."""
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
        return False
    if node.func.attr in ("_request", "_send"):
        method = _literal_end(_argument(node, 0, "method"))
        endpoint = _literal_end(_argument(node, 1, "endpoint"))
        return method not in ("GET", "DELETE") and not endpoint.endswith("/form")
    return node.func.attr == "_upload_request"


def _is_comparison_of(answer: str | None, node: ast.AST, write: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_verify_stored"
        and bool(node.args)
        and any(
            isinstance(part, ast.Name) and part.id == answer
            for part in ast.walk(node.args[0])
        )
        and node.lineno > write.lineno
    )


def _answer_names(nodes: list[ast.AST]) -> dict[ast.AST, str]:
    """Return the name that each awaited call is assigned to."""
    names = {}
    for node in nodes:
        if not isinstance(node, ast.Assign | ast.AnnAssign | ast.NamedExpr):
            continue
        target = node.targets[0] if isinstance(node, ast.Assign) else node.target
        if isinstance(node.value, ast.Await) and isinstance(target, ast.Name):
            names[node.value.value] = target.id
    return names


def writes_not_compared(source: str) -> dict[str, int]:
    """Return the line of each write without a comparison, by function name."""
    is_write_found = False
    not_compared = {}
    for function in ast.walk(ast.parse(source)):
        if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        nodes = list(ast.walk(function))
        answers = _answer_names(nodes)
        for write in filter(_is_write, nodes):
            is_write_found = True
            answer = answers.get(write)
            if not any(_is_comparison_of(answer, node, write) for node in nodes):
                not_compared[function.name] = write.lineno
    assert is_write_found, (
        "No write found. If the request methods of the client have new names, "
        "change _is_write in this test."
    )
    return not_compared


def test_each_write_compares_the_answer_or_has_a_reason():
    not_compared = writes_not_compared(CLIENT.read_text(encoding="utf-8"))

    missing = [
        f"src/client.py:{line} {name}"
        for name, line in not_compared.items()
        if name not in NOT_COMPARED
    ]
    assert not missing, (
        "These writes report success also when OpenProject did not store the "
        "values. Assign the answer to a name and call "
        "_verify_stored(answer, payload, resource, outcome) before you return it. "
        "Only if the answer cannot show the stored values, add the method to "
        f"NOT_COMPARED in {Path(__file__).name} with the reason:\n" + "\n".join(missing)
    )

    unneeded = sorted(NOT_COMPARED.keys() - not_compared.keys())
    assert not unneeded, (
        "These methods compare the answer now, or do not write. Remove them from "
        f"NOT_COMPARED in {Path(__file__).name}: {', '.join(unneeded)}"
    )


def _method(body: str) -> str:
    lines = "\n".join(f"    {line}" for line in body.splitlines())
    return f"async def save(self, payload, method):\n{lines}\n"


@pytest.mark.parametrize(
    "body",
    [
        'return await self._request("POST", "/items", payload)',
        'await self._request("PATCH", f"/items/{payload}", payload)',
        'result = await self._request("PUT", "/items", payload)\nreturn result',
        'return await self._request(method="POST", endpoint="/items", data=payload)',
        'return await self._request(method, "/items", payload)',
        'return await self._request("POST", f"/forms/{payload}", payload)',
        'return await self._upload_request("/items", payload, "a", "b")',
        'return await self._send("POST", "/items", payload)',
        'result = await self._request("POST", "/items", payload)\n'
        '_verify_stored(payload, payload, "Item", "created")',
        'result = {}\n_verify_stored(result, payload, "Item", "created")\n'
        'result = await self._request("POST", "/items", payload)',
        'first = await self._request("POST", "/items", payload)\n'
        'second = await self._request("POST", "/items", payload)\n'
        '_verify_stored(second, payload, "Item", "created")',
        'result: dict = await self._request("POST", "/items", payload)\nreturn result',
        'if result := await self._request("POST", "/items", payload):\n    return result',
    ],
)
def test_write_without_a_comparison_is_found(body):
    assert writes_not_compared(_method(body)).keys() == {"save"}


@pytest.mark.parametrize(
    "body",
    [
        'return await self._request("GET", "/items")',
        'await self._request("DELETE", "/items/1")',
        'form = await self._request("POST", "/items/form", payload)',
        'form = await self._request("POST", f"/items/{payload}/form", payload)',
    ],
)
def test_call_that_stores_no_value_needs_no_comparison(body):
    compared = (
        'result = await self._request("POST", "/items", payload)\n'
        '_verify_stored(result, payload, "Item", "created")\n'
    )
    assert writes_not_compared(_method(compared + body)) == {}


@pytest.mark.parametrize(
    "body",
    [
        'result = await self._request("POST", "/items", payload)\n'
        '_verify_stored(result, payload, "Item", "created")',
        'result: dict = await self._request("POST", "/items", payload)\n'
        '_verify_stored(result, payload, "Item", "created")',
        'if result := await self._request("POST", "/items", payload):\n'
        '    _verify_stored(result, payload, "Item", "created")',
        'result = await self._request("POST", "/items", payload)\n'
        '_verify_stored(_seen_from(1, result), payload, "Item", "created")',
    ],
)
def test_write_with_a_comparison_of_its_answer_is_accepted(body):
    assert writes_not_compared(_method(body)) == {}


@pytest.mark.parametrize("source", ["", 'async def save(self):\n    return "POST"\n'])
def test_source_without_a_write_is_an_error(source):
    with pytest.raises(AssertionError, match="No write found"):
        writes_not_compared(source)
