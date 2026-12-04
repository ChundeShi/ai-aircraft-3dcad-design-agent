# ai-aircraft-3dcad-design-agent

Aircraft-engineering fork of
[Milkdomeda/ai-mechanical-3dcad-design-agent](https://github.com/Milkdomeda/ai-mechanical-3dcad-design-agent)
(v0.8.1, upstream commit `06cc0d6`, Apache-2.0).

This repository carries the deterministic FreeCAD design agent as used by the
**Pentacraft** 1-seater ultralight programme (116 kg regulatory empty-weight
ceiling, CCAR-91 Chapter O), with programme-specific adaptations layered on top
of unmodified upstream code.

## Relationship to upstream

- **Baseline:** upstream `main` at `06cc0d6` is vendored unmodified. Upstream
  is tracked as git remote `upstream`; programme patches are rebased, never
  merged, so the patch series stays replayable.
- **License:** Apache-2.0 (inherited; see LICENSE and THIRD_PARTY_NOTICES.md).

## Programme adaptations (patch series)

Each patch is one focused change with an acceptance test, appended as separate
commits on top of the baseline:

| Patch | Status | Purpose |
|---|---|---|
| P0 mass-budget gate | **implemented** (extractor `0.4.0-pentacraft-p0` + `mass_budget_gate.py`; acceptance: synthetic FCStd, per-solid masses match analytic values, gate fail-closed on unassigned materials) | per-solid material→density table; validation-stage FAIL when declared mass exceeds the sizing-registry budget (116 kg ceiling / REDACTED physical margin) |
| P1 clash-matrix evidence | planned | promote bundled `_bbox_gap`/`_bbox_overlap_volume` to an N×N exact `common().Volume` matrix; undeclared interference fails validation; every intended contact must cite a DEC/AN reference |
| P2 TechDraw evidence lane | planned | `resources/freecad/draw_sheet.py` — generate dimensioned TechDraw pages (`DrawViewDimension`/`Annotation`/`Balloon`) from the validated model, bound to the same SHA-256 evidence |
| P3 product-family config | planned | `pentacraft` product family: part list, material table, fastener contracts, known-answer cases (file-based; no PostgreSQL dependency) |

Patch P1 implementation note: the raw material (`_bbox_gap`,
`_bbox_overlap_volume`) already exists in
`src/mechanical_design_agent/resources/freecad/extract_model_manifest.py`;
the patch adds matrix emission and the intended-contact contract.

Deliberately **out of scope**: aerodynamics (handled by a sibling OpenVSP/BEMT
lane — aero evidence does not fit the SHA-256-bound FCStd evidence model), and
the PostgreSQL/Neo4j knowledge backend (file-based product families instead).

## Methodology context

This agent operates under the Evolutionary Engineering (EE) methodology —
see the companion repository [ChundeShi/EE](https://github.com/ChundeShi/EE)
(white paper v1.1, incl. Axiom 11 Decision Closure). Boundary in force: the
agent is an execution/evidence lane; sizing, mass ledger and regulatory checks
remain authoritative in the programme's sizing registry and `verify_chain`.
