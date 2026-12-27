# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Tests for source conventions that Ruff and Pyright don't check."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# It names diavlos types, but must import where diavlos isn't installed.
LAZY_IMPORTERS = {"vauxhall/dashboard/terminals.py"}


def _uses_type_checking(tree: ast.AST) -> bool:
    """Return whether code names ``typing.TYPE_CHECKING``, imported either way."""
    return any(
        (
            isinstance(node, ast.ImportFrom)
            and node.module == "typing"
            and any(alias.name == "TYPE_CHECKING" for alias in node.names)
        )
        or (isinstance(node, ast.Attribute) and node.attr == "TYPE_CHECKING")
        for node in ast.walk(tree)
    )


def test_annotations_are_imported_normally() -> None:
    """Only a module that must import without a dependency hides an import."""
    users = {
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "vauxhall").rglob("*.py")
        if _uses_type_checking(ast.parse(path.read_text(encoding="utf-8")))
    }

    assert users == LAZY_IMPORTERS


def test_type_checking_detection() -> None:
    """The check sees both ways to import the constant."""
    assert _uses_type_checking(ast.parse("from typing import TYPE_CHECKING"))
    assert _uses_type_checking(ast.parse("import typing\ntyping.TYPE_CHECKING"))
    assert not _uses_type_checking(ast.parse("from typing import Any"))
