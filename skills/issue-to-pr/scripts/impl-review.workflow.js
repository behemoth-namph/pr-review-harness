export const meta = {
  name: 'issue-to-pr-review',
  description: 'Independent review of the issue-to-pr implementation snapshot: review passes on separate routes, adversarial verification of every finding, recheck of earlier must-fix findings',
  phases: [
    { title: 'Review', detail: 'independent reviews of the snapshot (topdown, bottomup, adversarial)' },
    { title: 'Verify', detail: 'try to refute each finding at the snapshot SHA' },
    { title: 'Recheck', detail: 'are the must-fix findings of the previous round really gone?' },
  ],
}

// args (passed by the issue-to-pr skill after `impl_tools.py snapshot`):
//   { skillDir, agentNamespace?, config?, round, workspace (the round-N dir), spec, fast?,
//     target: { title, headSha, baseRef, baseSha, previousHeadSha? },
//     routes?: ['topdown','bottomup','adversarial'], recheck?: [finding, ...] }
// It reuses the pr-review agents (pr-code-reviewer, pr-finding-verifier) and their references.
// The result is plain data: the skill decides what to fix. This workflow NEVER edits files or writes to GitHub.

const A = args
if (!A || !A.workspace || !A.target || !A.target.headSha || !A.skillDir || !(A.spec || A.specPath)) throw new Error('args is missing workspace/target.headSha/skillDir/spec|specPath (run impl_tools.py snapshot first)')

const WS = A.workspace
const T = A.target
const NS = A.agentNamespace || 'pr-review-harness'
const CFG = A.config || {}
const REF = `${A.skillDir}/../pr-review/references`
const OWN_REF = `${A.skillDir}/references`
const ROUND = A.round || 1
const ROUTES = A.routes || (ROUND === 1 ? ['topdown', 'bottomup', 'adversarial'] : ['bottomup'])
const NO_WRITE = 'Read-only: never edit files, never commit, never write to GitHub (gh ... comment|review|edit|close|merge, gh api -X POST|PATCH|PUT|DELETE).'
const CTX = [
  `PROJECT CONTEXT: ${CFG.projectContext || '(none given; infer the stack from the repository)'}`,
  `CONVENTIONS (read the relevant ones, do not restate them): ${(CFG.conventionDocs || []).join(', ') || '(none listed)'}`,
  `REVIEW FOCUS FOR THIS PROJECT: ${(CFG.reviewFocus || []).join(' | ') || '(none)'}`,
].join('\n')
const j = (x) => JSON.stringify(x, null, 1)
// The spec can be large: pass specPath (agents read the file) plus requirementIds (for the coverage gate) instead of the whole object.
const REQ_IDS = A.spec ? (A.spec.requirements || []).map((r) => r.id) : (A.requirementIds || [])
if (!REQ_IDS.length) throw new Error('no requirement ids: pass spec, or specPath with requirementIds')
const SPEC_TEXT = A.spec ? j(A.spec) : `Read the full consolidated spec at ${A.specPath} (JSON). Requirement ids: ${REQ_IDS.join(', ')}.`

// ---------- schemas (same shapes as pr-review) ----------
const SEVERITY = ['CRITICAL', 'HIGH', 'MEDIUM', 'LOW', 'NIT']
const RANK = Object.fromEntries(SEVERITY.map((s, i) => [s, i]))
const CATEGORY = ['spec-mismatch', 'bug', 'security', 'regression', 'test', 'scope', 'convention', 'pr-description']
const FINDING_PROPS = {
  title: { type: 'string' }, severity: { type: 'string', enum: SEVERITY }, category: { type: 'string', enum: CATEGORY },
  file: { type: 'string' }, line: { type: ['integer', 'null'] }, claim: { type: 'string' }, evidence: { type: 'string' },
  failure_scenario: { type: 'string' }, spec_ref: { type: 'string' }, confidence: { type: 'string', enum: ['high', 'medium', 'low'] },
}
const REVIEW_SCHEMA = {
  type: 'object',
  properties: {
    findings: { type: 'array', items: { type: 'object', properties: FINDING_PROPS, required: ['title', 'severity', 'category', 'claim', 'evidence', 'failure_scenario'] } },
    coverage: { type: 'array', items: { type: 'object', properties: { req_id: { type: 'string' }, status: { type: 'string', enum: ['met', 'partial', 'unmet', 'unclear'] }, evidence: { type: 'string' } }, required: ['req_id', 'status', 'evidence'] } },
    scope_notes: { type: 'string' },
  },
  required: ['findings', 'coverage', 'scope_notes'],
}
const VERDICT_SCHEMA = {
  type: 'object',
  properties: {
    verdict: { type: 'string', enum: ['confirmed', 'refuted', 'uncertain'] }, reason: { type: 'string' }, evidence: { type: 'string' },
    corrected_line: { type: ['integer', 'null'] }, corrected_severity: { type: 'string', enum: SEVERITY },
  },
  required: ['verdict', 'reason', 'evidence'],
}

// ---------- agent resolution (namespaced plugin agent -> bare name -> generic agent told to read the definition) ----------
// Model per agent: the same as the `model:` line of agents/<name>.md (tests/test_agent_models.py keeps them in sync); config.models
// overrides per agent. Passed explicitly so the generic fallback runs on the intended model instead of the session's.
const MODELS = { 'pr-code-reviewer': 'opus', 'pr-finding-verifier': 'opus', ...(CFG.models || {}) }
const resolved = {}
const GENERIC = '__generic__'  // neither name is registered (e.g. the plugin is not loaded in this session): stop retrying them
async function run(agentType, prompt, opts) {
  const candidates = resolved[agentType] === GENERIC ? [] : resolved[agentType] ? [resolved[agentType]] : [`${NS}:${agentType}`, agentType]
  let unknown = 0
  for (const type of candidates) {
    try {
      const r = await agent(prompt, { ...opts, agentType: type, model: MODELS[agentType] })
      resolved[agentType] = type
      if (r) return r
      break
    } catch (e) {
      if (/not found/i.test(String(e))) unknown++
      log(`${opts.label}: agentType ${type} failed (${String(e).slice(0, 100)})`)
    }
  }
  if (candidates.length && unknown === candidates.length && !resolved[agentType]) {
    resolved[agentType] = GENERIC
    log(`${agentType}: no registered agent type; later calls go straight to the generic agent`)
  }
  if (candidates.length) log(`${opts.label}: retrying with the generic agent (model ${MODELS[agentType] || 'session'})`)
  try {
    return await agent(`First read ${A.skillDir}/../../agents/${agentType}.md (or the agent definition named ${agentType} if that path does not exist) and act exactly in the role it defines.\n\n${prompt}`, { ...opts, model: MODELS[agentType] })
  } catch (e) {
    log(`${opts.label}: failed (${String(e).slice(0, 100)})`)
    return null
  }
}

const subject = `the implementation of "${T.title}" (review snapshot ${T.headSha}, base ${T.baseRef} at ${T.baseSha})`
const files = `Workspace: ${WS}\n- ${WS}/pr.json (its "body" is the APPROVED PLAN: declared assumptions and out-of-scope items are decisions, not defects)\n- ${WS}/diff.patch\n- ${WS}/changed_files.txt`
const incremental = T.previousHeadSha ? `\nThis is fix round ${ROUND}. What changed since the previous snapshot: git diff ${T.previousHeadSha} ${T.headSha}. Review the whole change, but look hardest at that delta (fixes often break something next to them).` : ''

// ---------- phase 1: Review ----------
phase('Review')
const reviewPrompt = (route) => `Review ${subject} on the "${route}" route. This is an INDEPENDENT pass; you do not know any other pass's result.
${CTX}
References: read ${REF}/review-lenses.md (reading code at a SHA, evidence discipline, severity) and ${OWN_REF}/self-review.md (how this differs from reviewing a colleague's PR, and the "adversarial" route).
Read code at SHA ${T.headSha} with git show/git grep (it is an unreferenced snapshot commit; the working tree may differ). Base: ${T.baseSha}.${incremental}
${files}
${NO_WRITE}
CONSOLIDATED SPEC (return coverage for EVERY requirement):
${SPEC_TEXT}`

const first = await parallel(ROUTES.map((r) => () => run('pr-code-reviewer', reviewPrompt(r), { phase: 'Review', label: `review:${r}`, schema: REVIEW_SCHEMA })))
const reviews = []
for (let i = 0; i < ROUTES.length; i++) {
  let r = first[i]
  if (!r) {
    log(`The ${ROUTES[i]} pass returned nothing; running it once more`)
    r = await run('pr-code-reviewer', reviewPrompt(ROUTES[i]), { phase: 'Review', label: `review:${ROUTES[i]}:retry`, schema: REVIEW_SCHEMA })
  }
  reviews.push(r)
}
const degraded = reviews.some((r) => !r)
if (degraded) log('WARNING: a review pass is missing; this round cannot PASS')

const merged = []
reviews.forEach((r, i) => {
  if (!r) return
  for (const f of r.findings) {
    const same = merged.find((m) => m.file === f.file && m.category === f.category && Math.abs((m.line || 0) - (f.line || 0)) <= 5)
    if (same) { if (!same.found_by.includes(ROUTES[i])) same.found_by.push(ROUTES[i]); continue }
    merged.push({ ...f, found_by: [ROUTES[i]] })
  }
})
const findings = merged.map((f, i) => ({ ...f, id: `R${ROUND}F${i + 1}` }))

const cov = {}
reviews.forEach((r, i) => { if (r) for (const c of r.coverage || []) { (cov[c.req_id] = cov[c.req_id] || {})[ROUTES[i]] = c } })
const coverageGaps = Object.entries(cov)
  .filter(([, v]) => Object.values(v).some((x) => x.status !== 'met'))
  .map(([id, v]) => ({ req_id: id, ...v }))
const uncoveredReqs = REQ_IDS.filter((id) => !cov[id])
log(`Review: ${reviews.map((r, i) => `${ROUTES[i]} ${r ? r.findings.length : 'n/a'}`).join(', ')} -> ${findings.length} findings; coverage gaps ${coverageGaps.length}; unrated ${uncoveredReqs.length}`)

// ---------- phase 2: Verify ----------
phase('Verify')
const verifyPrompt = (f, lens, extra = '') => `Try to REFUTE the following finding about ${subject}, through the "${lens}" lens. Confirm only if you cannot refute it with evidence.${extra}
${CTX}
Read code at SHA ${T.headSha} (git show/git grep). References: ${REF}/review-lenses.md (evidence discipline) and ${OWN_REF}/self-review.md.
${files}
${NO_WRITE}
FINDING:
${j(f)}
CONSOLIDATED SPEC (scope, decisions, boundaries):
${SPEC_TEXT}`

async function verify(f, lenses, extra) {
  const out = await parallel(lenses.map((l) => () => run('pr-finding-verifier', verifyPrompt(f, l, extra), { phase: extra ? 'Recheck' : 'Verify', label: `${extra ? 'recheck' : 'verify'}:${f.id}:${l}`, schema: VERDICT_SCHEMA })))
  const verdicts = out.map((v, i) => (v ? { lens: lenses[i], ...v } : null)).filter(Boolean)
  const vs = verdicts.map((v) => v.verdict)
  let status = 'unverified'
  if (vs.length) status = vs.every((v) => v === 'confirmed') ? 'confirmed' : vs.every((v) => v === 'refuted') ? 'refuted' : 'disputed'
  // Severity: the most severe correction any verifier gave, otherwise the reviewer's.
  const corrections = verdicts.map((v) => v.corrected_severity).filter(Boolean)
  const severity = corrections.length ? corrections.sort((a, b) => RANK[a] - RANK[b])[0] : f.severity
  const line = verdicts.map((v) => v.corrected_line).find((x) => x != null) ?? f.line
  return { ...f, severity, line, verdicts, status }
}
const lensesFor = (f) => (!A.fast && RANK[f.severity] <= RANK.HIGH ? ['runtime-trace', 'scope-and-coverage'] : ['runtime-trace'])
const verified = (await pipeline(findings, (f) => verify(f, lensesFor(f)))).filter(Boolean)
const lostInVerify = findings.filter((f) => !verified.find((v) => v.id === f.id))
for (const f of lostInVerify) verified.push({ ...f, verdicts: [], status: 'unverified' })  // never drop silently

// ---------- phase 3: Recheck earlier must-fix findings ----------
phase('Recheck')
const recheck = (await pipeline(A.recheck || [], (f) => verify(f, ['runtime-trace'],
  `\nThis finding was CONFIRMED on the previous snapshot${T.previousHeadSha ? ` (${T.previousHeadSha})` : ''} and the developer says it is fixed. Decide whether it STILL reproduces at ${T.headSha}: "confirmed" = still present, "refuted" = really fixed (show the code that fixes it). A fix that only hides the symptom, or breaks the requirement it touched, is not a fix.`
))).filter(Boolean)
const lostInRecheck = (A.recheck || []).filter((f) => !recheck.find((r) => r.id === f.id))
for (const f of lostInRecheck) recheck.push({ ...f, verdicts: [], status: 'unverified' })

// ---------- gates (code, not prompt) ----------
const mustFixSev = (f) => RANK[f.severity] <= RANK.MEDIUM
const all = verified.concat(recheck)
const mustFix = all.filter((f) => f.status === 'confirmed' && mustFixSev(f))
const needsJudgement = all.filter((f) => (f.status === 'disputed' || f.status === 'unverified') && mustFixSev(f))
const optional = all.filter((f) => f.status === 'confirmed' && !mustFixSev(f))
const pass = !degraded && mustFix.length === 0 && needsJudgement.length === 0 && coverageGaps.length === 0 && uncoveredReqs.length === 0
const tally = all.reduce((m, f) => { m[f.status] = (m[f.status] || 0) + 1; return m }, {})
log(`Round ${ROUND}: ${j(tally)}; mustFix ${mustFix.length}, needsJudgement ${needsJudgement.length}, optional ${optional.length}, coverageGaps ${coverageGaps.length} -> ${pass ? 'PASS' : 'NOT PASS'}`)

return {
  round: ROUND,
  headSha: T.headSha,
  routes: ROUTES,
  degraded,
  pass,
  mustFix,
  needsJudgement,
  optional,
  refuted: all.filter((f) => f.status === 'refuted').map((f) => ({ id: f.id, title: f.title, reason: (f.verdicts[0] || {}).reason })),
  coverageGaps,
  uncoveredReqs,
  reviews: reviews.map((r, i) => ({ route: ROUTES[i], findingCount: r ? r.findings.length : null, scope_notes: r ? r.scope_notes : null })),
  stats: { tally },
}
