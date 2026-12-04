# WIRING-P0-2-P1-2 — Session wiring plan for the P0/P1 gates

**Status**: RESOLVED AND IMPLEMENTED 2026-12-04 — D1–D4 adopted with the
recommended options (D1b soft-record + confirm hard wall, D2b unconfigured =
not a pass, D3 hash re-check only, D4 registry export). Implementation:
`_run_programme_gates` / `_run_one_gate` / `_require_gates_passable` in
`design_session.py`; `mass_budget_path`/`clash_contract_path` on
`DesignSettings` via `MECH_DESIGN_MASS_BUDGET_PATH` /
`MECH_DESIGN_CLASH_CONTRACT_PATH`; tests `tests/test_design_session_gates.py`
(7 cases). When neither gate input is configured the manifest extraction is
skipped and both gates record `gate_not_configured` — confirmation still
refuses such a session. See JOURNAL 2026-12-04 wiring entry.
**Author**: supporting engineer, 2026-12-04
**Grounding**: line numbers below were verified against the vendored tree at
`d811bc4` and guided the implementation; the code is authoritative now.

## 1. Where the seams are (verified)

| Mechanism | Location | Role in wiring |
|---|---|---|
| `DesignSessionService.record_result` | `design_session.py:704` | The binding point: pins `model.FCStd` hash, checks the validation report + evidence, writes `state["validation"]`. **Gates go here.** |
| `DesignSessionService.confirm` → `_require_confirmable` | `design_session.py:506` | Final confirmation gate. **Second enforcement point.** |
| `get()` stale logic | `design_session.py:446-476` | Model hash change → `validation.status = "stale"`. Already covers post-validation edits; **no new code needed**. |
| `run_freecad_script` | `freecad_runner.py:84` | Already solves freecadcmd argv pinning (`sys.argv` + bounded exec — the same pattern P2 acceptance rediscovered), requires SHA-pinned freecadcmd (`self.settings.freecadcmd_sha256`, already wired for seed/normalize). **Reuse as-is; do not subprocess directly.** |
| Session-controlled directory | `record_result` via `_inside(root, …)` | Gate outputs (manifest, results) land under `<root>/validation/` — already an evidence stage. |
| Evidence prefix channel | `MECHANICAL_DESIGN_MASS_BUDGET_V1 ` / `MECHANICAL_DESIGN_CLASH_GATE_V1 ` / `MECHANICAL_DESIGN_DRAWING_EVIDENCE_V1 ` | Gate results parse from stdout OR from the JSON side-channel files the gates already write; use the files (stdout is contaminated by freecadcmd progress noise). |

Key insight: the session already runs freecadcmd twice with full trust-chain
(`_create_seed_with_freecad`, `_normalize_source_with_freecad`). Adding two more
`run_freecad_script` calls in `record_result` reuses that entire trust machinery.

## 2. P0-2 — mass budget gate in the session

Flow inside `record_result` (after `_check_validation`, before `_replace_state`):

```
1. manifest = run_freecad_script(extract_model_manifest.py, [model.FCStd, <root>/validation/manifest.json])
2. result   = run_freecad_script(mass_budget_gate.py, [<root>/validation/manifest.json, budget.json, <root>/validation/mass_budget_result.json])
3. result.status == "PASS" → append result path to evidence_relative_paths
   result.status == "FAIL" → decision D1 (below)
4. pin in state: mass_budget = {budget_sha256, result_relative_path, parser_version}
```

Programme input: `budget.json` (MassBudget/v1 — schema already shipped in P0).
Location: new workspace-bootstrap setting `programme.mass_budget_path` (workspace-level,
not per-session). The session pins `budget_sha256` into `state["validation"]` — any
budget edit invalidates recorded validations (fail-closed against silent ledger edits),
re-`record_result` picks up the new hash.

## 3. P1-2 — clash matrix gate in the session

Identical flow, second script call:

```
2b. result = run_freecad_script(clash_matrix_gate.py, [manifest.json, contract.json, <root>/validation/clash_result.json])
3b. same PASS/FAIL handling; pin clash_contract_sha256 + result path
```

Programme input: `contract.json` (ClashContract/v1 — shipped in P1), authored by the
primary engineer from the DEC/AN record. Supporting tool offered alongside: a
`clash_contract_scaffold.py` generator that reads a manifest and emits a contract
skeleton with `reference: null` for every contact/interference pair — the primary
engineer fills references; the gate rejects null references, so the scaffold cannot
be flown as-is (safety by schema, not by trust).

## 4. Decision points (need primary engineer sign-off)

| # | Decision | Options | Recommendation |
|---|---|---|---|
| D1 | FAIL semantics at `record_result` | (a) hard block — raise, nothing recorded; (b) soft — record `validation.status = "gate_rejected"` with findings, block at `confirm` | **(b)**. Records the failure as evidence (auditable, matches fail-closed philosophy of the upstream stale mechanism), and `confirm` becomes the hard wall: `_require_confirmable` extends to require `mass_budget.status == PASS` and `clash.status == PASS` for the same `model_sha256`. |
| D2 | Gate failures in a session with no budget/contract configured | (a) skip silently; (b) record `status = "gate_not_configured"` and treat as FAIL at confirm | **(b)**. A missing budget is not a pass — silent skip would reopen the REDACTED blind spot exactly when the ledger is absent. |
| D3 | Gate re-run on `confirm` | none needed if confirm checks recorded gate results against the still-current model hash | Confirm re-checks hashes (model + budget + contract); re-running freecadcmd there is unnecessary and slows the hot path. |
| D4 | Budget file provisioning | who exports `MassBudget/v1` from the sizing registry, and where it lives | Primary engineer owns content + export; supporting engineer owns schema conformance tooling (already shipped). First real budget: mast / hub / blade set (AUDIT-AGENT-PATCHES §5.3). |

## 5. What changes, concretely (implementation sketch, ~1 day)

1. `design_session.py`: new `_run_programme_gates(root, model_sha256)` helper called
   from `record_result`; `_require_confirmable` gains the two gate-status checks (D1b/D2b);
   `state["validation"]` gains `mass_budget` and `clash_matrix` sub-dicts (hashes + result paths).
2. `workspace_bootstrap.py`: `programme.mass_budget_path` / `programme.clash_contract_path`
   settings (optional paths; absence = D2b behavior).
3. `server.py`: `design_status` output already surfaces `validation` — extend with gate
   summaries (no new tool; keeps the MCP surface stable).
4. Tests: `tests/test_design_session_gates.py` — 6 cases (pass both, mass FAIL,
   clash FAIL, unconfigured, budget-hash drift, stale-after-edit via `get()`).
5. No resource-script changes → no packaging re-pin. `extract_model_manifest.py` stays `0.5.0-pentacraft-p1`.
6. JOURNAL + PENTACRAFT.md wiring-note update at merge.

## 6. Explicit non-goals

- No gate execution inside `get()` or `design_start` (hot paths; stale logic suffices).
- No P2 draw_sheet wiring in this step — drawing generation is per-sheet work, not a
  session gate; it stays a standalone evidence tool until the primary engineer wants
  sheets bound into `record_result` evidence lists (same pattern, trivial to add later).
- No auto-generation of budgets or contracts from the registry inside this repo — the
  registry stays the single knowledge authority; only schemas and hashes cross the boundary.

## Amendment note (2026-12-04, DEC-068 §5.6)

The wiring commits (a3d4bd8, 7276b48) and any future session-wiring commit
are recorded as governed by DEC-068 ("programme gates ratified") and its
Amendment 1: budget/contract content authored only by the primary engineer
from the registry/DEC path (agent may assemble verbatim ledger-row
proposals); every wiring commit touching gate evaluation semantics must
reference the governing DEC in its message. This note satisfies that rule
for a3d4bd8/7276b48 retroactively.
