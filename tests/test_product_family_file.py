from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from mechanical_design_agent.product_family_file import (
    ProductFamilyError,
    list_bundled_families,
    load_bundled_family,
    load_family,
)


VALID_FAMILY = {
    "schema_version": "ProductFamilyFile/v1",
    "family_id": "test_family",
    "identity": {"programme": "test"},
    "materials": [{"key": "6061T6", "density_g_mm3": 0.0027, "source": "ASM"}],
    "parts": [{"part_id": "P1", "mass_budget_ref": "sizing_registry:x"}],
    "interface_contracts": [{"pair": ["P1", "P2"], "reference": "DEC-000"}],
    "known_answer_cases": [{"case_id": "c1", "reference": "JOURNAL x"}],
}


def _write(document: dict, suffix: str = ".json") -> Path:
    handle = tempfile.NamedTemporaryFile("w", suffix=suffix, delete=False, encoding="utf-8")
    json.dump(document, handle)
    handle.close()
    return Path(handle.name)


class ProductFamilyFileTests(unittest.TestCase):
    def test_valid_family_loads_frozen(self) -> None:
        path = _write(VALID_FAMILY)
        family = load_family(path)
        self.assertEqual(family["family_id"], "test_family")
        with self.assertRaises(TypeError):
            family["materials"][0]["key"] = "mutated"  # type: ignore[index]

    def test_missing_section_fails_closed(self) -> None:
        document = {k: v for k, v in VALID_FAMILY.items() if k != "materials"}
        path = _write(document)
        with self.assertRaisesRegex(ProductFamilyError, "materials"):
            load_family(path)

    def test_missing_item_key_fails_closed(self) -> None:
        document = json.loads(json.dumps(VALID_FAMILY))
        del document["materials"][0]["source"]
        path = _write(document)
        with self.assertRaisesRegex(ProductFamilyError, "source"):
            load_family(path)

    def test_wrong_schema_fails_closed(self) -> None:
        document = dict(VALID_FAMILY, schema_version="ProductFamilyFile/v9")
        path = _write(document)
        with self.assertRaisesRegex(ProductFamilyError, "schema_version"):
            load_family(path)

    def test_invalid_json_fails_closed(self) -> None:
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        handle.write("{not json")
        handle.close()
        with self.assertRaisesRegex(ProductFamilyError, "invalid JSON"):
            load_family(Path(handle.name))

    def test_missing_file_fails_closed(self) -> None:
        with self.assertRaisesRegex(ProductFamilyError, "not found"):
            load_family(Path("/nonexistent/family.json"))

    def test_unknown_bundled_family_fails_closed(self) -> None:
        with self.assertRaisesRegex(ProductFamilyError, "not packaged"):
            load_bundled_family("no-such-family")

    def test_pentacraft_family_is_bundled_and_loads(self) -> None:
        self.assertIn("pentacraft", list_bundled_families())
        family = load_bundled_family("pentacraft")
        self.assertEqual(family["family_id"], "pentacraft")
        material_keys = {item["key"] for item in family["materials"]}
        self.assertEqual(material_keys, {"6061T6", "4130", "7075T6", "TI6AL4V", "CFRP"})
        for part in family["parts"]:
            self.assertTrue(str(part["mass_budget_ref"]).startswith("sizing_registry"))
        for contract in family["interface_contracts"]:
            self.assertTrue(str(contract["reference"]).startswith(("DEC-", "AN-", "MECH-")))


if __name__ == "__main__":
    unittest.main()
