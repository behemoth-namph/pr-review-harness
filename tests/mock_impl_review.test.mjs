// Runs impl-review.workflow.js with fake agents (no network) and asserts its hard gates.
// Usage: node tests/mock_impl_review.test.mjs
import { readFileSync } from 'node:fs'
import assert from 'node:assert/strict'

const src = readFileSync(new URL('../skills/issue-to-pr/scripts/impl-review.workflow.js', import.meta.url), 'utf8')
  .replace('export const meta =', 'const meta =')
const AsyncFunction = Object.getPrototypeOf(async () => {}).constructor

const spec = { summary: 's', requirements: [{ id: 'R1', text: 't', source: 'prompt', authority: 'body', status: 'explicit' }, { id: 'R2', text: 't', source: 'prompt', authority: 'body', status: 'explicit' }], boundaries: [], constraints: [], conflicts: [], unresolved: [], pending_decisions: [] }
const base = { skillDir: '/plugin/skills/issue-to-pr', config: { projectContext: 'demo' }, round: 1, workspace: '/ws/round-1', spec,
  target: { title: 'T', headSha: 'snap1', baseRef: 'origin/develop', baseSha: 'b0' } }

const finding = (n, sev, line = n * 10) => ({ title: `f${n}`, severity: sev, category: 'bug', file: `a${n}.rb`, line, claim: 'c', evidence: 'e', failure_scenario: 's' })

function fakes(behaviour) {
  const calls = []
  const agent = async (prompt, opts) => {
    calls.push(opts.label)
    if (opts.agentType && opts.agentType.startsWith('pr-review-harness:')) throw new Error('unknown agent type')  // exercise the fallback
    return behaviour(opts.label, prompt)
  }
  const parallel = async (ts) => Promise.all(ts.map((t) => t().catch(() => null)))
  const pipeline = async (items, ...stages) => Promise.all(items.map(async (it, i) => {
    try { let v = it; for (const s of stages) v = await s(v, it, i); return v } catch { return null }
  }))
  return { agent, parallel, pipeline, calls }
}

async function run(args, behaviour) {
  const f = fakes(behaviour)
  const logs = []
  const fn = new AsyncFunction('args', 'agent', 'parallel', 'pipeline', 'phase', 'log', src)
  const result = await fn(args, f.agent, f.parallel, f.pipeline, () => {}, (m) => logs.push(m))
  return { result, calls: f.calls, logs }
}

const met = [{ req_id: 'R1', status: 'met', evidence: 'x' }, { req_id: 'R2', status: 'met', evidence: 'x' }]

// 1. Round 1: three routes; confirmed MEDIUM -> mustFix; disputed HIGH -> needsJudgement; confirmed LOW -> optional; refuted dropped from gates.
{
  const { result, calls } = await run(base, (l) => {
    if (l.startsWith('review:topdown')) return { findings: [finding(1, 'MEDIUM'), finding(2, 'HIGH')], coverage: met, scope_notes: '' }
    if (l.startsWith('review:bottomup')) return { findings: [finding(1, 'MEDIUM', 12), finding(3, 'LOW')], coverage: met, scope_notes: '' }
    if (l.startsWith('review:adversarial')) return { findings: [finding(4, 'CRITICAL')], coverage: met, scope_notes: '' }
    if (l.startsWith('verify:R1F1')) return { verdict: 'confirmed', reason: 'r', evidence: 'e' }
    if (l.startsWith('verify:R1F2')) return { verdict: l.endsWith('runtime-trace') ? 'confirmed' : 'uncertain', reason: 'r', evidence: 'e' }
    if (l.startsWith('verify:R1F3')) return { verdict: 'confirmed', reason: 'r', evidence: 'e' }
    if (l.startsWith('verify:R1F4')) return { verdict: 'refuted', reason: 'guarded elsewhere', evidence: 'e' }
    throw new Error('unexpected ' + l)
  })
  assert.deepEqual(result.routes, ['topdown', 'bottomup', 'adversarial'])
  assert.equal(result.pass, false)
  assert.deepEqual(result.mustFix.map((f) => f.title), ['f1'])
  assert.deepEqual(result.mustFix[0].found_by, ['topdown', 'bottomup'])  // merged within 5 lines
  assert.deepEqual(result.needsJudgement.map((f) => f.title), ['f2'])
  assert.deepEqual(result.optional.map((f) => f.title), ['f3'])
  assert.deepEqual(result.refuted.map((f) => f.title), ['f4'])
  assert.ok(calls.includes('verify:R1F2:scope-and-coverage'), 'HIGH gets two lenses')
  assert.ok(!calls.includes('verify:R1F1:scope-and-coverage'), 'MEDIUM gets one lens')
}

// 2. Verifier downgrades a HIGH to LOW -> optional, not mustFix; a coverage gap alone blocks pass.
{
  const { result } = await run({ ...base, routes: ['topdown'] }, (l) => {
    if (l.startsWith('review:')) return { findings: [finding(1, 'HIGH')], coverage: [{ req_id: 'R1', status: 'met', evidence: 'x' }, { req_id: 'R2', status: 'partial', evidence: 'x' }], scope_notes: '' }
    if (l.startsWith('verify:')) return { verdict: 'confirmed', reason: 'r', evidence: 'e', corrected_severity: 'LOW' }
    throw new Error('unexpected ' + l)
  })
  assert.equal(result.mustFix.length, 0)
  assert.equal(result.optional.length, 1)
  assert.equal(result.coverageGaps.length, 1)
  assert.equal(result.pass, false)
}

// 3. A review pass that returns null twice -> degraded, never pass, even with no findings.
{
  const { result } = await run({ ...base, routes: ['topdown', 'bottomup'] }, (l) => {
    if (l.startsWith('review:bottomup')) return null
    if (l.startsWith('review:')) return { findings: [], coverage: met, scope_notes: '' }
    if (l.startsWith('First read')) return null
    throw new Error('unexpected ' + l)
  })
  assert.equal(result.degraded, true)
  assert.equal(result.pass, false)
}

// 4. Round 2: default route is bottomup only; recheck keeps a still-present finding as mustFix; clean otherwise -> pass only when all fixed.
{
  const prev = { ...finding(9, 'MEDIUM'), id: 'R1F1', status: 'confirmed', verdicts: [] }
  const args = { ...base, round: 2, workspace: '/ws/round-2', target: { ...base.target, headSha: 'snap2', previousHeadSha: 'snap1' }, recheck: [prev] }
  const still = await run(args, (l) => {
    if (l.startsWith('review:bottomup')) return { findings: [], coverage: met, scope_notes: '' }
    if (l.startsWith('recheck:R1F1')) return { verdict: 'confirmed', reason: 'still there', evidence: 'e' }
    throw new Error('unexpected ' + l)
  })
  assert.deepEqual(still.result.routes, ['bottomup'])
  assert.deepEqual(still.result.mustFix.map((f) => f.id), ['R1F1'])
  assert.equal(still.result.pass, false)

  const fixed = await run(args, (l) => {
    if (l.startsWith('review:bottomup')) return { findings: [], coverage: met, scope_notes: '' }
    if (l.startsWith('recheck:R1F1')) return { verdict: 'refuted', reason: 'fixed at a9.rb:3', evidence: 'e' }
    throw new Error('unexpected ' + l)
  })
  assert.equal(fixed.result.pass, true)
}

// 5. specPath + requirementIds instead of an inline spec: agents are told to read the file; the coverage gate still uses the ids.
{
  const { result } = await run({ ...base, spec: undefined, specPath: '/ws/spec.json', requirementIds: ['R1', 'R2', 'R3'], routes: ['topdown'] }, (l, prompt) => {
    if (l.startsWith('review:')) { assert.ok(prompt.includes('/ws/spec.json')); return { findings: [], coverage: met, scope_notes: '' } }
    throw new Error('unexpected ' + l)
  })
  assert.deepEqual(result.uncoveredReqs, ['R3'])
  assert.equal(result.pass, false)
}
await assert.rejects(() => run({ ...base, spec: undefined, specPath: '/ws/spec.json' }, () => null))  // no ids -> refuse

// 6. Neither agent name registered: after the first failure, later sequential calls go straight to the generic agent.
{
  const prev = { ...finding(9, 'MEDIUM'), id: 'R1F1', status: 'confirmed', verdicts: [] }
  const f = fakes((l) => {
    if (l.startsWith('review:')) return { findings: [], coverage: met, scope_notes: '' }
    if (l.startsWith('recheck:')) return { verdict: 'refuted', reason: 'fixed', evidence: 'e' }
    throw new Error('unexpected ' + l)
  })
  const typed = []
  const agent = async (prompt, opts) => { if (opts.agentType) { typed.push(opts.agentType); throw new Error(`agent type '${opts.agentType}' not found`) } return f.agent(prompt, opts) }
  const fn = new AsyncFunction('args', 'agent', 'parallel', 'pipeline', 'phase', 'log', src)
  const result = await fn({ ...base, routes: ['bottomup'], round: 2, recheck: [prev] }, agent, f.parallel, f.pipeline, () => {}, () => {})
  assert.equal(result.pass, true)
  assert.equal(typed.filter((t) => t.endsWith('pr-code-reviewer')).length, 2)   // tried once: namespaced + bare
  assert.equal(typed.filter((t) => t.endsWith('pr-finding-verifier')).length, 2)
}

// 6b. Models are explicit: the generic fallback runs on the agent's model, not the session's; config.models overrides.
{
  const seen = []
  const agent = async (prompt, opts) => {
    if (opts.agentType) throw new Error(`agent type '${opts.agentType}' not found`)
    seen.push([opts.label.split(':')[0], opts.model])
    if (opts.label.startsWith('review:')) return { findings: [finding(1, 'HIGH')], coverage: met, scope_notes: '' }
    return { verdict: 'refuted', reason: 'r', evidence: 'e' }
  }
  const f = fakes(() => null)
  const fn = new AsyncFunction('args', 'agent', 'parallel', 'pipeline', 'phase', 'log', src)
  await fn({ ...base, routes: ['topdown'] }, agent, f.parallel, f.pipeline, () => {}, () => {})
  assert.ok(seen.length >= 2 && seen.every(([, m]) => m === 'opus'), JSON.stringify(seen))
  seen.length = 0
  await fn({ ...base, routes: ['topdown'], config: { models: { 'pr-finding-verifier': 'sonnet' } } }, agent, f.parallel, f.pipeline, () => {}, () => {})
  assert.deepEqual([...new Set(seen.map(([l, m]) => `${l}=${m}`))].sort(), ['review=opus', 'verify=sonnet'])
}

// 7. Missing required args -> throws (no silent run without a snapshot).
await assert.rejects(() => run({ ...base, target: { title: 'T' } }, () => null))

console.log('impl-review workflow: all assertions passed')
