# ai-aircraft-3dcad-design-agent

Aircraft-engineering fork of
[Milkdomeda/ai-mechanical-3dcad-design-agent](https://github.com/Milkdomeda/ai-mechanical-3dcad-design-agent)
(v0.8.1, upstream commit `06cc0d6`, Apache-2.0).

This repository carries the deterministic FreeCAD design agent as used by the
**Pentacraft** 1-seater ultralight programme. Programme mass ceilings, budgets
and design values are shown **by reference** (the product-family file cites the
sizing registry and decision log rather than asserting REGULATED/DERIVED values
itself — a tool-design principle, not a confidentiality mandate: per Governor
ruling 2026-12-05 this repository is an open tool and is not treated as
confidential). Enriching these docs with the referenced values is at the
primary engineer's discretion. Programme-specific adaptations are layered on
top of unmodified upstream code.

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
| P0 mass-budget gate | **implemented, unwitnessed** -- the only acceptance harness is `tmp/p0_fixture/` (untracked, no repo test, no `runtime-patches/` file); see `docs/audit/ADOPT-AGENT-PATCHES-2026-12-04.md` -- (extractor `0.4.0-pentacraft-p0` + `mass_budget_gate.py`; acceptance: synthetic FCStd, per-solid masses match analytic values, gate fail-closed on unassigned materials) | per-solid material→density table; per-component FAIL against the sizing-registry budget. `overall` is the sum of the assessed component budgets, NOT a whole-aircraft ceiling -- the spare margins belong to the two programme-private (physical / regulatory) ceilings |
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
`sizing-registry@<pin>`, state 2026-12-04; value details programme-private) and DEC-060/DEC-061:
the programme workspace's `Mechanical/docs/gates/` directory holds
`mass_budget_rotor_group.json` (rotor-group scope: MAST, ROTOR_HEAD_FORK,
MAST_ADAPTER_SKIRT_SEAT, BLADE_L/R — per-component limits are
programme-private; overall = exact component sum — margins stay in the ledger) and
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

### Surrogate coverage rule (design rule, not yet implemented)

No predictive/ML surrogate may enter the analysis chain without an explicit
**coverage envelope** — the DOE domain or historical-simulation range it was
fitted on — recorded with the surrogate. A query outside that envelope must be
**refused**, not extrapolated, matching the fail-closed semantics of the
programme gates. Two consequences worth stating now, before any surrogate is
proposed: (i) deterministic analyses stay the default and the only admissible
evidence; (ii) a surrogate may shorten a study loop but may never stand in for
a gate verdict. Industrial practice already treats model coverage as a marketed
caveat (e.g. SimScale Physics AI predicting "within the model's coverage"), so
the rule is alignment, not novelty.

Second rule, same source: work is delegated to the agent as **contracts, not
prompts** — a named input artifact, a named output artifact, and a verifiable
check. The design session now wires the output half as well: `start(...,
deliverables=[{"name", "relative_path"}])` declares the contract, recording pins
each artifact's SHA-256 (a missing artifact is recorded, never silently
ignored), and final confirmation refuses a missing or drifted deliverable.
Recording never blocks; confirmation does — the same split as the gates.

## DEC-068 §5 correction round (2026-12-04)

Primary-engineer DEC-068 ("programme gates ratified") + Amendment 1 audited the
gate wiring and the programme budget/contract files. Six corrections assigned to
the tool lane; all six implemented in this commit:

1. §5.1/§5.2 — primary-engineer guide: corrected commit list, real repo-root
   paths for gate CLIs, working pytest invocation (PYTHONPATH=src, dep-heavy
   modules excluded — mcp/psycopg collection errors are pre-existing env gaps).
2. §5.3 — density-table provenance re-annotated: alloy values are ASM Metals
   Handbook figures ASSEMBLED by the tool lane (not verbatim registry rows);
   every declared mass is "DERIVED from ASSIGNED" (gate-delta use only, never a
   mass record); exact table/page backfill pending.
3. §5.4 — alias table narrowed: raw-alloy aliases ("6061T6"/"4130"/"7075T6")
   and over-broad aliases ("TITANIUM", "CFRPQI") removed. programmes models must
   use the canonical keys (AL6061T6/STEEL4130/AL7075T6/TI6AL4V/CFRPLAMINATE).
   SparTube and the rotor-group parity baseline were re-keyed accordingly
   (SparTube limit unchanged; rotor group re-summed, new sha <pin>).
4. §5.5 — MassBudget/v1 "scope" upgraded to structured {description,
   source_names[]}; the gate fails fast with one precise scope-mismatch finding
   when none of the scoped source_names appear in the manifest (replaces the
   previous N-missing-components noise). Verified: rotor group still PASS
   (programme-private margin), spar-vs-rotor-budget now 1 precise finding.
5. §5.6 — WIRING-P0-2-P1-2.md amended: wiring commits (a3d4bd8/7276b48)
   retroactively referenced to DEC-068; future wiring commits must cite the
   governing DEC in the commit message.
6. Resource-script pins re-pinned for both edited scripts
   (test_freecad_packaging.py EXPECTED_SCRIPTS).

Declared-deliverables leg (added after DEC-070, not part of the six
corrections): `design_start` accepts `deliverables_json` — a list of
`{name, relative_path}` output artifacts declared as part of the design intent.
Recording pins each artifact's SHA-256 and records a missing one as `missing`
(recording never blocks). Final confirmation refuses a missing or drifted
artifact. Absent the declaration, nothing changes for existing sessions; the
declaration participates in session identity, so resuming with a different
contract is rejected as a different intent. Tests:
`tests/test_design_session_gates.py` (pinned/confirmed, missing, drift) and
`tests/test_design_session.py` (unsafe path, duplicates, identity).

Provenance robustness fix (same tool lane): the approved-upstream preflight now
compares the **stored** `remote.origin.url` instead of `git remote get-url`.
The latter applies `url.*.insteadOf` transport rewrites from any config scope,
so a developer who maps `https://github.com/` to SSH failed the assertion even
on a genuine checkout. Content is still pinned by the approved commit SHA and
audited hashes. Regression test:
`test_clean_checkout_ignores_transport_url_rewrites`.

Blade limit station rule (Amendment 1 §7.4): the BLADE_L/R booked ceiling
(value programme-private) is a booked
ceiling, never quotable as available mass; the fold-in DEC draft
(the programme gates directory's DRAFT-dec-blade-solid-foldin.md) is the single reopen
path and awaits primary-engineer signature. gates.env remains a rotor-group
session-scoped operator file until §7.3(a)/(b) is satisfied.

## GateSelector/v1 — per-design budget selection (2026-12-04, DEC-070 §4 path (b))

Governor-authorized implementation of the per-design gate selector anticipated by
DEC-070 §4 ("若实施 (b) 选择器，本 DEC 的维持禁用范围相应收窄至无预算映射的会话"):

- `design_session.py`: `_resolve_gate_inputs(design_id)` — resolution order
  explicit env paths > GateSelector/v1 exact design_id match > none. A configured
  selector that is missing/unparsable/wrong-schema/duplicate-design_id RAISES on
  record (fail-closed; a silently ignored selector would degrade active gates to
  gate_not_configured — forbidden by the D2b ruling). The resolved selection block
  (source, selector path + sha256, resolved file paths) is pinned into
  validation.programme_gates as evidence. Confirm re-resolves and re-checks: gate
  input file hash AND selector file hash — editing the selector (mapping drift)
  invalidates recorded validation, same evidence class as budget/contract edits.
- `config.py`/`bootstrap_runtime.py`: MECH_DESIGN_GATE_SELECTOR_PATH setting.
- Programme file: Mechanical/docs/gates/gate_selector.json (no numbers — pointers
  only; content authority per DEC-068 §5). gates.env now exports ONLY the selector
  env var: rotor-group-parity-baseline resolves via mapping; every other session
  honestly records gate_not_configured. Explicit budget/contract env paths remain
  supported but are single-session overrides (global explicit would force one
  budget onto every session).
- Tests: 5 new selector cases (match/pass, no-match/not-configured + confirm
  refusal, explicit precedence, malformed selector raises, missing mapped file
  raises); suites 29 passed / 1 skipped.
- Witness (real env + real files): rotor-group-parity-baseline → selector source,
  MassBudget/v1 BLADE / overall limits per the DEC-071 folded-in values
  (values programme-private —
  the blade fold-in DEC, renumbered from DEC-069 after a numbering collision
  with the Chief Engineer's DEC-069 mass-record-of-record; see programme
  JOURNAL 2026-12-04);
  dw104-spar-pilot → none.

## PASS→confirm positive witness — DEC-070 §4(b) acceptance closed (2026-12-04)

The negative witness proved the wall rejects; the positive witness proves the
door opens. A witness-only tip-cut blade variant (same build script, beam_len
tip-cut only (shortened beam); declared blade mass ~1% under the AN-097 solid
value (values programme-private);
root clamp pads unchanged so all four DEC-061/AN-075/DEC-060 contact pairs
remain) was run through the identical in-session chain under a new selector
mapping `rotor-group-gates-positive-witness` (same budget/contract files):

- START approved → RECORD completed/passed → SELECTION: selector (sha
  1a3997277f8d after the mapping edit — pin tracked, confirm re-resolves)
- MASS: **passed** — declared overall under the DEC-071 limit
  (programme-private values), 5 components with mass, 0 unassigned, findings empty
- CLASH: **passed** (4 declared contact pairs present in the matrix)
- CONFIRM: **confirmed** — model sha 87264e583529ac46…, evidence .md+.png,
  gate results + manifest + selector hash re-checked at confirm

DEC-070 §4 path (b) is now witnessed in BOTH directions inside real sessions:
gate_rejected→refused (parity baseline envelope) and PASS→confirmed (limit-
conforming variant). Honest scope note: this is gate-machinery acceptance, not
a design claim — the witness model is a tool-lane variant, NOT a design
proposal; the real blade fold-in (DEC-071, ex-DEC-069) and aircraft roll-up remain
primary-engineer territory.

