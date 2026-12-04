"""Clash-matrix gate (PENTACRAFT P1, patch 3 of 4).

Evaluates a ModelManifest/v2 clash_matrix block against an intended-contact
contract. Run standalone after extract_model_manifest.py:

    freecadcmd clash_matrix_gate.py MANIFEST_JSON CONTRACT_JSON OUTPUT_JSON

Contract file schema (ClashContract/v1):
{
  "schema_version": "ClashContract/v1",
  "basis_sha256": "<sha256 of the FCStd the contract was written against>",
  "interference_allowances": [
    {"pair": ["PART_A", "PART_B"], "reference": "DEC-0xx", "max_volume_mm3": 123.4}
  ],
  "contact_allowances": [
    {"pair": ["PART_A", "PART_C"], "reference": "AN-0yy"}
  ]
}

Gate semantics (fail-closed):
- any interference pair with no interference allowance        -> FAIL
  (undeclared clash is a question, not a pass)
- interference volume above the declared max_volume_mm3      -> FAIL
- any contact pair with no contact/interference allowance    -> FAIL
  (every intended interface must cite a DEC/AN reference)
- any contract entry whose pair is absent from the matrix    -> FAIL
  (stale contract: the parts no longer exist or no longer touch)
- matrix truncated, unresolved pairs present, or the manifest
  source sha256 differs from basis_sha256                    -> FAIL
  (unknown coverage or wrong model cannot pass)

The gate reads JSON only; it never edits a model or a contract.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


_PREFIX = "MECHANICAL_DESIGN_CLASH_GATE_V1 "


def _pair_key(a, b):
    return tuple(sorted((a, b)))


def evaluate(manifest, contract):
    matrix = manifest.get("clash_matrix")
    if not matrix or "pairs" not in matrix:
        return {
            "schema_version": "ClashGateResult/v1",
            "status": "FAIL",
            "reason": "manifest carries no clash_matrix block (extractor too old?)",
            "findings": [],
        }
    findings = []
    source_sha = (manifest.get("source") or {}).get("sha256")
    basis_sha = contract.get("basis_sha256")
    if not basis_sha:
        findings.append("contract has no basis_sha256")
    elif basis_sha != source_sha:
        findings.append(
            f"contract basis {basis_sha[:12]}... does not match manifest source {str(source_sha)[:12]}..."
        )
    if contract.get("schema_version") != "ClashContract/v1":
        findings.append(f"contract schema_version {contract.get('schema_version')!r} is not ClashContract/v1")
    if matrix.get("truncated"):
        findings.append(
            f"clash matrix truncated at {matrix.get('maximum_clash_matrix_pairs')} in-scope pairs"
        )
    unresolved = [pair for pair in matrix.get("pairs", []) if not pair.get("exact")]
    if unresolved:
        names = ", ".join(
            f"{pair['subject_source_id']}/{pair['object_source_id']}" for pair in unresolved[:8]
        )
        findings.append(
            f"{len(unresolved)} pair(s) not exactly resolved: {names}"
            + (" ..." if len(unresolved) > 8 else "")
        )

    interference_allowance = {}
    for entry in contract.get("interference_allowances") or []:
        key = _pair_key(entry["pair"][0], entry["pair"][1])
        interference_allowance[key] = entry
    contact_allowance = {}
    for entry in contract.get("contact_allowances") or []:
        key = _pair_key(entry["pair"][0], entry["pair"][1])
        contact_allowance[key] = entry

    covered = set(interference_allowance) | set(contact_allowance)
    for pair in matrix.get("pairs", []):
        key = _pair_key(pair["subject_source_id"], pair["object_source_id"])
        if pair.get("status") == "interference":
            allowance = interference_allowance.get(key)
            volume = pair.get("interference_volume_mm3") or 0.0
            if allowance is None:
                findings.append(
                    f"undeclared interference {key[0]}/{key[1]}: {volume:.3f} mm3"
                )
            else:
                max_volume = allowance.get("max_volume_mm3")
                if max_volume is None:
                    findings.append(
                        f"interference allowance for {key[0]}/{key[1]} has no max_volume_mm3"
                    )
                elif volume > float(max_volume):
                    findings.append(
                        f"interference {key[0]}/{key[1]} {volume:.3f} mm3 exceeds allowed "
                        f"{float(max_volume):.3f} mm3 ({allowance.get('reference')})"
                    )
        elif pair.get("status") == "contact":
            if key not in covered:
                findings.append(
                    f"undeclared contact {key[0]}/{key[1]} at "
                    f"{pair.get('minimum_distance_mm'):.6f} mm"
                )

    matrix_pairs = {
        _pair_key(pair["subject_source_id"], pair["object_source_id"])
        for pair in matrix.get("pairs", [])
    }
    out_of_scope = []
    for key in sorted(covered):
        if key not in matrix_pairs:
            out_of_scope.append(f"{key[0]}/{key[1]}")
    if out_of_scope:
        findings.append(
            f"{len(out_of_scope)} contract pair(s) absent from clash matrix (stale or non-touching): "
            + ", ".join(out_of_scope[:8])
            + (" ..." if len(out_of_scope) > 8 else "")
        )

    stats = {
        "pairs_total": matrix.get("pairs_total"),
        "pairs_in_scope": matrix.get("pairs_in_scope"),
        "pairs_out_of_scope": matrix.get("pairs_out_of_scope"),
        "interference_count": len(matrix.get("interference_pairs") or []),
        "contact_count": len(matrix.get("contact_pairs") or []),
    }
    result = {
        "schema_version": "ClashGateResult/v1",
        "status": "PASS" if not findings else "FAIL",
        "stats": stats,
        "contract_basis_sha256": basis_sha,
        "manifest_sha_source": source_sha,
        "findings": findings,
    }
    return result


def main(argv):
    if len(argv) < 3:
        raise SystemExit("usage: clash_matrix_gate.py MANIFEST_JSON CONTRACT_JSON [OUTPUT_JSON]")
    manifest = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    contract = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    result = evaluate(manifest, contract)
    line = _PREFIX + json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    print(line)
    if len(argv) >= 3:
        out = Path(argv[2])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
