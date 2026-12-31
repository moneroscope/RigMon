"""Static checks on handler call sites.

Real failure: a bulk edit converted `query.edit_message_text(...)` calls to
`guards.edit(...)` but left `parse_mode="HTML"` behind on the ones whose text
spanned several lines. The whole suite passed; `/updater` crashed with
`TypeError: edit() got an unexpected keyword argument 'parse_mode'` the moment
a button was pressed.

Unit tests cannot see that, because nothing imports a handler's *body*. These
parse the source instead and validate every call against the real signature.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

from rigmon.bot import guards

HANDLERS_DIR = Path(__file__).resolve().parent.parent / "rigmon" / "bot" / "handlers"

CHECKED_FUNCTIONS = {
    "send": guards.send,
    "reply": guards.reply,
    "edit": guards.edit,
    "notify": guards.notify,
}


def _handler_files() -> list[Path]:
    return sorted(HANDLERS_DIR.glob("*.py"))


def _guards_calls(tree: ast.AST):
    """Yield (function_name, call_node) for every guards.X(...) call."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id == "guards"
        ):
            yield func.attr, node


@pytest.mark.parametrize("path", _handler_files(), ids=lambda p: p.name)
def test_guards_calls_use_valid_keywords(path):
    """Every keyword passed must exist in the target's signature."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    problems = []

    for name, call in _guards_calls(tree):
        target = CHECKED_FUNCTIONS.get(name)
        if target is None:
            continue
        allowed = set(inspect.signature(target).parameters)
        for keyword in call.keywords:
            if keyword.arg is None:  # **kwargs splat
                continue
            if keyword.arg not in allowed:
                problems.append(
                    f"{path.name}:{call.lineno} guards.{name}(... {keyword.arg}=...) "
                    f"- valid: {sorted(allowed)}"
                )

    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("path", _handler_files(), ids=lambda p: p.name)
def test_guards_calls_pass_enough_positional_arguments(path):
    """guards.edit needs query and context; guards.send needs update and context."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    minimums = {"send": 3, "reply": 3, "edit": 3, "notify": 3}
    problems = []

    for name, call in _guards_calls(tree):
        needed = minimums.get(name)
        if needed is None:
            continue
        supplied = len(call.args) + len(
            [k for k in call.keywords if k.arg in {"message", "update", "context", "query"}]
        )
        if supplied < needed:
            problems.append(f"{path.name}:{call.lineno} guards.{name} has {supplied} args")

    assert not problems, "\n".join(problems)


def test_every_handler_module_parses():
    for path in _handler_files():
        ast.parse(path.read_text(encoding="utf-8"))


def test_parse_mode_is_accepted_and_ignored():
    """Defence in depth: a stray parse_mode must never crash a handler."""
    for target in (guards.reply, guards.edit):
        assert "parse_mode" in inspect.signature(target).parameters


def test_callback_handlers_answer_the_query_first():
    """An unanswered callback leaves a spinner on the button in Telegram."""
    problems = []
    for path in _handler_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.AsyncFunctionDef):
                continue
            if not node.name.startswith("on_") or "callback" not in node.name:
                continue
            source = ast.dump(node)
            if "attr='acknowledge'" not in source:
                problems.append(f"{path.name}: {node.name} never calls guards.acknowledge()")
            if "attr='answer'" in source:
                problems.append(f"{path.name}: {node.name} calls query.answer(), which can raise")
    assert not problems, "\n".join(problems)
