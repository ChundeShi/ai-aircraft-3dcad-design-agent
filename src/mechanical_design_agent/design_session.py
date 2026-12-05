from __future__ import annotations

from datetime import UTC, datetime
from io import BytesIO
import json
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
import uuid
import xml.etree.ElementTree as ET
import zipfile

from .approval_semantics import APPROVE, classify_approval
from .config import DesignSettings
from .fcstd_security import inspect_fcstd_bytes
from .freecad_runner import run_freecad_script
from .hashing import file_sha256
from .models import canonical_json, require_safe_id
from .package_resources import freecad_scripts_directory
from .secure_fs import (
    SecureFilesystemError,
    atomic_publish_directory,
    atomic_publish_new,
    atomic_replace,
    ensure_managed_directory,
    exclusive_file_lock,
    read_managed_file,
    relative_managed_path,
    remove_owned_tree,
    set_managed_file_readonly,
    validate_external_read_path,
    validate_managed_path,
)


_SESSION_SCHEMA = "DesignSession/v1"
_MODEL_STATUSES = frozenset(
    {"approved", "modeling", "needs_attention", "completed"}
)
_MODEL_CLASSIFICATIONS = frozenset({"new_design", "existing_model"})
_KNOWLEDGE_STATUSES = frozenset(
    {"not_executed", "completed_matches", "completed_no_match", "unavailable"}
)

SeedCreator = Callable[[Path], None]
SourceNormalizer = Callable[[Path, Path], None]
ManifestExtractor = Callable[[Path, Path], None]


def _timestamp() -> str:
    return datetime.now(UTC).isoformat()


def _strict_json_object(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be a JSON object")
    try:
        copied = json.loads(
            json.dumps(value, ensure_ascii=False, allow_nan=False)
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must contain finite JSON values") from exc
    if not isinstance(copied, dict):
        raise ValueError(f"{label} must be a JSON object")
    return copied


def _shape_free_fcstd(contents: bytes, *, allow_design_audit: bool = False) -> bool:
    inspect_fcstd_bytes(contents)
    with zipfile.ZipFile(BytesIO(contents), "r") as archive:
        document = archive.read("Document.xml")
        members = set(archive.namelist())
        empty_audit_shape = ("DesignAudit.Shape.brp" in members
                             and archive.getinfo("DesignAudit.Shape.brp").file_size == 0)
    root = ET.fromstring(document)
    objects = [element for element in root.iter() if element.tag.casefold() == "object"]
    if not objects:
        return True
    if not allow_design_audit or len(objects) != 2:
        return False
    # The packaged generator creates a native, null-shape audit object. Accept
    # only that internal metadata, never an arbitrary model as a new-design seed.
    declared = root.findall("./Objects/Object")
    data = root.findall("./ObjectData/Object")
    if (len(declared) != 1 or len(data) != 1
        or declared[0].get("type") != "Part::Feature"
        or any(item.get("name") != "DesignAudit" for item in objects)
        or not members <= {"Document.xml", "GuiDocument.xml", "DesignAudit.Shape.brp"}):
        return False
    shapes = data[0].findall("./Properties/Property[@name='Shape']")
    return (len(shapes) == 1 and shapes[0].get("type") == "Part::PropertyPartShape"
            and len(shapes[0].findall("Part")) == 1 and shapes[0][0].tag == "Part"
            and all(item.tag == "ElementMap" and not item.attrib and len(item) == 0 for item in list(shapes[0])[1:])
            and ((shapes[0][0].get("file") == "" and "DesignAudit.Shape.brp" not in members)
                 or (shapes[0][0].get("file") == "DesignAudit.Shape.brp" and empty_audit_shape)))


def _deliverable_contract(state: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    block = state.get("deliverables")
    if not isinstance(block, Mapping):
        return ()
    contract = block.get("contract")
    if not isinstance(contract, Sequence):
        return ()
    return tuple(
        (str(item.get("name")), str(item.get("relative_path")))
        for item in contract
        if isinstance(item, Mapping)
    )


def _normalise_deliverables(raw: object) -> list[dict[str, str]]:
    """Validate an optional declared-deliverables contract.

    A deliverable is the output half of a delegated contract: a name and a
    session-relative path. The verifiable check is existence plus a pinned
    SHA-256 re-checked at confirmation (drift refuses the confirmation).
    """
    if raw is None:
        return []
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
        raise ValueError("deliverables must be a sequence of objects")
    names: set[str] = set()
    paths: set[str] = set()
    normalised: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise ValueError("each deliverable must be an object")
        name = item.get("name")
        relative = item.get("relative_path")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("deliverable name must be a nonblank string")
        if not isinstance(relative, str) or not relative.strip():
            raise ValueError("deliverable relative_path must be a nonblank string")
        path = Path(relative.strip())
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("deliverable relative_path must stay inside the session")
        if name.strip() in names:
            raise ValueError("deliverable names must be unique")
        if path.as_posix() in paths:
            raise ValueError("deliverable paths must be unique")
        names.add(name.strip())
        paths.add(path.as_posix())
        normalised.append({"name": name.strip(), "relative_path": path.as_posix()})
    return normalised


def _session_identity(state: Mapping[str, Any]) -> tuple[object, ...]:
    return (
        state.get("design_id"),
        state.get("title"),
        state.get("model_classification"),
        state.get("requirements"),
        state.get("proposal_summary"),
        (state.get("direction_approval") or {}).get("state")
        if isinstance(state.get("direction_approval"), Mapping)
        else None,
        _deliverable_contract(state),
    )


def _validate_state(raw: object) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("design.json must contain an object")
    state = _strict_json_object(raw, "design state")
    if state.get("schema_version") != _SESSION_SCHEMA:
        raise ValueError("design.json schema_version is incompatible")
    require_safe_id(str(state.get("design_id", "")), "design_id")
    if not isinstance(state.get("title"), str) or not state["title"].strip():
        raise ValueError("design.json title is invalid")
    if state.get("model_classification") not in _MODEL_CLASSIFICATIONS:
        raise ValueError("design.json model_classification is invalid")
    if state.get("model_status") not in _MODEL_STATUSES:
        raise ValueError("design.json model_status is invalid")
    if not isinstance(state.get("requirements"), dict):
        raise ValueError("design.json requirements are invalid")
    approval = state.get("direction_approval")
    if not isinstance(approval, dict) or approval.get("state") != APPROVE:
        raise ValueError("design.json direction_approval is invalid")
    final_confirmation = state.get("final_confirmation")
    if not isinstance(final_confirmation, dict):
        raise ValueError("design.json final_confirmation is invalid")
    if final_confirmation.get("state") not in {"not_confirmed", APPROVE}:
        raise ValueError("design.json final_confirmation state is invalid")
    lesson_review = state.get("lesson_review")
    if not isinstance(lesson_review, dict) or not isinstance(
        lesson_review.get("status"), str
    ):
        raise ValueError("design.json lesson_review is invalid")
    knowledge = state.get("knowledge")
    if (
        not isinstance(knowledge, dict)
        or knowledge.get("status") not in _KNOWLEDGE_STATUSES
        or not isinstance(knowledge.get("used_ids"), list)
    ):
        raise ValueError("design.json knowledge state is invalid")
    model = state.get("model")
    validation = state.get("validation")
    if not isinstance(model, dict) or model.get("relative_path") != "model.FCStd":
        raise ValueError("design.json model state is invalid")
    if not isinstance(validation, dict):
        raise ValueError("design.json validation state is invalid")
    return state


class DesignSessionService:
    """Own local, inspectable design-session state without a database dependency."""

    def __init__(
        self,
        settings: DesignSettings,
        *,
        seed_creator: SeedCreator | None = None,
        source_normalizer: SourceNormalizer | None = None,
        manifest_extractor: ManifestExtractor | None = None,
    ) -> None:
        self.settings = settings
        self.seed_creator = seed_creator or self._create_seed_with_freecad
        self.source_normalizer = (
            source_normalizer or self._normalize_source_with_freecad
        )
        self.manifest_extractor = (
            manifest_extractor or self._extract_manifest_with_freecad
        )

    def _create_seed_with_freecad(self, destination: Path) -> None:
        with freecad_scripts_directory() as scripts:
            completed = run_freecad_script(
                self.settings.freecadcmd,
                scripts / "create_empty_model.py",
                [destination],
                timeout_seconds=120,
                expected_sha256=self.settings.freecadcmd_sha256,
                expected_identity=self.settings.freecadcmd_identity,
                controlled_directory=destination.parent,
            )
        if completed.returncode != 0 or not destination.is_file():
            diagnostic = (completed.stderr + "\n" + completed.stdout)[-4000:]
            raise RuntimeError(f"FreeCAD could not create the design seed: {diagnostic}")

    def _normalize_source_with_freecad(
        self, source: Path, destination: Path
    ) -> None:
        with freecad_scripts_directory() as scripts:
            completed = run_freecad_script(
                self.settings.freecadcmd,
                scripts / "normalize_model.py",
                [source, destination],
                timeout_seconds=900,
                expected_sha256=self.settings.freecadcmd_sha256,
                expected_identity=self.settings.freecadcmd_identity,
                controlled_directory=destination.parent,
            )
        if completed.returncode != 0 or not destination.is_file():
            diagnostic = (completed.stderr + "\n" + completed.stdout)[-4000:]
            raise RuntimeError(f"FreeCAD could not normalize the source: {diagnostic}")

    def _extract_manifest_with_freecad(self, model: Path, destination: Path) -> None:
        with freecad_scripts_directory() as scripts:
            completed = run_freecad_script(
                self.settings.freecadcmd,
                scripts / "extract_model_manifest.py",
                [model, destination],
                timeout_seconds=900,
                expected_sha256=self.settings.freecadcmd_sha256,
                expected_identity=self.settings.freecadcmd_identity,
                controlled_directory=destination.parent,
            )
        if completed.returncode != 0 or not destination.is_file():
            diagnostic = (completed.stderr + "\n" + completed.stdout)[-4000:]
            raise RuntimeError(f"FreeCAD could not extract the model manifest: {diagnostic}")

    def _ensure_root(self) -> Path:
        workspace = validate_managed_path(
            self.settings.workspace, allow_missing_leaf=False
        ).path
        root = self.settings.design_root.expanduser()
        if not root.is_absolute():
            root = workspace / root
        try:
            relative_root = relative_managed_path(
                root,
                workspace,
                allow_missing_leaf=True,
            )
        except ValueError as exc:
            raise ValueError("design root must remain inside the workspace") from exc
        return ensure_managed_directory(
            workspace / relative_root, parents=True, exist_ok=True
        ).path

    def _root_for(self, design_id: str, *, must_exist: bool) -> Path:
        normalized = require_safe_id(design_id, "design_id")
        root = self.settings.design_root.expanduser()
        if not root.is_absolute():
            root = self.settings.workspace / root
        candidate = root / normalized
        if must_exist:
            return validate_managed_path(candidate, allow_missing_leaf=False).path
        return candidate

    @staticmethod
    def _read_state(root: Path) -> dict[str, Any]:
        read = read_managed_file(root / "design.json")
        try:
            parsed = json.loads(read.content.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("design.json is not valid UTF-8 JSON") from exc
        return _validate_state(parsed)

    @staticmethod
    def _replace_state(root: Path, state: Mapping[str, Any]) -> None:
        checked = _validate_state(dict(state))
        atomic_replace(
            root / "design.json", canonical_json(checked).encode("utf-8")
        )

    def start(
        self,
        *,
        design_id: str,
        title: str,
        model_classification: str,
        requirements: Mapping[str, Any],
        proposal_summary: str,
        approval_text: str,
        source_path: str | None = None,
        deliverables: Sequence[Mapping[str, Any]] | None = None,
    ) -> dict[str, object]:
        approval_state = classify_approval(approval_text)
        if approval_state != APPROVE:
            return {
                "schema_version": "DesignStartResult/v1",
                "status": "not_started",
                "approval_state": approval_state,
                "next_action": (
                    "revise_design" if approval_state == "REJECT" else "clarify_approval"
                ),
            }

        normalized_id = require_safe_id(design_id, "design_id")
        if not isinstance(title, str) or not title.strip():
            raise ValueError("title must be a nonblank string")
        if model_classification not in _MODEL_CLASSIFICATIONS:
            raise ValueError("model_classification must be new_design or existing_model")
        requirement_copy = _strict_json_object(requirements, "requirements")
        if not isinstance(proposal_summary, str) or not proposal_summary.strip():
            raise ValueError("proposal_summary must be a nonblank string")
        if model_classification == "existing_model" and not source_path:
            raise ValueError("existing_model requires source_path")
        deliverable_contract = _normalise_deliverables(deliverables)

        intended = {
            "design_id": normalized_id,
            "title": title.strip(),
            "model_classification": model_classification,
            "requirements": requirement_copy,
            "proposal_summary": proposal_summary.strip(),
            "direction_approval": {
                "state": APPROVE,
                "text": approval_text.strip(),
            },
            "deliverables": {"contract": deliverable_contract},
        }
        designs_root = self._ensure_root()
        final = designs_root / normalized_id
        lock_path = designs_root / ".designs.lock"
        with exclusive_file_lock(lock_path):
            if final.exists():
                existing = self._read_state(
                    validate_managed_path(final, allow_missing_leaf=False).path
                )
                if _session_identity(existing) != _session_identity(intended):
                    raise ValueError(
                        "design_id already belongs to a different design intent"
                    )
                return self._start_result(final, existing, resumed=True)

            stage = designs_root / f".creating-{normalized_id}-{uuid.uuid4().hex}"
            ensure_managed_directory(stage, parents=False, exist_ok=False)
            try:
                ensure_managed_directory(
                    stage / "validation", parents=False, exist_ok=False
                )
                ensure_managed_directory(
                    stage / "output", parents=False, exist_ok=False
                )
                model_path = stage / "model.FCStd"
                source_relative: str | None = None
                source_sha: str | None = None

                if model_classification == "new_design":
                    seed_sha = self._create_new_model(model_path, source_path)
                else:
                    source_relative, source_sha = self._create_existing_model(
                        stage, model_path, str(source_path)
                    )
                    seed_sha = None

                model_read = read_managed_file(model_path)
                inspect_fcstd_bytes(model_read.content)
                now = _timestamp()
                state = {
                    "schema_version": _SESSION_SCHEMA,
                    **intended,
                    "deliverables": {
                        "status": "not_recorded",
                        "contract": deliverable_contract,
                        "records": [],
                    },
                    "model_status": "approved",
                    "knowledge": {
                        "status": "not_executed",
                        "used_ids": [],
                        "warning": None,
                    },
                    "model": {
                        "relative_path": "model.FCStd",
                        "sha256": None,
                        "seed_sha256": seed_sha,
                        "source_relative_path": source_relative,
                        "source_sha256": source_sha,
                    },
                    "validation": {
                        "status": "not_executed",
                        "working_sha256": None,
                        "report_relative_path": None,
                        "evidence_relative_paths": [],
                    },
                    "final_confirmation": {
                        "state": "not_confirmed",
                        "text": None,
                        "model_sha256": None,
                        "confirmed_at": None,
                    },
                    "lesson_review": {
                        "status": "not_evaluated",
                        "review_relative_path": None,
                        "review_sha256": None,
                        "warning": None,
                    },
                    "created_at": now,
                    "updated_at": now,
                }
                atomic_publish_new(
                    stage / "design.json",
                    canonical_json(_validate_state(state)).encode("utf-8"),
                )
                atomic_publish_directory(stage, final)
            except Exception:
                if stage.exists():
                    remove_owned_tree(
                        stage,
                        expected_parent=designs_root,
                        label="design creation attempt",
                    )
                raise

        root = validate_managed_path(final, allow_missing_leaf=False).path
        return self._start_result(root, self._read_state(root), resumed=False)

    def _create_new_model(self, model_path: Path, source_path: str | None) -> str:
        if source_path:
            source = validate_external_read_path(
                Path(source_path).expanduser().resolve(strict=True)
            )
            if source.suffix.casefold() != ".fcstd":
                raise ValueError("new_design seed must be an FCStd file")
            contents = source.read_bytes()
            if not _shape_free_fcstd(contents):
                raise ValueError("new_design seed must be shape-free")
            atomic_publish_new(model_path, contents)
            if source.read_bytes() != contents:
                raise RuntimeError("new-design seed changed while being copied")
            return file_sha256(model_path)

        self.seed_creator(model_path)
        read = read_managed_file(model_path)
        if not _shape_free_fcstd(read.content, allow_design_audit=True):
            raise ValueError("created new-design seed must be shape-free")
        return read.sha256

    def _create_existing_model(
        self, stage: Path, model_path: Path, source_path: str
    ) -> tuple[str, str]:
        source = validate_external_read_path(
            Path(source_path).expanduser().resolve(strict=True)
        )
        suffix = source.suffix.casefold()
        if suffix not in {".fcstd", ".step", ".stp"}:
            raise ValueError("existing_model source must be FCStd, STEP, or STP")
        contents = source.read_bytes()
        if suffix == ".fcstd":
            inspect_fcstd_bytes(contents)
        source_sha = file_sha256(source)
        source_dir = ensure_managed_directory(
            stage / "source", parents=False, exist_ok=False
        ).path
        snapshot = source_dir / ("source.FCStd" if suffix == ".fcstd" else "source.step")
        atomic_publish_new(snapshot, contents)
        set_managed_file_readonly(snapshot)
        if suffix == ".fcstd":
            atomic_publish_new(model_path, contents)
        else:
            self.source_normalizer(snapshot, model_path)
        if file_sha256(source) != source_sha or source.read_bytes() != contents:
            raise RuntimeError("source CAD changed while the session was created")
        inspect_fcstd_bytes(read_managed_file(model_path).content)
        return snapshot.relative_to(stage).as_posix(), source_sha

    @staticmethod
    def _start_result(
        root: Path, state: Mapping[str, Any], *, resumed: bool
    ) -> dict[str, object]:
        return {
            "schema_version": "DesignStartResult/v1",
            "status": state["model_status"],
            "approval_state": APPROVE,
            "design_id": state["design_id"],
            "design_root": str(root),
            "model_path": str(root / "model.FCStd"),
            "resumed": resumed,
            "next_action": "retrieve_knowledge",
        }

    def get(self, design_id: str) -> dict[str, Any]:
        root = self._root_for(design_id, must_exist=True)
        with exclusive_file_lock(root / ".design.lock"):
            state = self._read_state(root)
            model_path = root / "model.FCStd"
            recorded_sha = state["model"].get("sha256")
            if state["model_status"] == "completed" and (
                not model_path.is_file() or file_sha256(model_path) != recorded_sha
            ):
                state["model_status"] = "needs_attention"
                state["validation"]["status"] = "stale"
                state["validation"]["warning"] = (
                    "model changed after the recorded validation"
                )
                state["final_confirmation"] = {
                    "state": "not_confirmed",
                    "text": None,
                    "model_sha256": None,
                    "confirmed_at": None,
                }
                state["lesson_review"] = {
                    "status": "invalidated",
                    "review_relative_path": None,
                    "review_sha256": None,
                    "warning": "model changed after final result recording",
                }
                state["updated_at"] = _timestamp()
                self._replace_state(root, state)
            return state

    def record_knowledge(
        self,
        *,
        design_id: str,
        status: str,
        used_ids: Sequence[str],
        warning: str | None,
    ) -> dict[str, Any]:
        if status not in _KNOWLEDGE_STATUSES - {"not_executed"}:
            raise ValueError("knowledge status is invalid")
        normalized_ids: list[str] = []
        for value in used_ids:
            if not isinstance(value, str) or not value.strip():
                raise ValueError("knowledge IDs must be nonblank strings")
            if value not in normalized_ids:
                normalized_ids.append(value)
        if warning is not None and not isinstance(warning, str):
            raise ValueError("knowledge warning must be a string or null")
        root = self._root_for(design_id, must_exist=True)
        with exclusive_file_lock(root / ".design.lock"):
            state = self._read_state(root)
            state["knowledge"] = {
                "status": status,
                "used_ids": normalized_ids,
                "warning": warning,
            }
            state["updated_at"] = _timestamp()
            self._replace_state(root, state)
            return state

    def confirm(self, *, design_id: str, confirmation_text: str) -> dict[str, object]:
        """Record final-model confirmation after exact-hash validation."""
        confirmation_state = classify_approval(confirmation_text)
        if confirmation_state != APPROVE:
            return {
                "schema_version": "DesignConfirmationResult/v1",
                "design_id": design_id,
                "confirmation_state": confirmation_state,
                "status": "not_confirmed",
                "next_action": (
                    "revise_design"
                    if confirmation_state == "REJECT"
                    else "clarify_confirmation"
                ),
            }
        root = self._root_for(design_id, must_exist=True)
        with exclusive_file_lock(root / ".design.lock"):
            state = self._read_state(root)
            model_sha256 = self._require_confirmable(root, state, design_id=design_id)
            existing = state["final_confirmation"]
            if (
                existing.get("state") == APPROVE
                and existing.get("model_sha256") == model_sha256
            ):
                return {
                    "schema_version": "DesignConfirmationResult/v1",
                    "design_id": design_id,
                    "confirmation_state": APPROVE,
                    "status": "confirmed",
                    "model_sha256": model_sha256,
                    "resumed": True,
                    "next_action": "evaluate_design_lessons",
                }
            state["final_confirmation"] = {
                "state": APPROVE,
                "text": confirmation_text.strip(),
                "model_sha256": model_sha256,
                "confirmed_at": _timestamp(),
            }
            state["lesson_review"] = {
                "status": "evaluation_pending",
                "review_relative_path": None,
                "review_sha256": None,
                "warning": None,
            }
            state["updated_at"] = _timestamp()
            self._replace_state(root, state)
            return {
                "schema_version": "DesignConfirmationResult/v1",
                "design_id": design_id,
                "confirmation_state": APPROVE,
                "status": "confirmed",
                "model_sha256": model_sha256,
                "resumed": False,
                "next_action": "evaluate_design_lessons",
            }

    def confirmation_context(self, design_id: str) -> dict[str, object]:
        """Return exact-hash evidence available to the lesson evaluator."""
        root = self._root_for(design_id, must_exist=True)
        with exclusive_file_lock(root / ".design.lock"):
            state = self._read_state(root)
            model_sha256 = self._require_confirmable(root, state, design_id=design_id)
            if (
                state["final_confirmation"].get("state") != APPROVE
                or state["final_confirmation"].get("model_sha256")
                != model_sha256
            ):
                raise ValueError("the completed design has not been confirmed")
            report_relative = state["validation"]["report_relative_path"]
            evidence_relative = list(
                state["validation"]["evidence_relative_paths"]
            )
            paths = [report_relative, *evidence_relative]
            evidence = []
            for relative in paths:
                path = self._inside(root, str(relative), "validation evidence")
                evidence.append(
                    {
                        "relative_path": path.relative_to(root).as_posix(),
                        "sha256": file_sha256(path),
                    }
                )
            return {
                "design_root": str(root),
                "design_id": state["design_id"],
                "title": state["title"],
                "model_sha256": model_sha256,
                "validation_report_sha256": evidence[0]["sha256"],
                "evidence": evidence,
            }

    def record_lesson_review(
        self,
        *,
        design_id: str,
        model_sha256: str,
        status: str,
        review_relative_path: str | None = None,
        review_sha256: str | None = None,
        warning: str | None = None,
        publication_id: str | None = None,
    ) -> dict[str, Any]:
        allowed = {
            "candidate_errors",
            "no_material_lessons",
            "review_pending",
            "declined",
            "published",
            "publish_retry_required",
        }
        if status not in allowed:
            raise ValueError("lesson review status is invalid")
        root = self._root_for(design_id, must_exist=True)
        with exclusive_file_lock(root / ".design.lock"):
            state = self._read_state(root)
            current_sha256 = self._require_confirmable(root, state, design_id=design_id)
            if current_sha256 != model_sha256:
                raise ValueError("lesson review model SHA-256 is stale")
            if state["final_confirmation"].get("model_sha256") != current_sha256:
                raise ValueError("lesson review requires final confirmation")
            if status == "review_pending":
                if not review_relative_path or not review_sha256:
                    raise ValueError("review_pending requires a review path and SHA-256")
                review_path = self._inside(
                    root, review_relative_path, "review_relative_path"
                )
                if file_sha256(review_path) != review_sha256:
                    raise ValueError("review card SHA-256 does not match")
                normalized_path = review_path.relative_to(root).as_posix()
            else:
                normalized_path = review_relative_path
            state["lesson_review"] = {
                "status": status,
                "review_relative_path": normalized_path,
                "review_sha256": review_sha256,
                "warning": warning,
                "publication_id": publication_id,
            }
            state["updated_at"] = _timestamp()
            self._replace_state(root, state)
            return state

    def _require_confirmable(
        self, root: Path, state: Mapping[str, Any], *, design_id: str
    ) -> str:
        if state["model_status"] != "completed":
            raise ValueError("final confirmation requires a completed model")
        if state["validation"].get("status") != "passed":
            raise ValueError("final confirmation requires passed validation")
        model = root / "model.FCStd"
        model_read = read_managed_file(model)
        inspect_fcstd_bytes(model_read.content)
        recorded_sha256 = state["model"].get("sha256")
        validation_sha256 = state["validation"].get("working_sha256")
        if not (
            model_read.sha256 == recorded_sha256 == validation_sha256
        ):
            raise ValueError("final confirmation requires exact-hash validation")
        evidence = [
            self._inside(root, str(value), "validation evidence")
            for value in state["validation"].get("evidence_relative_paths", [])
        ]
        suffixes = {path.suffix.casefold() for path in evidence}
        if ".md" not in suffixes or ".png" not in suffixes:
            raise ValueError("final confirmation requires Markdown and PNG evidence")
        report = self._inside(
            root,
            str(state["validation"].get("report_relative_path")),
            "validation report",
        )
        if not report.is_file() or any(
            not path.is_file() or path.stat().st_size <= 0 for path in evidence
        ):
            raise ValueError("final confirmation evidence is incomplete")
        block = state.get("deliverables")
        if isinstance(block, Mapping) and block.get("contract"):
            for record in block.get("records") or []:
                path = self._inside(
                    root,
                    str(record.get("relative_path", "")),
                    "deliverable",
                    allow_missing_leaf=True,
                )
                if not record.get("sha256") or not path.is_file():
                    raise ValueError(
                        "final confirmation requires every declared deliverable"
                    )
                if file_sha256(path) != record["sha256"]:
                    raise ValueError(
                        "final confirmation requires unchanged deliverables"
                    )
        self._require_gates_passable(root, state, design_id=design_id)
        return model_read.sha256

    def _require_gates_passable(
        self, root: Path, state: Mapping[str, Any], *, design_id: str
    ) -> None:
        """P0-2/P1-2 (D1b/D2b/D3): both programme gates must have passed for
        the confirmed model, and every pinned hash must still hold — a gate
        failure, a missing configuration, or an edited budget/contract/manifest
        blocks confirmation. Gates are not re-run here (D3): the recorded
        results plus hash re-checks are the evidence."""
        gates = state["validation"].get("programme_gates")
        if not isinstance(gates, dict) or not gates:
            raise ValueError("final confirmation requires recorded programme gates")
        manifest_relative = gates.get("manifest_relative_path")
        manifest_sha = gates.get("manifest_sha256")
        if manifest_relative is None:
            # Nothing was configured at record time; the per-gate checks below
            # reject the confirmation with the precise reason.
            pass
        elif not isinstance(manifest_relative, str) or not isinstance(manifest_sha, str):
            raise ValueError("programme gates carry no manifest pin")
        else:
            manifest_path = self._inside(root, manifest_relative, "gate manifest")
            if (
                not manifest_path.is_file()
                or file_sha256(manifest_path) != manifest_sha
            ):
                raise ValueError("gate manifest changed after the recorded validation")
        for name, label in (
            ("mass_budget", "mass-budget"),
            ("clash_matrix", "clash-matrix"),
        ):
            gate = gates.get(name)
            if not isinstance(gate, dict):
                raise ValueError(f"final confirmation requires the {label} gate")
            status = gate.get("status")
            if status == "gate_not_configured":
                raise ValueError(
                    f"final confirmation requires a configured {label} gate "
                    "(a missing programme input is not a pass)"
                )
            if status != "passed":
                raise ValueError(
                    f"final confirmation requires the {label} gate to pass "
                    f"(recorded: {status})"
                )
            result_relative = gate.get("result_relative_path")
            result_sha = gate.get("result_sha256")
            if not isinstance(result_relative, str) or not isinstance(result_sha, str):
                raise ValueError(f"{label} gate result is not pinned")
            result_path = self._inside(root, result_relative, f"{label} gate result")
            if not result_path.is_file() or file_sha256(result_path) != result_sha:
                raise ValueError(f"{label} gate result changed after the recorded validation")
            instance_relative = gate.get("contract_instance_relative_path")
            instance_sha = gate.get("contract_instance_sha256")
            if instance_relative is not None:
                if not isinstance(instance_sha, str):
                    raise ValueError(f"{label} contract instance is not pinned")
                instance_path = self._inside(
                    root, instance_relative, f"{label} contract instance"
                )
                if (
                    not instance_path.is_file()
                    or file_sha256(instance_path) != instance_sha
                ):
                    raise ValueError(
                        f"{label} stamped contract instance changed after the recorded validation"
                    )
            pinned_input_sha = gate.get("input_sha256")
            # Re-resolve the effective gate input for this design (explicit
            # env paths first, then the selector mapping) — with a selector
            # the settings-level path is None but the resolved path must
            # still match the hash pinned at record time.
            resolved = self._resolve_gate_inputs(design_id)
            settings_input = (
                Path(resolved["mass_budget_path"])
                if resolved["mass_budget_path"]
                else None
            ) if name == "mass_budget" else (
                Path(resolved["clash_contract_path"])
                if resolved["clash_contract_path"]
                else None
            )
            if settings_input is None or not isinstance(pinned_input_sha, str):
                raise ValueError(f"{label} gate lost its programme input configuration")
            if file_sha256(settings_input) != pinned_input_sha:
                raise ValueError(
                    f"{label} programme input changed after the recorded validation; "
                    "re-record the result"
                )
        # Selector drift: if gates were resolved via a GateSelector/v1 file,
        # the selector itself is pinned — an edited mapping invalidates the
        # recorded evidence (intent drift, same class as budget/contract edits).
        gates_selection = gates.get("gate_selection")
        if isinstance(gates_selection, dict):
            selector_sha = gates_selection.get("selector_sha256")
            selector_path = gates_selection.get("selector_path")
            if isinstance(selector_sha, str) and isinstance(selector_path, str):
                # The selector is a programme-level file outside the design
                # root — no session confinement applies, only the hash pin.
                selector_file = Path(selector_path)
                if (
                    not selector_file.is_file()
                    or file_sha256(selector_file) != selector_sha
                ):
                    raise ValueError("gate selector changed after the recorded validation; re-record the result")

    def _inside(
        self,
        root: Path,
        value: str,
        label: str,
        *,
        allow_missing_leaf: bool = False,
    ) -> Path:
        candidate = Path(value).expanduser()
        if not candidate.is_absolute():
            candidate = root / candidate
        try:
            relative_managed_path(
                candidate, root, allow_missing_leaf=allow_missing_leaf
            )
        except (OSError, ValueError) as exc:
            raise ValueError(f"{label} must remain inside the design session") from exc
        return validate_managed_path(
            candidate, allow_missing_leaf=allow_missing_leaf
        ).path

    @staticmethod
    def _load_gate_module(script_path: Path, module_name: str) -> Any:
        import importlib.util

        spec = importlib.util.spec_from_file_location(module_name, script_path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"could not load gate module from {script_path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def _run_one_gate(
        self,
        root: Path,
        gate_module: Any,
        manifest: Mapping[str, Any],
        *,
        name: str,
        input_path: Path | None,
        result_name: str,
    ) -> dict[str, Any]:
        """Run one programme gate (D1b/D2b semantics).

        No configured input  -> "gate_not_configured" (confirm treats as failure)
        evaluate() PASS      -> "passed"
        evaluate() FAIL      -> "gate_rejected" (recorded as evidence)
        """
        if input_path is None:
            return {
                "status": "gate_not_configured",
                "input_sha256": None,
                "result_relative_path": None,
                "result_sha256": None,
                "findings": [],
            }
        input_data = json.loads(input_path.read_text(encoding="utf-8"))
        # Clash contracts are templates: basis_sha256 null means "bind to the
        # model being validated". The session stamps an instance with the
        # manifest's model SHA-256 into the session-controlled validation dir
        # and evaluates against the instance — the template (programme intent,
        # DEC/AN references) stays untouched, and both hashes are pinned so
        # confirmation detects intent drift AND evidence drift.
        instance_relative_path: str | None = None
        instance_sha256: str | None = None
        if (
            name == "clash_matrix"
            and input_data.get("basis_sha256") is None
        ):
            manifest_sha = (manifest.get("source") or {}).get("sha256")
            if not isinstance(manifest_sha, str):
                return {
                    "status": "gate_rejected",
                    "input_sha256": file_sha256(input_path),
                    "result_relative_path": None,
                    "result_sha256": None,
                    "findings": ["manifest carries no source sha256 to bind the contract to"],
                }
            instance_data = dict(input_data)
            instance_data["basis_sha256"] = manifest_sha
            instance_data["stamped_from_template_sha256"] = file_sha256(input_path)
            instance_path = root / "validation" / "clash_contract_instance.json"
            instance_path.write_text(
                json.dumps(instance_data, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            instance_relative_path = instance_path.relative_to(root).as_posix()
            instance_sha256 = file_sha256(instance_path)
            evaluate_input = instance_data
        else:
            evaluate_input = input_data
        result = dict(gate_module.evaluate(manifest, evaluate_input))
        result["manifest_sha_source"] = (manifest.get("source") or {}).get("sha256")
        result["gate_input_sha256"] = file_sha256(input_path)
        result_path = root / "validation" / result_name
        result_path.write_text(
            json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        return {
            "status": "passed" if result.get("status") == "PASS" else "gate_rejected",
            "input_sha256": file_sha256(input_path),
            "contract_instance_relative_path": instance_relative_path,
            "contract_instance_sha256": instance_sha256,
            "result_relative_path": result_path.relative_to(root).as_posix(),
            "result_sha256": file_sha256(result_path),
            "findings": list(result.get("findings") or []),
        }

    def _resolve_gate_inputs(self, design_id: str) -> dict[str, Any]:
        """Per-design gate selection (DEC-070 §4 path (b), GateSelector/v1).

        Resolution order, first match wins:
          1. explicit settings.mass_budget_path / clash_contract_path
             (MECH_DESIGN_MASS_BUDGET_PATH / MECH_DESIGN_CLASH_CONTRACT_PATH)
          2. a GateSelector/v1 mapping whose "design_id" equals this session's
             design_id exactly
          3. nothing configured -> gates record "gate_not_configured"

        Fail-closed: a configured selector that is missing, unparsable, wrong
        schema, or carries duplicate design_ids RAISES — a silently ignored
        selector would degrade active gates to "not configured" while the
        operator believes they are on (forbidden by the D2b ruling).
        Relative mapping paths resolve against the selector file's directory.
        """
        selection: dict[str, Any] = {
            # Paths stored as strings: this block is pinned into design.json
            # state and must stay JSON-serializable.
            "mass_budget_path": (
                str(self.settings.mass_budget_path) if self.settings.mass_budget_path else None
            ),
            "clash_contract_path": (
                str(self.settings.clash_contract_path) if self.settings.clash_contract_path else None
            ),
            "selection_source": (
                "explicit" if (self.settings.mass_budget_path or self.settings.clash_contract_path) else "none"
            ),
            "selector_path": None,
            "selector_sha256": None,
        }
        if selection["selection_source"] == "explicit":
            return selection
        selector_path = self.settings.gate_selector_path
        if selector_path is None:
            return selection
        if not selector_path.is_file():
            raise RuntimeError(
                f"MECH_DESIGN_GATE_SELECTOR_PATH is set but the selector file is missing: {selector_path}"
            )
        try:
            selector = json.loads(selector_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"gate selector file is not valid JSON: {selector_path}") from exc
        mappings = selector.get("mappings")
        schema = selector.get("schema_version")
        if schema != "GateSelector/v1" or not isinstance(mappings, list):
            raise RuntimeError(
                f"gate selector must be GateSelector/v1 with a mappings list: {selector_path}"
            )
        seen: set[str] = set()
        for mapping in mappings:
            if not isinstance(mapping, dict):
                raise RuntimeError(f"gate selector mapping is not an object: {selector_path}")
            mapped_id = str(mapping.get("design_id") or "").strip()
            if not mapped_id or mapped_id in seen:
                raise RuntimeError(
                    f"gate selector mapping has a missing or duplicate design_id: {mapped_id or '<empty>'}"
                )
            seen.add(mapped_id)
        if design_id not in seen:
            return selection
        for mapping in mappings:
            if str(mapping.get("design_id") or "").strip() != design_id:
                continue

            def _mapped_path(key: str) -> Path | None:
                raw = str(mapping.get(key) or "").strip()
                if not raw:
                    return None
                path = Path(raw).expanduser()
                if not path.is_absolute():
                    path = selector_path.parent / path
                if not path.is_file():
                    raise RuntimeError(
                        f"gate selector maps design '{design_id}' {key} to a missing file: {path}"
                    )
                return path

            selection["mass_budget_path"] = (
                str(_mapped_path("mass_budget")) if _mapped_path("mass_budget") else None
            )
            selection["clash_contract_path"] = (
                str(_mapped_path("clash_contract")) if _mapped_path("clash_contract") else None
            )
            selection["selection_source"] = "selector"
            selection["selector_path"] = str(selector_path)
            selection["selector_sha256"] = file_sha256(selector_path)
            break
        return selection

    def _run_programme_gates(
        self, root: Path, model: Path, model_sha256: str, design_id: str
    ) -> dict[str, Any]:
        """P0-2/P1-2 wiring: extract the manifest, run both gates in-process.

        The manifest extractor runs under the freecadcmd trust chain; the two
        gates are pure JSON evaluators and run in-process. The manifest must
        pin the exact model hash under the session lock — any mismatch fails
        the whole record operation. Gate inputs resolve per design
        (explicit env paths first, then a GateSelector/v1 mapping, see
        _resolve_gate_inputs). When neither gate input is configured the
        extraction is skipped entirely (nothing to gate) and both gates record
        "gate_not_configured"; confirmation still refuses such a session.
        """
        selection = self._resolve_gate_inputs(design_id)
        not_configured = {
            "status": "gate_not_configured",
            "input_sha256": None,
            "result_relative_path": None,
            "result_sha256": None,
            "findings": [],
        }
        if (
            selection["mass_budget_path"] is None
            and selection["clash_contract_path"] is None
        ):
            return {
                "manifest_relative_path": None,
                "manifest_sha256": None,
                "gate_selection": selection,
                "mass_budget": dict(not_configured),
                "clash_matrix": dict(not_configured),
            }
        budget_path = (
            Path(selection["mass_budget_path"]) if selection["mass_budget_path"] else None
        )
        contract_path = (
            Path(selection["clash_contract_path"]) if selection["clash_contract_path"] else None
        )
        validation_dir = root / "validation"
        manifest_path = validation_dir / "manifest.json"
        self.manifest_extractor(model, manifest_path)
        manifest_read = read_managed_file(manifest_path)
        manifest = json.loads(manifest_read.content.decode("utf-8"))
        source_sha = (manifest.get("source") or {}).get("sha256")
        if source_sha != model_sha256:
            raise RuntimeError(
                "extracted manifest does not pin the recorded model hash"
            )
        gates: dict[str, Any] = {
            "manifest_relative_path": manifest_path.relative_to(root).as_posix(),
            "manifest_sha256": manifest_read.sha256,
            "gate_selection": selection,
        }
        with freecad_scripts_directory() as scripts:
            mass_gate = self._load_gate_module(
                scripts / "mass_budget_gate.py", "mass_budget_gate"
            )
            clash_gate = self._load_gate_module(
                scripts / "clash_matrix_gate.py", "clash_matrix_gate"
            )
            gates["mass_budget"] = self._run_one_gate(
                root,
                mass_gate,
                manifest,
                name="mass_budget",
                input_path=budget_path,
                result_name="mass_budget_result.json",
            )
            gates["clash_matrix"] = self._run_one_gate(
                root,
                clash_gate,
                manifest,
                name="clash_matrix",
                input_path=contract_path,
                result_name="clash_result.json",
            )
        return gates

    def _pin_deliverables(
        self, root: Path, state: dict[str, Any]
    ) -> dict[str, Any]:
        """Pin every declared deliverable to its current content hash.

        Recording never blocks on a missing deliverable (same philosophy as the
        programme gates: record the outcome as evidence, refuse at
        confirmation). A missing artifact is recorded with status "missing".
        """
        block = state.get("deliverables")
        if not isinstance(block, dict):
            block = {"status": "not_recorded", "contract": [], "records": []}
        contract = block.get("contract") or []
        records: list[dict[str, Any]] = []
        for item in contract:
            path = self._inside(
                root,
                str(item["relative_path"]),
                "deliverable path",
                allow_missing_leaf=True,
            )
            delivered = path.is_file() and path.stat().st_size > 0
            records.append(
                {
                    "name": item["name"],
                    "relative_path": item["relative_path"],
                    "sha256": file_sha256(path) if delivered else None,
                    "status": "delivered" if delivered else "missing",
                }
            )
        block["records"] = records
        block["status"] = (
            "not_declared"
            if not contract
            else "delivered"
            if records and all(item["status"] == "delivered" for item in records)
            else "missing"
        )
        state["deliverables"] = block
        return block

    def record_result(
        self,
        *,
        design_id: str,
        model_path: str,
        validation_report_path: str,
        evidence_paths: Sequence[str],
    ) -> dict[str, object]:
        root = self._root_for(design_id, must_exist=True)
        with exclusive_file_lock(root / ".design.lock"):
            state = self._read_state(root)
            model = self._inside(root, model_path, "model_path")
            if model != root / "model.FCStd":
                raise ValueError("model_path must identify the session model.FCStd")
            report_path = self._inside(
                root,
                validation_report_path,
                "validation_report_path",
                allow_missing_leaf=True,
            )
            evidence = [
                self._inside(
                    root, value, "evidence path", allow_missing_leaf=True
                )
                for value in evidence_paths
            ]
            model_read = read_managed_file(model)
            inspect_fcstd_bytes(model_read.content)
            result_status, validation_status, warning = self._check_validation(
                report_path=report_path,
                evidence=evidence,
                model_sha256=model_read.sha256,
            )
            state["model_status"] = result_status
            state["model"]["sha256"] = model_read.sha256
            state["validation"] = {
                "status": validation_status,
                "working_sha256": model_read.sha256,
                "report_relative_path": report_path.relative_to(root).as_posix(),
                "evidence_relative_paths": [
                    path.relative_to(root).as_posix() for path in evidence
                ],
                "warning": warning,
            }
            # P0-2/P1-2 (D1b): gates never block recording — failures are
            # recorded as evidence — but every gate outcome is pinned here and
            # final confirmation requires both gates to have passed.
            gates = self._run_programme_gates(
                root, model, model_read.sha256, design_id=design_id
            )
            state["validation"]["programme_gates"] = gates
            deliverables = self._pin_deliverables(root, state)
            state["final_confirmation"] = {
                "state": "not_confirmed",
                "text": None,
                "model_sha256": None,
                "confirmed_at": None,
            }
            state["lesson_review"] = {
                "status": "not_evaluated",
                "review_relative_path": None,
                "review_sha256": None,
                "warning": None,
            }
            state["updated_at"] = _timestamp()
            self._replace_state(root, state)
            return {
                "schema_version": "DesignResult/v1",
                "design_id": design_id,
                "status": result_status,
                "working_sha256": model_read.sha256,
                "validation_status": validation_status,
                "programme_gates": gates,
                "deliverables": deliverables["records"],
                "warning": warning,
            }

    @staticmethod
    def _check_validation(
        *, report_path: Path, evidence: Sequence[Path], model_sha256: str
    ) -> tuple[str, str, str | None]:
        try:
            report = json.loads(read_managed_file(report_path).content.decode("utf-8"))
        except (
            UnicodeDecodeError,
            json.JSONDecodeError,
            OSError,
            SecureFilesystemError,
        ) as exc:
            return "needs_attention", "incomplete", f"invalid validation JSON: {exc}"
        if not isinstance(report, dict):
            return "needs_attention", "incomplete", "validation report is not an object"
        if report.get("working_sha256") != model_sha256:
            return "needs_attention", "stale", "validation report hash is stale"
        checks = report.get("checks")
        inventory = report.get("fastener_inventory")
        summary = report.get("summary")
        if not isinstance(checks, list) or not isinstance(inventory, list) or not isinstance(summary, dict):
            return "needs_attention", "incomplete", "validation report contract is incomplete"
        if summary.get("fasteners_detected") != len(inventory):
            return "needs_attention", "incomplete", "fastener inventory count is inconsistent"
        for check in checks:
            if not isinstance(check, dict) or any(
                field not in check
                for field in ("id", "validator", "status", "message", "mandatory")
            ):
                return "needs_attention", "incomplete", "validation check contract is incomplete"
            if check.get("mandatory") is True and check.get("status") != "passed":
                return "needs_attention", "failed", "mandatory validation check failed"
        suffixes = {path.suffix.casefold() for path in evidence if path.is_file()}
        if ".md" not in suffixes or ".png" not in suffixes:
            return "needs_attention", "incomplete", "Markdown and PNG evidence are required"
        if any(path.stat().st_size <= 0 for path in evidence):
            return "needs_attention", "incomplete", "validation evidence is empty"
        if report.get("status") != "passed":
            return "needs_attention", "failed", "validation report did not pass"
        return "completed", "passed", None


__all__ = ["DesignSessionService"]
