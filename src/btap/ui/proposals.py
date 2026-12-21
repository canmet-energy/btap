"""Validation for declarative, user-confirmed model operation proposals."""

from __future__ import annotations

import json
from functools import lru_cache
from importlib.resources import files
from typing import Any


class OperationProposalError(ValueError):
    """A proposed operation is unsupported or invalid."""


OPERATIONS = {
    "build_hvac_template",
    "connect_plant_component",
    "edit_air_zone",
    "edit_air_supply",
    "disconnect_plant_component",
    "delete_hvac_component",
    "set_zone_priority",
    "unsupported",
}


@lru_cache(maxsize=1)
def get_operation_proposal_schema() -> dict:
    try:
        return json.loads(
            files("btap.ui").joinpath(
                "data/ui-operation-proposal.schema.json"
            ).read_text(encoding="utf-8")
        )
    except (OSError, json.JSONDecodeError) as exc:
        raise OperationProposalError(
            f"Unable to load operation proposal schema: {exc}"
        ) from exc


def validate_operation_proposal(proposal: Any, templates: list[dict]) -> dict:
    """Validate a proposal without accepting model handles or mutation payloads."""
    if not isinstance(proposal, dict):
        raise OperationProposalError("Operation proposal must be a JSON object")
    allowed = {"version", "operation", "title", "reason", "template_id"}
    unknown = proposal.keys() - allowed
    missing = {"version", "operation", "title", "reason"} - proposal.keys()
    if unknown:
        raise OperationProposalError(
            "Operation proposal contains unsupported keys: "
            + ", ".join(sorted(unknown))
        )
    if missing:
        raise OperationProposalError(
            "Operation proposal is missing keys: " + ", ".join(sorted(missing))
        )
    if isinstance(proposal["version"], bool) or proposal["version"] != 1:
        raise OperationProposalError("Operation proposal version must be 1")
    operation = proposal["operation"]
    if not isinstance(operation, str) or operation not in OPERATIONS:
        raise OperationProposalError("Operation proposal names an unsupported operation")
    _text(proposal["title"], "title", 120)
    _text(proposal["reason"], "reason", 400)

    if operation == "build_hvac_template":
        template_id = proposal.get("template_id")
        known_ids = {
            row.get("id") for row in templates if isinstance(row, dict)
        }
        if not isinstance(template_id, str) or template_id not in known_ids:
            raise OperationProposalError(
                "Operation proposal names a template outside the clean catalogue"
            )
    elif "template_id" in proposal:
        raise OperationProposalError(
            "Only a template-build proposal may include template_id"
        )
    return proposal


def _text(value: Any, name: str, max_length: int) -> None:
    if not isinstance(value, str) or not value.strip() or len(value) > max_length:
        raise OperationProposalError(
            f"Operation proposal {name} must be non-empty text of at most {max_length} characters"
        )
