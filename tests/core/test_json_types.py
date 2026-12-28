# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Tests for the checks that give decoded JSON a type."""

import json

import pytest

from vauxhall.core.json_types import is_json_array, is_json_object


@pytest.mark.parametrize(
    ("text", "is_object", "is_array"),
    [
        ('{"a": 1}', True, False),
        ("{}", True, False),
        ("[1]", False, True),
        ("[]", False, True),
        ('"text"', False, False),
        ("1", False, False),
        ("null", False, False),
    ],
)
def test_json_types(text: str, is_object: bool, is_array: bool) -> None:  # noqa: FBT001
    """Each check accepts only its own JSON type, also when it is empty."""
    value = json.loads(text)

    assert is_json_object(value) is is_object
    assert is_json_array(value) is is_array
