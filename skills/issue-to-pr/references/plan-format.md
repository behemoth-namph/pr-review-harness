# The implementation plan (`<ws>/plan.md`)

Written in P1 from the `impl-planner` output, shown to the user for approval, then used as the "PR description" the reviewers
read. Keep it short enough to read in two minutes.

## Sections (in this order)

```markdown
# <title>  (Issue #N | prompt)

## Goal
One or two sentences: what changes for whom.

## Acceptance criteria
- [ ] AC1 (R1, R3) <observable, checkable condition: input/state -> expected result>
- [ ] AC2 (R2) ...

## Out of scope
- <item> — <source: issue boundary / decision / declared by plan>

## Assumptions (declared, not asked)
- A1 <assumption> — why it does not change the result much

## Design
- Layers: backend / <front> / ... (and the order, if one depends on another)
- Precedent followed: <existing feature> (`path:line`) — what is copied from it
- Files: <path> — <what changes>   (new files marked NEW)

## Tests
- <spec/test file> — happy path: ..., failure path: ...
- E2E: yes/no — why

## Evidence for the reviewer
- E1 (AC1) screen — <front> `<route>`: <state shown, data needed> — before/after
- E2 (AC2) output — <what real output proves the criterion, e.g. the CSV generated for a derived design>

## Base branch
<base> — why (default from config, or the parent issue's branch)

## Open questions (must be answered before implementing)
- Q1 <question> — option a / option b, and what each changes
```

## Rules

- **Every acceptance criterion maps to spec requirement ids**, and every requirement is covered by at least one criterion or listed
  under out of scope with its source. A criterion must be checkable by a test or by reading code; "works correctly" is not one.
- **No requirement invented.** If the plan needs something the spec does not say (a validation, a new state, a column), it is an
  open question, not a design decision. (Unrequested additions are the most common review complaint.)
- **Ask or assume:** ask only when the two plausible readings lead to clearly different code or data (schema, public API,
  user-visible behaviour, money). Otherwise declare an assumption and continue. Never stack many multiple-choice questions;
  three questions is already a lot.
- **Precedent before design:** name the existing code the change imitates. If none exists, say so explicitly.
- **Spec not agreed** (new model/major feature with unresolved points or pending decisions in the spec) → do not plan the
  implementation; tell the user what has to be settled on the issue first.

## Evidence (checked by `plan-gate`, captured in P8, rendered into the PR by `pr-body`)

What a reviewer needs to see to trust each acceptance criterion without running the code. Return it as `evidence[]`:
- `screen` — one screen in the state the criterion describes: `front`, `route`, `state` (data / precondition), `before: true`
  when an existing screen changes (the harness also captures it on the base code).
- `flow` — several steps of a user flow: `front`, `steps[]` (each step = one screenshot).
- `output` — backend behaviour shown by its real output (generated CSV/PDF metadata, GraphQL response, job result, record
  before/after), not by the test run. Use it whenever an acceptance criterion says "same as before" or "produces X".
A change to a layer in `config.evidence.screenLayers` needs at least one `screen` or `flow` item. A plan with slices and no
evidence must say why in `evidence_none_reason` (e.g. docs only). Check logs (RSpec, lint, tsc) are added by the harness;
do not list them.

## Spec items (checked by `impl_tools.py plan-gate`)

Every `conflicts[i]` (C1..), `unresolved[i]` (U1..) and `pending_decisions[i]` (PD1..) of spec.json gets exactly one entry:

| `disposition` | Allowed for | `ref` | Meaning |
|---|---|---|---|
| `settled` | C only | — | The spec already names the winning source; `reason` says which and why |
| `assumption` | non-core | `A<n>` | Either reading gives about the same code; declared in "Assumptions" |
| `out_of_scope` | non-core | — | Belongs to another issue/PR; `reason` names it |
| `question` | any | `Q<n>` | The user must answer before implementing |
| `blocked` | any | — | Only the spec owner can decide, on the issue; nothing is planned until then. Needs `draft` and `blocked_reason` |

`core: true` (different schema, public API, user-visible behaviour, money or data depending on the reading; when in doubt, core)
allows only `question` or `blocked`. An answer counts only with `answered_by: "user"`: the orchestrator never answers for the user,
not even in a local-only run. The gate renders the table to `spec-items.md` (shown at checkpoint 1) and the drafts of unanswered
questions and blocked items to `issue-questions.md` (the user posts them; the harness never does).
