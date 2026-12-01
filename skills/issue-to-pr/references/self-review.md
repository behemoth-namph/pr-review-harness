# Reviewing the harness's own implementation

Used by `pr-code-reviewer` and `pr-finding-verifier` when the issue-to-pr skill reviews what its own developer agents wrote.
Everything in `review-lenses.md` still applies; this file only says what is different.

## What you are looking at

- The SHA is an **unreferenced snapshot commit** of the working tree (tracked + untracked files). Read it with
  `git show <sha>:path` / `git grep -n ... <sha> -- ...` exactly as you would read a PR head. The working tree may already be
  different; do not read it.
- `pr.json` is synthetic. Its `body` is the **plan the user approved**: acceptance criteria, declared assumptions, out-of-scope
  items, chosen precedents. Treat declared assumptions and out-of-scope items like decisions of the spec owner: they are not
  defects. If an assumption contradicts the spec, report it as `spec-mismatch` and quote both.
- There is no author to ask. Every finding must be actionable by a developer without asking anyone. If a point needs a human
  decision (unclear spec, a trade-off), put it in `scope_notes` as "needs decision"; do not make it a finding.

## What matters more than in a colleague's PR

1. **Did it build what was asked, and only that?** Unrequested validation, callbacks, DB constraints, rescues, states,
   columns or UI are `scope` findings (MEDIUM), even when they look sensible. Missing requirement parts are `spec-mismatch`.
2. **Did it follow precedent?** If the repository already solves the same kind of problem one way and the change solves it
   another way, that is a `convention` finding. Quote the precedent (`file:line`).
3. **Tests that really test.** A test that would still pass if the change were reverted is a `test` finding (MEDIUM). Missing
   failure-path tests for new logic: MEDIUM.
4. **Every layer touched.** A new field/type/enum value that is handled in some layers but not all (types, query documents,
   mapping functions, forms, serializers, specs, docs) is a `bug` or `spec-mismatch` finding.

Do not report: style the linters already enforce, taste, "could also add …" suggestions outside the spec.

## The `adversarial` route (third independent pass)

Act as an attacker and as a careless operator, not as a reader. For each changed entry point (resolver, mutation, controller,
job, CSV/API import, page):

- **Tenant/ownership boundaries:** can a user of one tenant/organisation/project read or change another's data through it?
  Where does the code take the acting user and the target record from — the session, or an ID sent by the client?
- **Authorisation:** is the same permission check present as on sibling endpoints/buttons?
- **Input:** nil, empty, zero, negative, max length, duplicated, wrong type, unexpected enum value, very large lists.
- **Re-runs and partial failure:** job retried, double submit, transaction rolled back after a side effect (enqueue, mail,
  external call), concurrent updates.
- **Leaks:** personal data or secrets in responses, error messages, logs, audit records.

Report only what you can trace to a concrete `failure_scenario` at the SHA. Still return `coverage` for every requirement
(a short rating is enough on this route).
