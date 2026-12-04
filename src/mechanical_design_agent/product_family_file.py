"""File-based product family configuration (PENTACRAFT P3, patch 4 of 4).

Loads a programme product family from a packaged JSON file under
``resources/config/product_families/<family_id>.json``. This is the
file-based alternative to the PostgreSQL Product Family Knowledge backend:
the agent can read programme constraints (materials, parts, interface
contracts, known-answer cases) without any database dependency.

Schema (ProductFamilyFile/v1), fail-closed on missing sections:
{
  "schema_version": "ProductFamilyFile/v1",
  "family_id": "pentacraft",
  "identity": {"programme": "...", "spec_refs": ["WC-SPEC-001"], ...},
  "materials": [{"key": "6061T6", "density_g_mm3": 0.0027, "source": "..."}],
  "parts": [{"part_id": "...", "description": "...", "mass_budget_ref": "registry:..."}],
  "interface_contracts": [{"pair": ["A", "B"], "reference": "DEC-0xx", ...}],
  "known_answer_cases": [{"case_id": "...", "reference": "...", "location": "..."}]
}

Discipline (PENTACRAFT.md): this module never asserts REGULATED/DERIVED
values — mass budgets live in the programme sizing registry and are cited
here by reference only. Adding a material key or interface contract entry
follows the primary engineer's registry/DEC path.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import MappingProxyType


FAMILY_SCHEMA = "ProductFamilyFile/v1"
_REQUIRED_TOP_KEYS = (
    "schema_version",
    "family_id",
    "identity",
    "materials",
    "parts",
    "interface_contracts",
    "known_answer_cases",
)
_REQUIRED_LIST_ITEM_KEYS = {
    "materials": ("key", "density_g_mm3", "source"),
    "parts": ("part_id", "mass_budget_ref"),
    "interface_contracts": ("pair", "reference"),
    "known_answer_cases": ("case_id", "reference"),
}


class ProductFamilyError(ValueError):
    """Raised when a family file is missing, malformed, or incomplete."""


def _freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({str(k): _freeze(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _validate(document, source):
    if not isinstance(document, dict):
        raise ProductFamilyError(f"{source}: family file must be a JSON object")
    missing = [key for key in _REQUIRED_TOP_KEYS if key not in document]
    if missing:
        raise ProductFamilyError(f"{source}: missing required sections: {', '.join(missing)}")
    if document["schema_version"] != FAMILY_SCHEMA:
        raise ProductFamilyError(
            f"{source}: schema_version {document['schema_version']!r} is not {FAMILY_SCHEMA}"
        )
    family_id = document["family_id"]
    if not isinstance(family_id, str) or not family_id.strip():
        raise ProductFamilyError(f"{source}: family_id must be a non-empty string")
    for section, required in _REQUIRED_LIST_ITEM_KEYS.items():
        value = document[section]
        if not isinstance(value, list):
            raise ProductFamilyError(f"{source}: section {section!r} must be a list")
        for index, item in enumerate(value):
            if not isinstance(item, dict):
                raise ProductFamilyError(f"{source}: {section}[{index}] must be an object")
            for key in required:
                if key not in item:
                    raise ProductFamilyError(
                        f"{source}: {section}[{index}] missing key {key!r}"
                    )
    if not isinstance(document["identity"], dict):
        raise ProductFamilyError(f"{source}: section 'identity' must be an object")
    if not isinstance(document["identity"].get("programme"), str):
        raise ProductFamilyError(f"{source}: identity.programme must be a string")
    return document


def load_family(path):
    """Load and validate a family file from an explicit path."""
    path = Path(path)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ProductFamilyError(f"{path}: family file not found") from exc
    except json.JSONDecodeError as exc:
        raise ProductFamilyError(f"{path}: invalid JSON: {exc}") from exc
    return _freeze(_validate(document, str(path)))


def bundled_families_root():
    from .package_resources import product_family_config_root

    return product_family_config_root()


def list_bundled_families():
    """Return family_ids available in the packaged config directory."""
    with bundled_families_root() as root:
        if not root.is_dir():
            return []
        return sorted(path.stem for path in root.glob("*.json"))


def load_bundled_family(family_id):
    """Load a packaged family by id (e.g. 'pentacraft'). Fail-closed."""
    if family_id not in list_bundled_families():
        raise ProductFamilyError(
            f"family {family_id!r} not packaged; available: {', '.join(list_bundled_families()) or 'none'}"
        )
    with bundled_families_root() as root:
        return load_family(root / f"{family_id}.json")
