---
name: issue-to-pr
description: Implement a GitHub issue or a free-text request end to end in the current repository - build one spec from the issue network (or the prompt), plan with the repository's precedents, get the user's approval, implement with tests via developer agents, run the project's lint/type/test/security checks, review the result in independent passes with adversarial verification, fix until clean, capture the evidence a reviewer needs (before/after screenshots of changed screens, real backend output, check logs), then (after a second approval) commit, push and open a Draft PR whose body carries that evidence. Use when the user gives an issue URL / #N and says "implement", "làm issue này", "このIssueを実装して", "fix issue #N", or describes a change and asks to build it and open a PR. Do not use to review someone else's PR (pr-review), for a quick one-line edit the user wants made directly, or to only write a spec/proposal.
---

# Issue to PR: spec → plan → implement → verify → evidence → Draft PR

This skill drives an implementation from an issue (or a prompt) to a Draft PR, with evidence at every step.
`<SKILL_DIR>` is the base directory announced when this skill loads. `<PR_REVIEW_DIR>` is `<SKILL_DIR>/../pr-review`
(same plugin): its collector, spec workflow, agents and references are reused here.

Invoking this skill means the user accepts running `Workflow` and several agents (a typical run: 2–6 agents for the spec,
1 planner, 1–3 developers, 3 reviewers + 1–2 verifiers per finding in round 1, fewer in later rounds, 1 evidence agent).

## Invariant rules (the reason is in brackets)

1. **Two human checkpoints, nothing outward before the second.** Stop after the plan (approval + answers) and before
   `git push` / PR creation. Never comment on issues, never push to the base branch, never open a non-draft PR.
   (The user owns scope and what leaves the machine.)
2. **Spec first.** No implementation without a consolidated spec and an approved plan. Pending decisions on the core of the
   work → stop and say what must be settled on the issue. Every conflict / unresolved / pending point is accounted for in the plan
   and checked by `plan-gate` in code; questions are answered by the user only, never by the orchestrator. (Building on an
   unsettled spec is the costliest rework, and a silently assumed answer is the hardest to find later.)
3. **Only what was asked, the way the repository already does it.** No unrequested validation/callback/constraint/rescue/
   state/column/UI; follow the precedent named in the plan. (The most frequent review complaint in practice.)
4. **Evidence, not claims.** A phase is done only with its evidence: `checks.json` for checks, the review workflow's `pass`
   for review, test output for tests. A check that could not run is "not run", never "passed".
5. **Agents do not own git.** Only this orchestrator switches branches, commits and pushes. Always read `git diff` yourself
   after an agent says it is done.
6. **Bounded loops.** At most `maxFixRounds` (default 3) fix rounds. Same failure twice → stop patching, find the root cause.
   Not converging → stop and hand the user the open items, causes and the decision needed.

## Project configuration

Read from `.claude/issue-to-pr.config.json` in the target repository (all optional; see `examples/issue-to-pr.config.example.json`):

| Field | Purpose |
|---|---|
| `projectContext`, `conventionDocs`, `scopeMarkers`, `reviewFocus` | Given to every agent; `reviewFocus` = extra review lenses for this project |
| `reportLanguage` / `artifactLanguage` | Language of the report to the user (default: the user's) / of commits, PR text and code comments |
| `workspaceRoot` | Run data (default `.claude/planning/issue-to-pr`; must be git-ignored) |
| `refDigits`, `maxFullSources`, `maxTimelinePrs`, `fullDepth` | How far the issue collector follows references |
| `git.*` | `defaultBase`, `remote`, `branchPattern`, `commitPattern`, `aiAttribution` (default false; checked by `attribution-check`), `prTitlePattern`, `prBodyTemplate`, `workingCopyNotes` |
| `layers[]` | `{name, paths, guides, notes, devCommands}`: what each layer is, what to read before touching it, what a developer may run |
| `checks[]` | Deterministic checks run by `impl_tools.py checks` (`paths`, `fileRegex`, `pathRoot`, `cmd` with `{files}`/`{files_csv}`/`{specs}`, `specMap`, `cwd`, `needsService`, `summaryRegex` = the line the PR body shows for the check) |
| `forbiddenCommands` | Commands no agent may run in this repository |
| `e2e` | `{when, instructions}`: when E2E is needed and how this project writes/runs it |
| `evidence` | `screenLayers` (layers whose change needs screen/flow evidence), `specDir` (git-excluded dir for the throwaway evidence spec), `readiness` (command that checks the stack is up), `setup` (commands that start it; run only with consent, P3 rule), `instructions` (how to log in, create data, run), `beforeBlockers` (path regexes that make a "before" impossible, e.g. migrations), `viewport`, `keepData`, `labels` (PR body wording in `artifactLanguage`), `logFilters` (regexes of noise lines dropped from logs; local absolute paths are always replaced) |
| `maxFixRounds` | Default 3 |
| `models` | Per-agent model override, e.g. `{"impl-planner": "opus"}`. Defaults: `impl-planner` = fable; `impl-developer`, `impl-evidence`, `pr-spec-analyst`, `pr-code-reviewer`, `pr-finding-verifier` = opus |

Without a config the generic behaviour applies and `checks` is empty: say in the report that no deterministic check ran.

**Models.** Every agent spawn passes its model explicitly (Agent tool `model`): `config.models.<agent>` if set, otherwise the
default above (the `model:` line of `agents/<agent>.md`). This matters on the fallback to a general agent, which otherwise runs
on the session's model. The review and spec workflows apply the same defaults themselves when given `config`.

## Steps

### P0 Input and workspace

- Input forms: an issue URL, `#N`, `N`, or free text. Free text that names issues (`#N`) is a prompt **plus** those issues.
- **Local-only mode:** when the user says to verify locally / not to create a PR, record `localOnly: true` in `state.json`.
  P0–P8 run as usual (evidence is captured locally); P9 stops after step 2 with `pr-body --local` and writes `result.md`: no
  commit, no push, no upload, no PR. If the user also
  asked you to judge the result yourself, checkpoint 1 may be self-approved **only when `plan-gate` exits 0** (nothing blocked,
  no question waiting for the user); record that in `state.json` and `plan.md`. Exit 2 stops a local run exactly like a real
  one: you never answer the user's questions yourself (an answer counts only with `answered_by: "user"`).
- Write a free-text prompt verbatim to a temp file, then:
  ```bash
  python3 -I <SKILL_DIR>/scripts/impl_tools.py init --issue <N>            # or: --prompt-file <file> [--slug <short_snake>]
  ```
- `resumed: true` → read `state.json` and continue from its `phase` (tell the user where you resume). `git.clean: false` → note
  the dirty files; they matter in P3.
- Record in `state.json` as you go: `phase`, `title`, `base`, `branch`, `round`, approvals, decisions on disputed findings.

### P1 Spec

- **Issue:** collect the issue network, then build the spec with the pr-review workflow in spec-only mode:
  ```bash
  python3 -I <PR_REVIEW_DIR>/scripts/collect_pr_context.py --issue <N> --config .claude/issue-to-pr.config.json --workspace-root <ws>/spec [--extra <local files>]
  ```
  `Workflow` with `scriptPath: <PR_REVIEW_DIR>/scripts/pr-review.workflow.js` and args
  `{ mode: "spec-only", skillDir: "<PR_REVIEW_DIR>", agentNamespace: "pr-review-harness", config, workspace, repo, target, sources, dropped, extra }`
  from the collector's `index.json`.
- **Prompt:** write the spec yourself in the same shape (`summary`, `requirements[{id, text, source: "prompt", authority: "body", status}]`,
  `boundaries`, `constraints`, `conflicts`, `unresolved`, `pending_decisions`). Do not invent requirements the prompt does not
  imply; unclear points go to `unresolved`. Look for an existing issue covering it (`gh issue list --search "<keywords>" --state all`)
  and mention matches; do not merge them in without the user.
- **Dependencies named by label, not number** ("依存: A2", "depends on B1", sibling ids in the parent's table): the collector cannot
  follow them, so they land in `dropped`. Match them against the dropped titles; if the dependency (or its open PR) was not read
  in full, read it yourself (`gh issue view` / `gh pr view`, read-only) and pass it to the spec workflow as an extra source.
- **Candidate base:** if the issue depends on unmerged work, its PR head is the likely base (stacked branches). Note it now; the
  planner must read code at that ref, not at the working tree.
- Save to `<ws>/spec.json`. No requirements → stop and ask. Do not judge here which conflicts / unresolved / pending points are
  core: P2 accounts for every one of them and `plan-gate` stops the run when one must be settled first (rule 2). That way each
  call is written down and shown to the user instead of being made silently.

### P2 Plan → ★checkpoint 1★

Spawn `impl-planner` with `model: "fable"` (or `config.models["impl-planner"]`) (Agent tool; fall back to the bare name, then to a
general agent told to read `<SKILL_DIR>/../../agents/impl-planner.md`, with the same model).
Give it: spec.json, the config (`projectContext`, `conventionDocs`, `layers`, `git.defaultBase`), the **ref to read code at**
(`<remote>/<candidate base>`; the working tree may be on another branch), `REF=<SKILL_DIR>/references`, and the
`artifactLanguage` for the `draft` texts, and the output shape
`{plan_markdown, slices[{id, layer, goal, files[], depends_on[]}], open_questions[{id, question, options[{label, consequence}], source, draft}],
  assumptions[{id, text, why}], spec_items[{id, core, disposition, ref, reason, draft}],
  evidence[{id, kind: screen|flow|output, title, ac[], front, route, steps[], state, before}], evidence_none_reason, e2e_needed, blocked_reason}`.

Save the output as `<ws>/plan.json` and `plan_markdown` as `<ws>/plan.md`, then run the gate:
```bash
python3 -I <SKILL_DIR>/scripts/impl_tools.py plan-gate --ws <ws>
```
- **Exit 1 (invalid):** a spec item is missing, a core item was assumed away, an open point was marked `settled`, a question has
  no options/draft. Send the gate's `errors` back to the planner (at most twice, then show the user). Never edit plan.json to
  pass the gate.
- **Exit 2 (blocked / needs-answers):** stop. Show the user `<ws>/spec-items.md` (every conflict / unresolved / pending point and
  how the plan handles it), the questions with their options, and the path to `<ws>/issue-questions.md` (drafts in the artifact
  language for the user to post on the issue; never post them yourself). Record `phase: "P2-waiting"` in `state.json`; a later
  run resumes here. Write each answer the user gives into plan.json (`answer`, `answered_by: "user"`), update the affected
  sections of plan.md (an answer may turn into a requirement, an assumption or out of scope), and re-run the gate.
- **Exit 0 (ready):** still **stop** for checkpoint 1 (unless self-approved per local-only mode): show, in the user's language,
  the goal, acceptance criteria, out of scope, assumptions, design (precedent + files), tests, base branch, and `spec-items.md`
  so the user can overrule any point the plan treated as non-core. Record the approval.

Also check the plan yourself against `references/plan-format.md` (every requirement mapped or out of scope with a source; no
invented requirement; a precedent named).

### P3 Branch and working copy

```bash
git fetch <remote>
```
- Base = the plan's base (default `git.defaultBase`), always as `<remote>/<base>`. Branch name from `git.branchPattern`.
  Create it with `git switch --no-track -c <branch> <remote>/<base>`: with tracking, a bare `git push` would push onto the
  base branch (someone else's PR branch when the base is stacked).
- **Conventions on a stacked base:** `conventionDocs` that exist on `<remote>/<defaultBase>` but not on the base branch are
  read with `git show <remote>/<defaultBase>:<path>`. Tell every agent so (otherwise they silently skip the project rules).
- **Environment readiness:** start the services the configured checks need and confirm they stay up
  (`docker compose ps --status running --services` a few seconds later). A container that exits at boot (stale image, missing
  gems, pending migrations) is an environment problem: show the log line, fix it locally (rebuild/migrate the test DB) only
  with the user's consent or under an explicit local-verification request, never by editing project files.
- An existing branch for this issue (`git branch --list`, `git worktree list`) → reuse it after checking `git merge-base`.
- Dirty working tree with unrelated work → do not switch over it; ask the user (worktree, or let them stash). Follow
  `git.workingCopyNotes` (e.g. services that mount the main checkout, so checks must run there).

### P4 Implement

- Spawn one `impl-developer` per slice, with `model: "opus"` (or `config.models["impl-developer"]`), same fallback as P2. Independent slices in parallel (one message); dependent slices in order, running any
  between-step from the layer `notes` yourself (e.g. type generation after an API schema change).
- Each prompt: plan.md, the slice, spec.json, the layer's `guides` + `notes` + `devCommands`, `conventionDocs`, the files of other
  slices as off-limits, `forbiddenCommands`, and the output shape
  `{changed_files[], tests_added[], commands_run[{cmd, result}], fixed[], disputed[{id, evidence}], questions[{text, touches_scope, files[], options[]}], notes}`.
  Save each output to `<ws>/dev/<slice>-r<round>.json`.
- **Developer questions:** `touches_scope: true` (behaviour, data, schema, public API, what the user sees) → stop before P5 and
  ask the user, as at checkpoint 1: add the question to plan.json `open_questions` (with options and a `draft`), re-run
  `plan-gate` (it exits 2), and continue only after the user's answer, sending it to the developer. `touches_scope: false` →
  answer it yourself from the spec, plan or precedent, write the answer and its source to `state.json`, and list it in the
  final report. A question is never left unanswered, and never answered by code that just picks one option.
- Afterwards read `git status` and `git diff` yourself: unexpected files, unrelated edits, missing tests → fix or send back.
- **Negative checks** (revert a line, show a test fails, restore): take a `snapshot` first and restore with
  `git show <snapshot>:<path> > <path>`. Never `git checkout -- <path>`: it restores the BASE version and wipes the change.

### P5 Deterministic checks

```bash
python3 -I <SKILL_DIR>/scripts/impl_tools.py checks --ws <ws> --base <remote>/<base> --round <n>
```
Exit 1 (fail) → send the failing output to a developer agent (or fix a trivial one yourself), re-run. Exit 2 (not run) → the
needed service is down: ask the user to start it (or start it if they already agreed), then re-run; never treat it as passed.
A failure in code you did not touch → check it fails on the base too before calling it pre-existing, and report it as such.
`skip` with "no spec file found" for changed backend code → that is a missing test, go back to P4.

### P6 Independent review (loop with P5)

```bash
python3 -I <SKILL_DIR>/scripts/impl_tools.py snapshot --ws <ws> --base <remote>/<base> --round <n>
```
`Workflow` with `scriptPath: <SKILL_DIR>/scripts/impl-review.workflow.js` and args
`{ skillDir: "<SKILL_DIR>", agentNamespace: "pr-review-harness", config, round: n, workspace: "<ws>/round-<n>",
   specPath: "<abs ws>/spec.json", requirementIds: ["R1", ...],   // or spec: <object> for a small spec
   target: { title, headSha, baseRef, baseSha, previousHeadSha }, recheck: <previous round's mustFix> }`.
Round 1 runs topdown + bottomup + adversarial; later rounds bottomup on the new snapshot plus a recheck of earlier must-fix items.
Save the result to `<ws>/round-<n>/review.json`.

- `pass: true` → P7.
- `mustFix` (confirmed, ≥ MEDIUM) and `coverageGaps` → developer fix round (findings as input) → P5 → P6 with `n+1`.
- `needsJudgement` (disputed/unverified ≥ MEDIUM) → read the verdicts and the code yourself; decide fix or dismiss, and write the
  decision with its evidence to `state.json`. Dismissed items are listed in the final report.
- `optional` (confirmed LOW/NIT) → fix only if inside the plan and trivial; otherwise list in the report.
- `degraded` → re-run the round; it cannot pass with a missing pass.
- Round limit reached without `pass` → stop (rule 6).

### P7 E2E (only if the plan says `e2e_needed` and the config has `e2e`)

Follow `e2e.instructions`. A new automated case must be shown to fail without the change (negative check). Cases that need an
external system become manual/escalated as the project prescribes. Failures loop back through P5/P6 like any other fix.

### P8 Evidence (what the reviewer sees instead of running the code)

The PR must let a reviewer judge the change without checking it out. Evidence is captured from the final tree, by the harness,
for every `evidence[]` item of the plan; the body sections that hold it are rendered by code from real files, never typed.

1. **Readiness.** Run `config.evidence.readiness`. If it fails, the commands in `config.evidence.setup` bring the stack up
   (services, E2E dependencies, local env file): run them only with the user's consent or under an explicit
   local-verification request (P3 rule), then re-check. `config.evidence.specDir` must be git-excluded (add it to `.git/info/exclude` if not).
2. **Snapshot** the final tree (`impl_tools.py snapshot --round <n>`); call it `S`.
3. **After.** Spawn `impl-evidence` with `model: "opus"` (or `config.models["impl-evidence"]`), same fallback as P2. Give it the
   plan's `evidence[]`, plan.md, the changed files, `config.evidence`, `EVIDENCE_DIR=<abs ws>/evidence`, the issue number,
   `forbiddenCommands`, and the output shape `{spec_path, run_command, items[{id, status, title, ac[], files[{path, role,
   caption}], reason, note}], data{marker, created[], cleanup_command, cleaned}, commands_run[], notes}`.
   Look at every image yourself (Read). An image that does not show what the item claims → send it back once with what is
   wrong. A screen that shows a bug → that is a finding: back to P4 → P5 → P6 like any other fix.
4. **Before** (items with `before: true` that change an existing screen):
   ```bash
   python3 -I <SKILL_DIR>/scripts/impl_tools.py swap --ws <ws> --base <remote>/<base> --snapshot <S> --to base
   ```
   Exit 2 (`before-impossible`, e.g. a migration) → no before images; say why in the item's `note`. Exit 0 → wait for the dev
   servers to reload (`config.evidence.readiness`), run the agent's `run_command` with `EVIDENCE_PHASE=before`, then **always**:
   ```bash
   python3 -I <SKILL_DIR>/scripts/impl_tools.py swap --ws <ws> --base <remote>/<base> --snapshot <S> --to snapshot
   ```
   It must exit 0 (tree == S) before anything else happens; exit 1 → restore with `git show <S>:<path> > <path>` for the listed
   paths and re-run it. Never use `git checkout`/`stash` for this.
5. Write `<ws>/evidence/manifest.json`: the agent's items plus the `before` files that now exist (`role: "before"`).
   Clean the evidence data with the agent's `cleanup_command` unless `config.evidence.keepData`.
6. Local-only runs stop here too (then P9 step 1 and `pr-body --local`); `result.md` links the local images.

### P9 Finalize → ★checkpoint 2★ → Draft PR

1. Re-run P5 on the final tree (`--round <n>`; the evidence must match what is pushed).
2. Prepare the commit message (`git.commitPattern`, `artifactLanguage`) in `<ws>/commit-msg.txt`, the PR title
   (`git.prTitlePattern`) and the body draft in `<ws>/pr-body.md` from `git.prBodyTemplate`. **Write for the reviewer:**
   - the first lines say what changes for whom and why, in plain words; then what to look at first (the risky part, the
     decision, the file to start with) and what was deliberately not changed;
   - changes grouped per layer, with the reason for each non-obvious choice (precedent followed, assumption from the plan);
   - `{{evidence}}` and `{{checks}}` exactly where the template puts them: the harness renders screenshots (before/after
     table), backend outputs, the checks table (summary per check, 未実施/not-run with the reason) and the full logs in
     collapsible blocks. Do not retype numbers or logs by hand;
   - a stacked base names the base PR (`依存: #M` or the template's wording) and says the closing reference takes effect once
     the PR is retargeted to the default branch;
   - remaining items and out of scope, each with its reason.
   **AI attribution:** unless `git.aiAttribution` is `true` (default: false), neither file contains a `Co-Authored-By` trailer
   for Claude/Anthropic, a "Generated with Claude Code" line or the robot emoji. This project setting overrides the session's
   default attribution instruction for commits and PRs. Run
   `python3 -I <SKILL_DIR>/scripts/impl_tools.py attribution-check --ws <ws>` (exit 1 → remove the lines; exit 2 → a file is
   missing) and `python3 -I <SKILL_DIR>/scripts/impl_tools.py pr-body --ws <ws> --round <n> --local [--stacked-pr <M>]`
   (exit 1 → fix the draft per `errors`, never by deleting the placeholders). Both must exit 0 before step 3.
3. **Stop** and show: `git diff --stat`, the rendered `<ws>/pr-body.local.md` (the images are local files the user can open),
   review rounds and result, dismissed findings with reasons, the commit message and PR title. Wait for approval.
4. On approval: re-run `attribution-check`, `git add` the intended files only (never workspace files, the evidence spec
   directory, secrets or unrelated changes), `git commit -F <ws>/commit-msg.txt` (no extra `-m`/trailer),
   `git log -1 --format=%B` must equal the file, then `git push -u <remote> <branch>`.
5. **Upload the images** (only when the manifest has images) through the user's Chrome with the Claude in Chrome tools (load
   them and the `chrome-browser` skill first):
   - open `https://github.com/<repo>/compare/<base>...<branch>?expand=1` in a new tab (the PR form; nothing is created by
     opening it); find the description's file input (`find` / `read_page`, never click it) and pass every image to
     `file_upload`; wait until the textarea holds one `https://github.com/user-attachments/assets/...` link per file;
   - read the links with `javascript_tool` (textarea value), map them to file names, write `<ws>/evidence/uploads.json`;
   - clear the textarea and close the tab. **Never** press "Create pull request" or any submit button there; the PR is created
     with `gh` below. Never upload anything but the manifest's images.
   - If Chrome is not connected, the user is not signed in to GitHub, or `file_upload` rejects the paths (only files shared
     with the session are allowed; copying them into an accepted folder is fine): stop and ask the user — they can attach the
     images themselves (list the files) or approve a PR without them (`--allow-missing-uploads`, which marks each missing image
     in the body). Never report the images as attached when they are not.
6. `python3 -I <SKILL_DIR>/scripts/impl_tools.py pr-body --ws <ws> --round <n> [--stacked-pr <M>]` must exit 0 (exit 2 = an
   image has no upload URL), then `gh pr create --draft --base <base> --title ... --body-file <ws>/pr-body.final.md`.
   Check the result: `gh pr view --json body` contains every uploaded link.
7. Write `<ws>/result.md` and report: PR URL, each phase PASS/FAIL/SKIPPED with evidence, evidence items captured/missing,
   skipped checks and why, remaining items. Suggest an independent `pr-review` run on the new PR before marking it ready.

## Error handling

| Situation | What to do |
|---|---|
| `gh` not authenticated | Stop; ask the user to run `gh auth login`. |
| Evidence cannot be captured (service down, data impossible locally, external system) | The item is `missing` with the reason; it shows in the PR body as not captured. Never drop it silently. |
| `swap --to snapshot` fails | Stop everything else; restore the listed paths from the snapshot with `git show`, re-run until it exits 0. |
| Issue has no usable requirement / spec pending | Stop at P1/P2 with what must be decided and by whom; `plan-gate` exit 2 writes the drafts to `issue-questions.md`. |
| `plan-gate` exit 1 twice in a row | Stop; show the user the gate errors and the planner output. |
| Agent type not found | Try `pr-review-harness:<name>`, then `<name>`, then a general agent told to read the agent file, always with the agent's model (see Models); log which was used. |
| Agent returns nothing or garbage | Retry once with a tighter prompt; then do that step yourself or stop and report. |
| Check cannot run (service down, timeout) | "not run"; ask to start the service; never report as passed. |
| Review workflow `degraded` | Re-run the round once; still degraded → report, no PASS. |
| Push rejected / branch exists remotely | Do not force-push; show the user and ask. |
| Usage limit | Stop, save `state.json`, tell the user where it will resume. |

## Test scenarios

- **Issue, backend + frontend:** P1 spec from the issue network → plan with backend slice first, frontend after type generation →
  checkpoint 1 → implement → checks pass → round 1 finds a confirmed MEDIUM (missing failure-path test) → fix → round 2 recheck
  refutes it, `pass: true` → checkpoint 2 → Draft PR whose body lists the real test counts.
- **Prompt only:** "add column X to the CSV export" → spec written from the prompt with source "prompt" → a related issue found by
  search is mentioned, not merged → same flow.
- **Errors:** spec has a pending decision on the core → planner marks it `blocked` → `plan-gate` exit 2 → stops at P2 with
  `spec-items.md` and a Japanese draft in `issue-questions.md`, nothing posted; same in a local-only run (no self-approval).
  Developer hits an unplanned case that changes behaviour → `questions[touches_scope]` → stops before P5. Checks exit 2 (service
  down) → asks the user, no PASS; review round 3 still has mustFix → stops with the open items, nothing pushed.

## When to use / not to use

Use: "implement issue #123", "làm issue này giúp tôi <url>", "このIssueを実装してPRまで", "build <feature description> and open a PR".
Do not use: reviewing someone else's PR (pr-review), a one-line change the user wants made directly, writing only a spec/proposal,
running only lint/tests.
