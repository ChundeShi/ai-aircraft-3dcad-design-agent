"""Mass-budget gate (PENTACRAFT P0, patch 2 of 4).

Evaluates a ModelManifest/v2 declared_mass block against a programme budget
file. Run standalone with FreeCADCmd after extract_model_manifest.py:

    freecadcmd mass_budget_gate.py MANIFEST_JSON BUDGET_JSON OUTPUT_JSON

Budget file schema (MassBudget/v1):
{
  "schema_version": "MassBudget/v1",
  "basis": "sizing-registry@<sha or ref>",
  "limits_g": {"overall": 116000, "components": {"DW-104-spar": 2785, ...}},
  "tolerance_g": 1.0
}

Gate semantics (fail-closed):
- overall declared mass > overall limit            -> FAIL
- a component whose source_id maps to a budget key
  exceeds its per-component limit                  -> FAIL
- any component lacks a material assignment        -> FAIL (unassigned is a
  question, not a pass; the gate refuses to certify what it cannot weigh)

The gate reads JSON only; it never edits a model or a budget.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


_PREFIX = "MECHANICAL_DESIGN_MASS_BUDGET_V1 "


def evaluate(manifest, budget):
    declared = manifest.get("declared_mass") or {}
    if not declared or declared.get("declared_g") is None:
        return {"status": "FAIL", "reason": "manifest carries no declared_mass block"}
    limits = budget.get("limits_g") or {}
    overall_limit = limits.get("overall")
    if overall_limit is None:
        return {"status": "FAIL", "reason": "budget has no overall limit"}

    components = declared.get("declared_g_components") or {}
    per_component_limits = limits.get("components") or {}
    findings = []

    total = float(declared["declared_g"])
    if total > float(overall_limit):
        findings.append(
            f"overall declared {total:.3f} g exceeds limit {float(overall_limit):.3f} g"
        )

    tolerance = float(budget.get("tolerance_g", 1.0))
    for source_id, limit_g in per_component_limits.items():
        actual = components.get(source_id)
        if actual is None:
            findings.append(f"budgeted component {source_id} missing from manifest")
        elif float(actual) > float(limit_g) + tolerance:
            findings.append(
                f"{source_id} declared {actual:.3f} g exceeds limit {float(limit_g):.3f} g"
            )

    unassigned = declared.get("unassigned_source_ids") or []
    if unassigned:
        findings.append(
            f"{len(unassigned)} component(s) unassigned material: {', '.join(unassigned[:8])}"
            + (" ..." if len(unassigned) > 8 else "")
        )

    result = {
        "schema_version": "MassBudgetResult/v1",
        "status": "PASS" if not findings else "FAIL",
        "declared_g": total,
        "overall_limit_g": float(overall_limit),
        "margin_g": round(float(overall_limit) - total, 6),
        "components_with_mass": declared.get("components_with_mass", 0),
        "unassigned_count": declared.get("unassigned_count", 0),
        "budget_basis": budget.get("basis"),
        "findings": findings,
    }
    return result


def main(argv):
    if len(argv) < 3:
        raise SystemExit("usage: mass_budget_gate.py MANIFEST_JSON BUDGET_JSON [OUTPUT_JSON]")
    manifest = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    budget = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    result = evaluate(manifest, budget)
    payload = dict(result)
    payload["manifest_sha_source"] = (manifest.get("source") or {}).get("sha256")
    line = _PREFIX + json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    print(line)
    if len(argv) >= 3:
        out = Path(argv[2])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
