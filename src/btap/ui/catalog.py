"""Read the committed, SDK-generated OpenStudio object catalog."""

from __future__ import annotations

import json
from functools import lru_cache
from importlib.resources import files
from typing import Any


class CatalogError(ValueError):
    """The committed or requested catalog entry is invalid."""


@lru_cache(maxsize=1)
def get_catalog() -> dict[str, Any]:
    path = files("btap.ui").joinpath("data/catalog.json")
    try:
        catalog = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CatalogError(f"Unable to load OpenStudio UI catalog: {exc}") from exc
    if catalog.get("schema_version") != 1 or not isinstance(catalog.get("objects"), dict):
        raise CatalogError("Unsupported or malformed OpenStudio UI catalog")
    overlay_path = files("btap.ui").joinpath("data/overlays.json")
    try:
        overlays = json.loads(overlay_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CatalogError(f"Unable to load OpenStudio UI overlays: {exc}") from exc
    for object_type, overlay in overlays.items():
        if object_type not in catalog["objects"]:
            raise CatalogError(f"Overlay refers to unknown object type: {object_type}")
        item = catalog["objects"][object_type]
        item["label"] = overlay.get("label", item["label"])
        item["description"] = overlay.get("description", "")
        sections = overlay.get("field_sections", {})
        field_names = {field["name"] for field in item["fields"]}
        field_names.update(
            field["name"] for field in item.get("extensible_group", [])
        )
        hinted_fields = (
            set(overlay.get("field_order", []))
            | set(sections)
            | set(overlay.get("widget_hints", {}))
        )
        unknown_fields = hinted_fields - field_names
        if unknown_fields:
            raise CatalogError(
                f"Overlay for {object_type} refers to unknown fields: "
                + ", ".join(sorted(unknown_fields))
            )
        for field in item["fields"]:
            field["section"] = sections.get(field["name"], "Properties")
        order = overlay.get("field_order", [])
        ranks = {name: index for index, name in enumerate(order)}
        item["fields"].sort(key=lambda field: (ranks.get(field["name"], len(ranks)), field["index"]))
        item["widget_hints"] = overlay.get("widget_hints", {})
    return catalog


def get_object_type(object_type: str) -> dict[str, Any]:
    """Return one catalog entry, raising rather than accepting unknown names."""
    if not isinstance(object_type, str):
        raise CatalogError("OpenStudio object type must be text")
    try:
        return get_catalog()["objects"][object_type]
    except KeyError as exc:
        raise CatalogError(f"Unknown OpenStudio object type: {object_type}") from exc


def search_object_types(query: str, *, limit: int = 20) -> list[dict[str, str]]:
    """Find catalog entries by their type name or display label."""
    if not isinstance(query, str):
        raise CatalogError("Object-type search query must be text")
    query = query.casefold().strip()
    matches = [
        {"type": object_type, "label": item["label"]}
        for object_type, item in get_catalog()["objects"].items()
        if not query
        or query in object_type.casefold()
        or query in item["label"].casefold()
    ]
    return matches[: max(0, min(limit, 100))]


@lru_cache(maxsize=1)
def get_ui_spec_schema() -> dict[str, Any]:
    path = files("btap.ui").joinpath("data/ui-spec.schema.json")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CatalogError(f"Unable to load UI-spec schema: {exc}") from exc


UI_LOCALES = ("en", "fr")


@lru_cache(maxsize=1)
def _translation_data() -> dict[str, Any]:
    path = files("btap.ui").joinpath("data/translations.json")
    try:
        translations = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CatalogError(f"Unable to load UI translations: {exc}") from exc
    if (
        not isinstance(translations, dict)
        or translations.get("locales") != list(UI_LOCALES)
        or not isinstance(translations.get("strings"), dict)
        or not isinstance(translations.get("catalog"), dict)
    ):
        raise CatalogError("Malformed UI translations")
    entries = list(translations["strings"].items())
    for group, values_by_term in translations["catalog"].items():
        if group not in {"labels", "sections"} or not isinstance(values_by_term, dict):
            raise CatalogError(f"Malformed catalog translation group: {group}")
        entries.extend(values_by_term.items())
    for key, values in entries:
        if (
            not isinstance(key, str)
            or not isinstance(values, dict)
            or set(values) != set(UI_LOCALES)
            or any(not isinstance(value, str) or not value for value in values.values())
        ):
            raise CatalogError(f"Malformed translation entry: {key}")
    return translations


def get_ui_translations(locale: str) -> dict[str, Any]:
    """Return the validated user-interface translation overlay for one locale."""
    if not isinstance(locale, str) or locale not in UI_LOCALES:
        raise CatalogError(f"Unsupported UI locale: {locale}")
    translations = _translation_data()
    return {
        "locale": locale,
        "english": {
            key: values["en"]
            for key, values in translations["strings"].items()
        },
        "strings": {
            key: values[locale]
            for key, values in translations["strings"].items()
        },
        "catalog": {
            group: {
                term: values[locale]
                for term, values in translations["catalog"][group].items()
            }
            for group in ("labels", "sections")
        },
    }
