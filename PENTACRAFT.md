# ai-aircraft-3dcad-design-agent

Aircraft-engineering fork of
[Milkdomeda/ai-mechanical-3dcad-design-agent](https://github.com/Milkdomeda/ai-mechanical-3dcad-design-agent)
(v0.8.1, upstream commit `06cc0d6`, Apache-2.0).

This repository carries the deterministic FreeCAD design agent as used by the
**Pentacraft** 1-seater ultralight programme, with two separate empty-weight ceilings: **programme-private ceiling regulatory** (CCAR-91 Ch. O;
REDACTED empty, REDACTED spare) and **programme-private ceiling physical** (REDACTED
empty, REDACTED spare). Programme-specific adaptations are layered on top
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
| P0 mass-budget gate | **implemented, unwitnessed** -- the only acceptance harness is `tmp/p0_fixture/` (untracked, no repo test, no `runtime-patches/` file); see `docs/audit/ADOPT-AGENT-PATCHES-2026-12-04.md` -- (extractor `0.4.0-pentacraft-p0` + `mass_budget_gate.py`; acceptance: synthetic FCStd, per-solid masses match analytic values, gate fail-closed on unassigned materials) | per-solid material→density table; per-component FAIL against the sizing-registry budget. `overall` is the sum of the assessed component budgets, NOT a whole-aircraft ceiling -- the REDACTED spare belongs to the programme-private ceiling physical ceiling, the REDACTED spare to the programme-private ceiling regulatory one |
| P1 clash-matrix evidence | **implemented, unwitnessed** -- same gap as P0: synthetic 4-part fixture only, no repo test, no patch file -- (extractor `0.5.0-pentacraft-p1` + `clash_matrix_gate.py`; acceptance: 4-part synthetic fixture — interference 12283.696986 mm³ matches the analytic circular-segment value exactly, contact pairs detected at 0 mm, 8 gate scenarios incl. undeclared interference/contact, exceeds-allowance, stale contract, basis-SHA mismatch all fail-closed) | exact `common().Volume`/`distToShape` matrix over bbox-overlapping or near-touching pairs; undeclared interference fails; every intended interface declared in a `ClashContract/v1` file citing a DEC/AN reference; contract bound to the model SHA-256 |
| P2 TechDraw evidence lane | **implemented** (`resources/freecad/draw_sheet.py`; acceptance: 6 scenarios — true-PASS dims measure 100/50/100 exactly and survive reopen, Edge99 out-of-range reference caught via getEdgeByIndex (TechDraw would silently measure 0.0), basis mismatch, no-dimensions, output==source all FAIL; source FCStd byte-identical after generation) | native TechDraw pages: DrawViewPart views, DrawViewDimension objects live-linked to view geometry (getRawValue, no static text), annotations, balloons; DrawingSpec/v1 → DrawingEvidence/v1 bound to model SHA-256; source opened read-only, sheet saveAs'd to a new self-contained FCStd |

Wiring note: P0/P1 gates and the P3 family loader are standalone evidence
tools; wiring them into the design-session validation stage is the primary
engineer's call (mass/clash work resumption) and is deliberately not done
here.

**UPDATE 2026-12-04 (later the same day): the wiring IS now implemented.**
D1–D4 resolved with the recommended options; see WIRING-P0-2-P1-2.md header.
Configure via `MECH_DESIGN_MASS_BUDGET_PATH` / `MECH_DESIGN_CLASH_CONTRACT_PATH`
(Absolute paths to a MassBudget/v1 and ClashContract/v1 file). Unconfigured
gates record `gate_not_configured` and block final confirmation; failures
record `gate_rejected` as evidence and block confirmation; edits to the
budget/contract/manifest after recording block confirmation on hash re-check.

**UPDATE 2026-12-04 (programme inputs live + gate CLI fix).** Real programme
files authored from the sizing registry (basis
`sizing-registry@<pin>`, state 2026-12-04) and DEC-060/DEC-061:
`the programme Mechanical tree/docs/gates/mass_budget_rotor_group.json`
(rotor-group scope: MAST REDACTED, ROTOR_HEAD_FORK REDACTED,
MAST_ADAPTER_SKIRT_SEAT REDACTED, BLADE_L/R REDACTED;
overall = exact sum REDACTED g — margins stay in the ledger) and
`clash_contract_rotor_group.json` (TEMPLATE with `basis_sha256: null`:
MAST↔skirt seat per DEC-061, BLADE_L/R↔ROTOR_HEAD_FORK per DEC-060).
Template→instance binding: the session stamps `basis_sha256` = the manifest's
model SHA-256 into `validation/clash_contract_instance.json` at record time
and evaluates against the instance; template and instance hashes are both
pinned, so intent drift AND evidence drift block confirmation. Gate CLI bug
fixed (both gates wrote their output file only when given 4+ argv tokens;
now `MANIFEST INPUT [OUTPUT]` writes at 3) — pins re-pinned. End-to-end
witness on the real `dw104-spar-pilot/model.FCStd` (sha 0e6d782a2aefb22c…,
source byte-identical after): manifest extracted under the freecadcmd trust
chain, both gates ran and failed CLOSED with correct findings — SparTube has
no Material property assigned (unassigned), budgeted rotor-group components
absent (scope mismatch, rotor-group FCStd does not exist yet), all 3 contract
pairs absent from the matrix (stale). Launcher env: source
`Mechanical/toolchain/gates.env` before starting the agent.
| P3 product-family config | **implemented** (`product_family_file.py` loader + `resources/config/product_families/pentacraft.json`; acceptance: 8 pytest cases — valid/invalid/malformed fail-closed, pentacraft family loads with the 5 registered material keys, parts cite sizing-registry refs only, contracts cite DEC/AN refs only) | file-based family config (no PostgreSQL): identity, registered material baselines, part list with mass-budget pointers (never values), interface contracts citing DEC/AN, known-answer case pointers |

Patch-series baseline note: the upstream script-pin test
(`tests/test_freecad_packaging.py::EXPECTED_SCRIPTS`) is re-pinned by each
patch that changes a packaged script (P0/P1 re-pinned `extract_model_manifest.py`
and added `mass_budget_gate.py`/`clash_matrix_gate.py`; P2 added `draw_sheet.py`).

Freecadcmd invocation note (discovered during P2): freecadcmd treats every
command-line token as a file to process, so resource scripts take exactly one
argument (draw_sheet.py: a DrawingJob/v1 bundle), or are driven through a
runpy wrapper that pins `sys.argv` (upstream `tests/fea_native_probe.py`
pattern). Nested freecadcmd (subprocess inside freecadcmd) is unreliable —
acceptance drivers run as plain python3.

Deliberately **out of scope**: aerodynamics (handled by a sibling OpenVSP/BEMT
lane — aero evidence does not fit the SHA-256-bound FCStd evidence model), and
the PostgreSQL/Neo4j knowledge backend (file-based product families instead).

## Methodology context

This agent operates under the Evolutionary Engineering (EE) methodology —
see the companion repository [ChundeShi/EE](https://github.com/ChundeShi/EE)
(white paper v1.1, incl. Axiom 11 Decision Closure). Boundary in force: the
agent is an execution/evidence lane; sizing, mass ledger and regulatory checks
remain authoritative in the programme's sizing registry and `verify_chain`.
