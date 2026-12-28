# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Checks that give decoded JSON a type."""

from typing import Any, TypeGuard


def is_json_object(value: object) -> TypeGuard[dict[str, Any]]:
    """Return whether a decoded JSON value is an object.

    Args:
        value: The decoded value, whose keys are strings if it is an object.

    Returns:
        Whether the value is a dictionary.
    """
    return isinstance(value, dict)


def is_json_array(value: object) -> TypeGuard[list[Any]]:
    """Return whether a decoded JSON value is an array.

    Args:
        value: The decoded value.

    Returns:
        Whether the value is a list.
    """
    return isinstance(value, list)
