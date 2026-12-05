"""P0-2/P1-2 wiring: programme gates in the design session (D1b/D2b/D3).

Scenarios:
  1 pass_both        budget+contract configured, gates PASS, confirm succeeds
  2 mass_fail        budget overall limit exceeded -> gate_rejected, confirm blocks
  3 clash_fail       undeclared interference -> gate_rejected, confirm blocks
  4 unconfigured     no gate inputs -> gate_not_configured, record OK, confirm blocks
  5 budget_drift     budget edited after recording -> confirm blocks on hash re-check
  6 stale_after_edit model edited after recording -> get() marks stale, confirm blocks
  7 manifest_mismatch extractor manifest pins a different hash -> record fails
"""
from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import zipfile

import pytest

from mechanical_design_agent.config import DesignSettings
from mechanical_design_agent.design_session import DesignSessionService
from mechanical_design_agent.hashing import file_sha256
from mechanical_design_agent.secure_fs import FileIdentity


def _fcstd(object_name: str | None = None) -> bytes:
    object_xml = (
        f'<Object type="Part::Feature" name="{object_name}"/>'
        if object_name
        else ""
    )
    output = BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "Document.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Document SchemaVersion="4">'
            f"<ObjectData>{object_xml}</ObjectData></Document>",
        )
    return output.getvalue()


def _manifest_for(source_sha256: str) -> dict[str, object]:
    return {
        "parser_version": "fixture",
        "source": {"sha256": source_sha256},
        "declared_mass": {
            "declared_g": 100.0,
            "declared_g_components": {"SPAR": 100.0},
            "unassigned_source_ids": [],
            "components_with_mass": 1,
            "unassigned_count": 0,
        },
        "clash_matrix": {
            "pairs_total": 1,
            "pairs_in_scope": 0,
            "pairs_out_of_scope": 1,
            "pairs_unresolved": 0,
            "truncated": False,
            "pairs": [],
            "interference_pairs": [],
            "contact_pairs": [],
        },
    }


class GateFixture:
    """Budget + contract files whose contract tracks the current model hash."""

    def __init__(self, tmp_path: Path):
        self.tmp_path = tmp_path
        self.budget_path = tmp_path / "budget.json"
        self.contract_path = tmp_path / "contract.json"
        self.budget = {
            "schema_version": "MassBudget/v1",
            "basis": "fixture-budget",
            "limits_g": {"overall": 1000.0, "components": {"SPAR": 500.0}},
            "tolerance_g": 1.0,
        }
        self.write_budget(self.budget)

    def write_budget(self, budget: dict[str, object]) -> None:
        self.budget = budget
        self.budget_path.write_text(json.dumps(budget, indent=2) + "\n", encoding="utf-8")

    def extractor(self, model: Path, destination: Path) -> None:
        source_sha = file_sha256(model)
        self.contract_path.write_text(
            json.dumps(
                {
                    "schema_version": "ClashContract/v1",
                    "basis_sha256": source_sha,
                    "interference_allowances": [],
                    "contact_allowances": [],
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        destination.write_text(
            json.dumps(_manifest_for(source_sha), indent=2) + "\n", encoding="utf-8"
        )


def _service(
    tmp_path: Path,
    fixture: GateFixture | None,
    selector_path: Path | None = None,
    explicit_gate_paths: bool = True,
) -> DesignSessionService:
    def seed(destination: Path) -> None:
        destination.write_bytes(_fcstd())

    kwargs: dict[str, object] = {}
    if fixture is not None:
        kwargs["manifest_extractor"] = fixture.extractor
    settings = DesignSettings(
        workspace=tmp_path,
        package_root=tmp_path,
        design_root=tmp_path / "designs",
        freecadcmd=tmp_path / "FreeCADCmd",
        freecadcmd_sha256="a" * 64,
        freecadcmd_identity=FileIdentity(1, 2),
        freecadcmd_version="1.1.3",
        mass_budget_path=fixture.budget_path if (fixture and explicit_gate_paths) else None,
        clash_contract_path=fixture.contract_path if (fixture and explicit_gate_paths) else None,
        gate_selector_path=selector_path,
    )
    return DesignSessionService(settings, seed_creator=seed, **kwargs)  # type: ignore[arg-type]


def _start(service: DesignSessionService) -> None:
    service.start(
        design_id="gated-carrier",
        title="Gated Carrier",
        model_classification="new_design",
        requirements={"capacity": 1},
        proposal_summary="gate fixture",
        approval_text="同意",
    )


def _record(service: DesignSessionService, tmp_path: Path) -> Path:
    root = tmp_path / "designs" / "gated-carrier"
    model = root / "model.FCStd"
    if not model.is_file():
        model.write_bytes(_fcstd(object_name="Carrier"))
    model_sha256 = file_sha256(model)
    report = root / "validation" / "model_validation.json"
    report.write_text(
        json.dumps(
            {
                "status": "passed",
                "working_sha256": model_sha256,
                "checks": [
                    {
                        "id": "shape-validity",
                        "validator": "freecad-model-validation",
                        "status": "passed",
                        "message": "valid",
                        "mandatory": True,
                    }
                ],
                "fastener_inventory": [],
                "summary": {
                    "passed": 1,
                    "failed": 0,
                    "warnings": 0,
                    "fasteners_detected": 0,
                },
            }
        ),
        encoding="utf-8",
    )
    markdown = root / "validation" / "model_validation.md"
    image = root / "validation" / "model_validation.png"
    markdown.write_text("# passed\n", encoding="utf-8")
    image.write_bytes(b"visual evidence")
    return service.record_result(
        design_id="gated-carrier",
        model_path=str(model),
        validation_report_path=str(report),
        evidence_paths=[str(markdown), str(image)],
    )


def _state(tmp_path: Path) -> dict[str, object]:
    return json.loads(
        (tmp_path / "designs" / "gated-carrier" / "design.json").read_text(encoding="utf-8")
    )


def test_gates_pass_and_confirm_succeeds(tmp_path: Path) -> None:
    fixture = GateFixture(tmp_path)
    service = _service(tmp_path, fixture)
    _start(service)
    result = _record(service, tmp_path)
    gates = result["programme_gates"]
    assert gates["mass_budget"]["status"] == "passed"
    assert gates["clash_matrix"]["status"] == "passed"
    assert gates["manifest_relative_path"] == "validation/manifest.json"
    confirmation = service.confirm(design_id="gated-carrier", confirmation_text="同意")
    assert confirmation["status"] == "confirmed"


def test_mass_budget_failure_records_rejection_and_blocks_confirm(tmp_path: Path) -> None:
    fixture = GateFixture(tmp_path)
    fixture.write_budget({**fixture.budget, "limits_g": {"overall": 50.0}})
    service = _service(tmp_path, fixture)
    _start(service)
    result = _record(service, tmp_path)
    assert result["programme_gates"]["mass_budget"]["status"] == "gate_rejected"
    assert result["validation_status"] == "passed"  # D1b: recording is not blocked
    with pytest.raises(ValueError, match="mass-budget gate to pass"):
        service.confirm(design_id="gated-carrier", confirmation_text="同意")


def test_clash_failure_records_rejection_and_blocks_confirm(tmp_path: Path) -> None:
    fixture = GateFixture(tmp_path)

    def clash_failing_extractor(model: Path, destination: Path) -> None:
        source_sha = file_sha256(model)
        fixture.contract_path.write_text(
            json.dumps(
                {
                    "schema_version": "ClashContract/v1",
                    "basis_sha256": source_sha,
                    "interference_allowances": [],
                    "contact_allowances": [],
                }
            )
            + "\n",
            encoding="utf-8",
        )
        manifest = _manifest_for(source_sha)
        manifest["clash_matrix"]["pairs"] = [
            {
                "subject_source_id": "SPAR",
                "object_source_id": "HUB",
                "bbox_gap_mm": -1.0,
                "bbox_overlap_mm3": 5000.0,
                "exact": True,
                "interference_volume_mm3": 5000.0,
                "minimum_distance_mm": 0.0,
                "status": "interference",
            }
        ]
        manifest["clash_matrix"]["interference_pairs"] = [
            {"subject_source_id": "SPAR", "object_source_id": "HUB"}
        ]
        destination.write_text(json.dumps(manifest), encoding="utf-8")

    fixture.extractor = clash_failing_extractor  # type: ignore[method-assign]
    service = _service(tmp_path, fixture)
    _start(service)
    result = _record(service, tmp_path)
    assert result["programme_gates"]["clash_matrix"]["status"] == "gate_rejected"
    with pytest.raises(ValueError, match="clash-matrix gate to pass"):
        service.confirm(design_id="gated-carrier", confirmation_text="同意")


def test_unconfigured_gates_record_but_block_confirm(tmp_path: Path) -> None:
    service = _service(tmp_path, None)
    _start(service)
    result = _record(service, tmp_path)
    gates = result["programme_gates"]
    assert gates["mass_budget"]["status"] == "gate_not_configured"
    assert gates["clash_matrix"]["status"] == "gate_not_configured"
    assert gates["manifest_relative_path"] is None
    with pytest.raises(ValueError, match="configured mass-budget gate"):
        service.confirm(design_id="gated-carrier", confirmation_text="同意")


def test_budget_edit_after_recording_blocks_confirm(tmp_path: Path) -> None:
    fixture = GateFixture(tmp_path)
    service = _service(tmp_path, fixture)
    _start(service)
    _record(service, tmp_path)
    fixture.write_budget({**fixture.budget, "limits_g": {"overall": 900.0}})
    with pytest.raises(ValueError, match="mass-budget programme input changed"):
        service.confirm(design_id="gated-carrier", confirmation_text="同意")


def test_model_edit_after_recording_marks_stale(tmp_path: Path) -> None:
    fixture = GateFixture(tmp_path)
    service = _service(tmp_path, fixture)
    _start(service)
    _record(service, tmp_path)
    model = tmp_path / "designs" / "gated-carrier" / "model.FCStd"
    model.write_bytes(_fcstd(object_name="Edited"))
    state = service.get(design_id="gated-carrier")
    assert state["validation"]["status"] == "stale"
    with pytest.raises(ValueError, match="requires a completed model"):
        service.confirm(design_id="gated-carrier", confirmation_text="同意")


def test_contract_template_stamped_and_confirm_succeeds(tmp_path: Path) -> None:
    """basis_sha256: null template -> session stamps an instance bound to the
    model SHA; gate evaluates against the instance; confirm succeeds; editing
    the template (programme intent) after recording blocks confirm."""
    fixture = GateFixture(tmp_path)
    original_extractor = fixture.extractor

    def template_extractor(model: Path, destination: Path) -> None:
        original_extractor(model, destination)
        contract = json.loads(fixture.contract_path.read_text(encoding="utf-8"))
        contract["basis_sha256"] = None  # template intent, unbound
        fixture.contract_path.write_text(json.dumps(contract), encoding="utf-8")

    fixture.extractor = template_extractor  # type: ignore[method-assign]
    service = _service(tmp_path, fixture)
    _start(service)
    result = _record(service, tmp_path)
    clash = result["programme_gates"]["clash_matrix"]
    assert clash["status"] == "passed"
    assert clash["contract_instance_relative_path"] == "validation/clash_contract_instance.json"
    assert clash["contract_instance_sha256"] is not None
    instance = json.loads(
        (tmp_path / "designs" / "gated-carrier" / "validation" / "clash_contract_instance.json").read_text()
    )
    assert instance["basis_sha256"] == file_sha256(
        tmp_path / "designs" / "gated-carrier" / "model.FCStd"
    )
    assert instance["stamped_from_template_sha256"] == clash["input_sha256"]
    confirmation = service.confirm(design_id="gated-carrier", confirmation_text="同意")
    assert confirmation["status"] == "confirmed"
    # intent drift: template edited after recording -> confirm blocks
    contract = json.loads(fixture.contract_path.read_text(encoding="utf-8"))
    contract["notes"] = "edited intent"
    fixture.contract_path.write_text(json.dumps(contract), encoding="utf-8")
    with pytest.raises(ValueError, match="clash-matrix programme input changed"):
        service.confirm(design_id="gated-carrier", confirmation_text="同意")


def test_manifest_hash_mismatch_fails_recording(tmp_path: Path) -> None:
    fixture = GateFixture(tmp_path)

    def lying_extractor(model: Path, destination: Path) -> None:
        destination.write_text(json.dumps(_manifest_for("b" * 64)), encoding="utf-8")

    service = DesignSessionService(
        DesignSettings(
            workspace=tmp_path,
            package_root=tmp_path,
            design_root=tmp_path / "designs",
            freecadcmd=tmp_path / "FreeCADCmd",
            freecadcmd_sha256="a" * 64,
            freecadcmd_identity=FileIdentity(1, 2),
            freecadcmd_version="1.1.3",
            mass_budget_path=fixture.budget_path,
            clash_contract_path=fixture.contract_path,
        ),
        seed_creator=lambda destination: destination.write_bytes(_fcstd()),
        manifest_extractor=lying_extractor,
    )
    _start(service)
    with pytest.raises(RuntimeError, match="does not pin the recorded model hash"):
        _record(service, tmp_path)


# ---------------------------------------------------------------------------
# DEC-070 §4 path (b): per-design gate selection (GateSelector/v1)
# ---------------------------------------------------------------------------

def _selector(tmp_path: Path, mappings: list[dict[str, object]]) -> Path:
    path = tmp_path / "gate_selector.json"
    path.write_text(
        json.dumps({"schema_version": "GateSelector/v1", "mappings": mappings}, indent=2) + "\n",
        encoding="utf-8",
    )
    return path


def test_selector_resolves_gates_for_matched_design(tmp_path: Path) -> None:
    fixture = GateFixture(tmp_path)
    # The contract mapping target must exist at resolution time (resolution
    # happens before the extractor runs); the extractor then pins it.
    fixture.contract_path.write_text(
        json.dumps(
            {
                "schema_version": "ClashContract/v1",
                "basis_sha256": None,
                "interference_allowances": [],
                "contact_allowances": [],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    selector = _selector(
        tmp_path,
        [
            {
                "design_id": "gated-carrier",
                "mass_budget": str(fixture.budget_path),
                "clash_contract": str(fixture.contract_path),
            }
        ],
    )
    service = _service(tmp_path, fixture, selector_path=selector, explicit_gate_paths=False)
    _start(service)
    result = _record(service, tmp_path)
    gates = result["programme_gates"]
    assert gates["mass_budget"]["status"] == "passed"
    assert gates["clash_matrix"]["status"] == "passed"
    selection = gates["gate_selection"]
    assert selection["selection_source"] == "selector"
    assert selection["selector_sha256"] == file_sha256(selector)
    assert selection["mass_budget_path"] == str(fixture.budget_path)
    service.confirm(design_id="gated-carrier", confirmation_text="同意")


def test_selector_without_matching_design_records_not_configured(tmp_path: Path) -> None:
    fixture = GateFixture(tmp_path)
    selector = _selector(
        tmp_path,
        [
            {
                "design_id": "some-other-design",
                "mass_budget": str(fixture.budget_path),
                "clash_contract": str(fixture.contract_path),
            }
        ],
    )
    service = _service(tmp_path, fixture, selector_path=selector, explicit_gate_paths=False)
    _start(service)
    result = _record(service, tmp_path)
    gates = result["programme_gates"]
    assert gates["mass_budget"]["status"] == "gate_not_configured"
    assert gates["clash_matrix"]["status"] == "gate_not_configured"
    assert gates["gate_selection"]["selection_source"] == "none"
    with pytest.raises(ValueError, match="configured mass-budget gate"):
        service.confirm(design_id="gated-carrier", confirmation_text="同意")


def test_explicit_paths_take_precedence_over_selector(tmp_path: Path) -> None:
    fixture = GateFixture(tmp_path)
    selector = _selector(
        tmp_path,
        [
            {
                "design_id": "gated-carrier",
                "mass_budget": str(tmp_path / "unused-budget.json"),
                "clash_contract": str(tmp_path / "unused-contract.json"),
            }
        ],
    )
    service = _service(tmp_path, fixture, selector_path=selector)
    _start(service)
    result = _record(service, tmp_path)
    assert result["programme_gates"]["gate_selection"]["selection_source"] == "explicit"
    assert result["programme_gates"]["mass_budget"]["status"] == "passed"


def test_malformed_selector_fails_the_record(tmp_path: Path) -> None:
    fixture = GateFixture(tmp_path)
    selector = tmp_path / "gate_selector.json"
    selector.write_text("{not json", encoding="utf-8")
    service = _service(tmp_path, fixture, selector_path=selector, explicit_gate_paths=False)
    _start(service)
    with pytest.raises(RuntimeError, match="not valid JSON"):
        _record(service, tmp_path)


def test_selector_missing_mapped_file_fails_the_record(tmp_path: Path) -> None:
    fixture = GateFixture(tmp_path)
    selector = _selector(
        tmp_path,
        [
            {
                "design_id": "gated-carrier",
                "mass_budget": str(tmp_path / "does-not-exist.json"),
            }
        ],
    )
    service = _service(tmp_path, fixture, selector_path=selector, explicit_gate_paths=False)
    _start(service)
    with pytest.raises(RuntimeError, match="missing file"):
        _record(service, tmp_path)


def _start_with_deliverable(service: DesignSessionService, relative_path: str) -> None:
    service.start(
        design_id="gated-carrier",
        title="Gated Carrier",
        model_classification="new_design",
        requirements={"capacity": 1},
        proposal_summary="deliverable contract fixture",
        approval_text="同意",
        deliverables=[{"name": "drawing-package", "relative_path": relative_path}],
    )


def test_declared_deliverable_is_pinned_and_confirmed(tmp_path: Path) -> None:
    fixture = GateFixture(tmp_path)
    service = _service(tmp_path, fixture)
    _start_with_deliverable(service, "output/drawing-package.pdf")
    root = tmp_path / "designs" / "gated-carrier"
    (root / "output" / "drawing-package.pdf").write_bytes(b"%PDF-1.4 drawing")

    result = _record(service, tmp_path)

    assert result["deliverables"] == [
        {
            "name": "drawing-package",
            "relative_path": "output/drawing-package.pdf",
            "sha256": file_sha256(root / "output" / "drawing-package.pdf"),
            "status": "delivered",
        }
    ]
    confirmation = service.confirm(design_id="gated-carrier", confirmation_text="同意")
    assert confirmation["status"] == "confirmed"


def test_missing_declared_deliverable_blocks_confirmation(tmp_path: Path) -> None:
    fixture = GateFixture(tmp_path)
    service = _service(tmp_path, fixture)
    _start_with_deliverable(service, "output/absent.pdf")

    result = _record(service, tmp_path)

    assert result["deliverables"][0]["status"] == "missing"
    with pytest.raises(ValueError, match="every declared deliverable"):
        service.confirm(design_id="gated-carrier", confirmation_text="同意")


def test_changed_deliverable_blocks_confirmation(tmp_path: Path) -> None:
    fixture = GateFixture(tmp_path)
    service = _service(tmp_path, fixture)
    _start_with_deliverable(service, "output/drawing-package.pdf")
    delivered = tmp_path / "designs" / "gated-carrier" / "output" / "drawing-package.pdf"
    delivered.write_bytes(b"%PDF-1.4 drawing")
    _record(service, tmp_path)
    delivered.write_bytes(b"%PDF-1.4 revised drawing")

    with pytest.raises(ValueError, match="unchanged deliverables"):
        service.confirm(design_id="gated-carrier", confirmation_text="同意")
