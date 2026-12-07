"""Helpers for keeping shared JSON caches immutable and caller data independent."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType


def freeze_json(value):
    """Recursively freeze JSON objects and arrays for process-wide caches."""
    if isinstance(value, Mapping):
        return MappingProxyType({key: freeze_json(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(freeze_json(item) for item in value)
    return value


def thaw_json(value):
    """Return mutable JSON-shaped copies of cached mappings and sequences."""
    if isinstance(value, Mapping):
        return {key: thaw_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [thaw_json(item) for item in value]
    return value
