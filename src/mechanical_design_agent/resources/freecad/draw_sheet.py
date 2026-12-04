"""TechDraw drawing-sheet evidence lane (PENTACRAFT P2, patch 5 of 5).

Generates a native TechDraw page — orthographic views, dimension objects
live-linked to view geometry, annotations, balloons — from a validated
FCStd, and writes a DrawingEvidence/v1 JSON record bound to the model
SHA-256. This replaces hand-composed SVG sheets: every dimension on the
page is a TechDraw::DrawViewDimension whose value is measured from the
geometry (getRawValue), not static text.

Run standalone after validate_model.py. freecadcmd treats every command-line
token as a file to process, so — following the upstream single-argument
convention — the CLI takes ONE job file:

    freecadcmd draw_sheet.py JOB_JSON

where job JSON (DrawingJob/v1) bundles source, spec, output, evidence:
{"source": "...FCStd", "spec": {DrawingSpec/v1 ...}, "output": "...FCStd",
 "evidence": "...json"}

Spec schema (DrawingSpec/v1):
{
  "schema_version": "DrawingSpec/v1",
  "sheet_id": "DW106-G01",
  "basis_sha256": "<sha256 of the source FCStd>",
  "template": "A4_Landscape_blank",           // optional, ISO template stem
  "views": [
    {"view_id": "TOP", "parts": ["PART_A"], "direction": [0, 0, 1],
     "x_direction": [1, 0, 0], "scale": 1.0}
  ],
  "dimensions": [
    {"dim_id": "SPAN", "view": "TOP", "type": "Distance",
     "references": ["Edge2"]}                  // 0-based view geometry names
  ],
  "annotations": [{"text": "NOTE", "x": 100, "y": 250}],
  "balloons": [{"view": "TOP", "text": "1", "x": 40, "y": 220}]
}

Fail-closed semantics:
- source FCStd must hash to basis_sha256, and must be byte-identical after
  generation (the source is opened read-only; the sheet is saveAs'd to a new
  file — writing over the source is refused);
- every view must resolve to existing Part features; every dimension must
  resolve, and getRawValue() must return a finite number — an unmeasurable
  dimension fails the sheet (no static-text substitutions);
- a sheet with no views or no measuring dimensions is not evidence: FAIL.
"""

from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path

import FreeCAD as App
import Part  # noqa: F401  (required so Part::Feature shapes load on open)

_PREFIX = "MECHANICAL_DESIGN_DRAWING_EVIDENCE_V1 "
DEFAULT_TEMPLATE = "A4_Landscape_blank"
_DIMENSION_TYPES = {
    "Distance",
    "DistanceX",
    "DistanceY",
    "Radius",
    "Diameter",
    "Angle",
}
_VECTOR_KEYS = {
    "direction": App.Vector(0, 0, 1),
    "x_direction": App.Vector(1, 0, 0),
}


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_template(spec):
    stem = spec.get("template", DEFAULT_TEMPLATE)
    if "/" in str(stem):
        candidate = Path(stem)
    else:
        candidate = Path(App.getResourceDir()) / "Mod/TechDraw/Templates/ISO" / f"{stem}.svg"
    if not candidate.is_file():
        raise RuntimeError(f"template {stem!r} not found at {candidate}")
    return candidate


def _vector(spec, key):
    raw = spec.get(key) or list(_VECTOR_KEYS[key])
    if len(raw) != 3:
        raise RuntimeError(f"view {spec.get('view_id')!r}: {key} must have 3 components")
    vec = App.Vector(float(raw[0]), float(raw[1]), float(raw[2]))
    if vec.Length < 1e-9:
        raise RuntimeError(f"view {spec.get('view_id')!r}: {key} must be non-zero")
    return vec


def _validate_spec(spec):
    if spec.get("schema_version") != "DrawingSpec/v1":
        raise RuntimeError(f"spec schema_version {spec.get('schema_version')!r} is not DrawingSpec/v1")
    if not str(spec.get("sheet_id", "")).strip():
        raise RuntimeError("spec has no sheet_id")
    if not spec.get("basis_sha256"):
        raise RuntimeError("spec has no basis_sha256")
    views = spec.get("views") or []
    dims = spec.get("dimensions") or []
    if not views:
        raise RuntimeError("spec has no views — a sheet without views is not evidence")
    if not dims:
        raise RuntimeError("spec has no dimensions — a sheet without measuring dimensions is not evidence")
    view_ids = set()
    for view in views:
        if "view_id" not in view or not view.get("parts"):
            raise RuntimeError(f"view entry missing view_id or parts: {view!r}")
        if view["view_id"] in view_ids:
            raise RuntimeError(f"duplicate view_id {view['view_id']!r}")
        view_ids.add(view["view_id"])
    for dim in dims:
        if dim.get("view") not in view_ids:
            raise RuntimeError(f"dimension {dim.get('dim_id')!r} references unknown view {dim.get('view')!r}")
        if dim.get("type") not in _DIMENSION_TYPES:
            raise RuntimeError(
                f"dimension {dim.get('dim_id')!r}: type {dim.get('type')!r} not in {sorted(_DIMENSION_TYPES)}"
            )
        if not dim.get("references"):
            raise RuntimeError(f"dimension {dim.get('dim_id')!r} has no references")


def _validate_reference(view, name, dim_id):
    """Fail-closed reference check: TechDraw silently accepts out-of-range
    geometry names and then measures 0.0 — which would be fake evidence.
    Every 'EdgeN' reference must resolve to real view geometry."""
    kind, _, index_text = name.partition("Edge")
    if kind != "" or not index_text.isdigit():
        raise RuntimeError(f"reference {name!r} is not an 'Edge<N>' geometry name")
    index = int(index_text)
    try:
        geometry = view.getEdgeByIndex(index)
    except Exception as exc:
        raise RuntimeError(f"reference {name!r} does not resolve in view geometry ({type(exc).__name__}: {exc})")
    if geometry is None:
        raise RuntimeError(f"reference {name!r} does not resolve in view geometry (no such edge)")


def generate(source_path, spec, output_path, evidence_path=None):
    _validate_spec(spec)
    source_path = Path(source_path)
    output_path = Path(output_path)
    if output_path.resolve() == source_path.resolve():
        raise RuntimeError("output must differ from source (source is read-only evidence)")
    before = _sha256(source_path)
    if before != spec["basis_sha256"]:
        raise RuntimeError(
            f"source {before[:12]}... does not match spec basis {spec['basis_sha256'][:12]}..."
        )

    doc = App.openDocument(str(source_path))
    findings = []

    template_path = _resolve_template(spec)
    page = doc.addObject("TechDraw::DrawPage", "Page")
    tmpl = doc.addObject("TechDraw::DrawSVGTemplate", "Template")
    tmpl.Template = str(template_path)
    page.Template = tmpl

    parts = {}
    view_records = []
    for view_spec in spec["views"]:
        sources = []
        for part_name in view_spec["parts"]:
            obj = doc.getObject(part_name)
            if obj is None or not hasattr(obj, "Shape"):
                findings.append(f"view {view_spec['view_id']!r}: part {part_name!r} not found in model")
                continue
            sources.append(obj)
        if not sources:
            continue
        parts[view_spec["view_id"]] = sources
        view = doc.addObject("TechDraw::DrawViewPart", f"View_{view_spec['view_id']}")
        page.addView(view)
        view.Source = sources
        view.Direction = _vector(view_spec, "direction")
        view.XDirection = _vector(view_spec, "x_direction")
        view.ScaleType = "Custom"
        view.Scale = float(view_spec.get("scale", 1.0))
        if view.Scale <= 0.0:
            findings.append(f"view {view_spec['view_id']!r}: non-positive scale {view.Scale}")
        view_records.append(
            {
                "view_id": view_spec["view_id"],
                "fcstd_object": view.Name,
                "parts": [obj.Name for obj in sources],
                "direction": [view.Direction.x, view.Direction.y, view.Direction.z],
                "x_direction": [view.XDirection.x, view.XDirection.y, view.XDirection.z],
                "scale": view.Scale,
            }
        )
    doc.recompute()

    dimension_records = []
    for dim_spec in spec["dimensions"]:
        view_record = next(
            (record for record in view_records if record["view_id"] == dim_spec["view"]), None
        )
        if view_record is None:
            findings.append(f"dimension {dim_spec['dim_id']!r}: its view produced no DrawViewPart")
            continue
        view = doc.getObject(view_record["fcstd_object"])
        try:
            for name in dim_spec["references"]:
                _validate_reference(view, name, dim_spec["dim_id"])
        except RuntimeError as exc:
            findings.append(f"dimension {dim_spec['dim_id']!r}: {exc}")
            dimension_records.append(
                {
                    "dim_id": dim_spec["dim_id"],
                    "fcstd_object": None,
                    "view": dim_spec["view"],
                    "type": dim_spec["type"],
                    "references": list(dim_spec["references"]),
                    "raw_value_mm": None,
                }
            )
            continue
        dim = doc.addObject("TechDraw::DrawViewDimension", f"Dim_{dim_spec['dim_id']}")
        page.addView(dim)
        dim.Type = dim_spec["type"]
        dim.References2D = [(view, name) for name in dim_spec["references"]]
        doc.recompute()
        raw = None
        try:
            raw = float(dim.getRawValue())
            if not math.isfinite(raw):
                raise RuntimeError(f"non-finite raw value {raw}")
        except Exception as exc:
            findings.append(
                f"dimension {dim_spec['dim_id']!r}: not measurable "
                f"({type(exc).__name__}: {exc})"
            )
            raw = None
        dimension_records.append(
            {
                "dim_id": dim_spec["dim_id"],
                "fcstd_object": dim.Name,
                "view": dim_spec["view"],
                "type": dim_spec["type"],
                "references": list(dim_spec["references"]),
                "raw_value_mm": raw,
            }
        )

    annotation_count = 0
    for ann_spec in spec.get("annotations") or []:
        ann = doc.addObject("TechDraw::DrawViewAnnotation", "Note")
        page.addView(ann)
        ann.Text = [str(ann_spec["text"])]
        ann.X = float(ann_spec.get("x", 100.0))
        ann.Y = float(ann_spec.get("y", 250.0))
        annotation_count += 1

    balloon_count = 0
    for balloon_spec in spec.get("balloons") or []:
        view_record = next(
            (record for record in view_records if record["view_id"] == balloon_spec["view"]), None
        )
        if view_record is None:
            findings.append(f"balloon {balloon_spec.get('text')!r}: unknown view {balloon_spec.get('view')!r}")
            continue
        view = doc.getObject(view_record["fcstd_object"])
        balloon = doc.addObject("TechDraw::DrawViewBalloon", "Balloon")
        page.addView(balloon)
        balloon.SourceView = view
        balloon.Text = str(balloon_spec["text"])
        balloon.X = float(balloon_spec.get("x", 40.0))
        balloon.Y = float(balloon_spec.get("y", 220.0))
        balloon_count += 1

    if not view_records:
        findings.append("no views were created — sheet is empty")
    measuring = [record for record in dimension_records if record["raw_value_mm"] is not None]
    if not measuring:
        findings.append("no dimension measured a value — sheet is not evidence")

    doc.saveAs(str(output_path))
    after = _sha256(source_path)
    if after != before:
        findings.append("SOURCE MUTATED during generation — evidence invalid")
    App.closeDocument(doc.Name)

    evidence = {
        "schema_version": "DrawingEvidence/v1",
        "status": "PASS" if not findings else "FAIL",
        "sheet_id": spec["sheet_id"],
        "template": str(template_path),
        "source_sha256": before,
        "output_sha256": _sha256(output_path),
        "output_path": str(output_path),
        "views": view_records,
        "dimensions": dimension_records,
        "annotation_count": annotation_count,
        "balloon_count": balloon_count,
        "findings": findings,
    }
    if evidence_path:
        Path(evidence_path).parent.mkdir(parents=True, exist_ok=True)
        Path(evidence_path).write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return evidence


def main(argv):
    if len(argv) != 1:
        raise SystemExit(
            "usage: draw_sheet.py JOB_JSON  (DrawingJob/v1: {source, spec, output, evidence}; "
            "freecadcmd takes exactly one file argument)"
        )
    job = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    spec = job["spec"]
    try:
        evidence = generate(
            job["source"], spec, job["output"], job.get("evidence")
        )
    except RuntimeError as exc:
        evidence = {
            "schema_version": "DrawingEvidence/v1",
            "status": "FAIL",
            "sheet_id": spec.get("sheet_id"),
            "findings": [str(exc)],
        }
        if job.get("evidence"):
            Path(job["evidence"]).parent.mkdir(parents=True, exist_ok=True)
            Path(job["evidence"]).write_text(
                json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
    print(_PREFIX + json.dumps(evidence, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    return 0 if evidence["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
