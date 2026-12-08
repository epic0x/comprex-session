import { expect, test } from 'claude-code/testing'

const TRANSCRIPT = '/Users/me/.claude/projects/-Users-me-proj/sess-1.jsonl'
const DIR = '/Users/me/.claude/handoffs/-Users-me-proj'
const HANDOFF = '# Handoff\n\n## Goal\nShip scheduled tasks.\n\n## Next step\nRun the suites.\n' + 'detail '.repeat(80)

// What the engine answers beneath the plugin, for every test.
function engine(on: Parameters<Parameters<typeof test>[1]>[1]) {
  on('classic.SessionStart', () => ({}))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('command.register', (_, e) => ({ value: { command: e.name } }))
}

function textOf(result: unknown): string {
  const r = result as { messages?: { text?: string }[] }
  return (r.messages ?? []).map(m => m.text ?? '').join('\n')
}

test('an auto compaction with no handoff written becomes a takeoff from a forked handoff', async ($, on) => {
  const written: { path: string; text: string }[] = []
  let coreRan = false
  on('session.compact', () => {
    coreRan = true
    return { messages: [{ role: 'user', text: 'core summary', toolUses: [] }] }
  })
  on('model.fork', () => ({ value: { isAnswered: true, text: HANDOFF, usage: { input_tokens: 1, output_tokens: 1, cache_read_input_tokens: 0, cache_creation_input_tokens: 0 } } }))
  on('fs.write', (_, e) => {
    written.push({ path: e.path, text: e.text })
    return { value: undefined }
  })
  on('clock.now', () => ({ value: Date.UTC(2026, 10, 2, 3, 4, 5) }))
  on('ui.toast', () => ({ value: undefined }))

  engine(on)
  await $.classic.SessionStart({ source: 'startup', transcript_path: TRANSCRIPT })
  const result = await $.session.compact({ trigger: 'auto', messages: [] })

  expect(coreRan).toBe(false)
  expect(written.length).toBe(1)
  expect(written[0]?.path.startsWith(`${DIR}/2026-11-02T03-04-05`)).toBe(true)
  expect(written[0]?.text).toBe(HANDOFF)
  const text = textOf(result)
  expect(text.includes('Takeoff')).toBe(true)
  expect(text.includes('Ship scheduled tasks.')).toBe(true)
  expect(text.includes(TRANSCRIPT)).toBe(true)
})

test('when the handoff cannot be written, the engine compacts as usual', async ($, on) => {
  on('session.compact', () => ({ messages: [{ role: 'user', text: 'core summary', toolUses: [] }] }))
  on('model.fork', () => ({ value: { isAnswered: false, reason: 'nothing-to-fork' } }))
  on('ui.toast', () => ({ value: undefined }))

  engine(on)
  await $.classic.SessionStart({ source: 'startup', transcript_path: TRANSCRIPT })
  const result = await $.session.compact({ trigger: 'auto', messages: [] })
  expect(textOf(result)).toBe('core summary')
})

test("a subagent's compaction is left to the engine", async ($, on) => {
  let forked = false
  on('session.compact', () => ({ messages: [{ role: 'user', text: 'core summary', toolUses: [] }] }))
  on('model.fork', () => {
    forked = true
    return { value: { isAnswered: false, reason: 'nothing-to-fork' } }
  })

  engine(on)
  await $.classic.SessionStart({ source: 'startup', transcript_path: TRANSCRIPT })
  const result = await $.session.compact({ trigger: 'auto', messages: [], agentId: 'a1' })
  expect(textOf(result)).toBe('core summary')
  expect(forked).toBe(false)
})

test('near the compaction point the agent is asked once to write a handoff, and its handoff is what the context becomes', async ($, on) => {
  const prompts: string[] = []
  let compacted = 0
  on('prompt.submit', (_, e) => {
    prompts.push(e.text)
    return { text: e.text }
  })
  on('tool.call', () => ({ result: { text: 'written' } }))
  on('session.usage', () => ({
    value: { startedAt: 0, rateLimits: [], context: { window: 200000, tokens: 1,
      breakdown: { isAutoCompactEnabled: true, autoCompactThreshold: 160000, rawMaxTokens: 200000 } } },
  }))
  on('session.measure', (_, e) => ({ changed: e.changed }))
  on('clock.now', () => ({ value: Date.UTC(2026, 10, 2, 3, 4, 5) }))
  on('ui.toast', () => ({ value: undefined }))
  on('fs.read', () => ({ value: HANDOFF }))
  on('session.compact', () => {
    compacted += 1
    return { messages: [{ role: 'user', text: 'core summary', toolUses: [] }] }
  })

  engine(on)
  await $.classic.SessionStart({ source: 'startup', transcript_path: TRANSCRIPT })
  // Below 90% of the compaction point (160k, so 144k): nothing.
  await $.session.measure({ context: { window: 200000, tokens: 140000, percent: 70 }, rateLimits: [], changed: ['context'] })
  expect(prompts.length).toBe(0)
  // At 90%: asked once, with the exact path to write.
  await $.session.measure({ context: { window: 200000, tokens: 146000, percent: 73 }, rateLimits: [], changed: ['context'] })
  await $.session.measure({ context: { window: 200000, tokens: 158000, percent: 79 }, rateLimits: [], changed: ['context'] })
  expect(prompts.length).toBe(1)
  const path = /\n(\S+\.md)\n/.exec(prompts[0] ?? '')?.[1] ?? ''
  expect(path.startsWith(DIR)).toBe(true)

  // The agent writes it; the compaction that follows takes off from it, not from core's summary.
  await $.tool.call({ tool: 'Write', file_path: path, content: HANDOFF })
  const result = await $.session.compact({ trigger: 'plugin', messages: [] })
  expect(compacted).toBe(0)
  expect(textOf(result).includes('Ship scheduled tasks.')).toBe(true)
  expect(textOf(result).includes(path)).toBe(true)
})

test('with nothing to fork, the handoff is written from the messages, naming what each tool touched', async ($, on) => {
  let prompt = ''
  on('session.compact', () => ({ messages: [{ role: 'user', text: 'core summary', toolUses: [] }] }))
  on('model.fork', () => ({ value: { isAnswered: false, reason: 'nothing-to-fork' } }))
  on('session.model', () => ({ value: 'claude-opus-5-5' }))
  on('model.complete', (_, e) => {
    prompt = e.prompt
    return { value: { isAnswered: true, text: HANDOFF, usage: { input_tokens: 1, output_tokens: 1, cache_read_input_tokens: 0, cache_creation_input_tokens: 0 } } }
  })
  on('fs.write', () => ({ value: undefined }))
  on('clock.now', () => ({ value: Date.UTC(2026, 10, 2, 3, 4, 5) }))
  on('ui.toast', () => ({ value: undefined }))

  engine(on)
  await $.classic.SessionStart({ source: 'startup', transcript_path: TRANSCRIPT })
  const result = await $.session.compact({
    trigger: 'manual',
    messages: [
      { role: 'user', text: 'make hello.py', toolUses: [] },
      { role: 'assistant', text: 'done', toolUses: [{ tool_use_id: 'u1', tool: 'Write', input: { file_path: '/p/hello.py' } }] },
    ],
  })
  expect(prompt.includes('Write(/p/hello.py)')).toBe(true)
  expect(textOf(result).includes('Ship scheduled tasks.')).toBe(true)
})

test('/takeoff continues from the newest handoff of this project', async ($, on) => {
  on('fs.list', () => ({ value: [
    { name: 'old.md', kind: 'file', size: 1, mtimeMs: 1, isLink: false },
    { name: 'new.md', kind: 'file', size: 1, mtimeMs: 2, isLink: false },
  ] }))
  on('fs.read', (_, e) => ({ value: e.path.endsWith('new.md') ? HANDOFF : 'old' }))
  on('command.run', () => ({ text: '' }))

  engine(on)
  await $.classic.SessionStart({ source: 'startup', transcript_path: TRANSCRIPT })
  const out = await $.command.run({ command: 'takeoff', args: '' })
  expect(out.text).toBe(`Taking off from ${DIR}/new.md`)
  expect((out.context ?? [])[0]?.includes('Ship scheduled tasks.')).toBe(true)
})

// 11-04 bug: the ask was submitted while a long turn ran, so it was QUEUED;
// auto-compaction cleared the context first, and the queued ask survived the
// clear and reached the next context, stale. Now it waits for the turn's end,
// a compaction cancels it, and a stale ask that still arrives is dropped.
function nearlyFull(on: Parameters<Parameters<typeof test>[1]>[1], prompts: string[]) {
  on('prompt.submit', (_, e) => {
    prompts.push(e.text)
    return { text: e.text }
  })
  on('session.usage', () => ({
    value: { startedAt: 0, rateLimits: [], context: { window: 200000, tokens: 1,
      breakdown: { isAutoCompactEnabled: true, autoCompactThreshold: 160000, rawMaxTokens: 200000 } } },
  }))
  on('session.measure', (_, e) => ({ changed: e.changed }))
  on('clock.now', () => ({ value: Date.UTC(2026, 10, 4, 10, 37, 52) }))
  on('ui.toast', () => ({ value: undefined }))
  on('turn.start', (_, e) => ({ turnId: e.turnId }))
  on('turn.complete', () => ({ text: 'answer' }))
}

const FULL = { context: { window: 200000, tokens: 158000, percent: 95 }, rateLimits: [], changed: ['context'] as const }

test('an ask during a turn waits for the turn to end, never queued behind it', async ($, on) => {
  const prompts: string[] = []
  nearlyFull(on, prompts)
  engine(on)
  await $.classic.SessionStart({ source: 'startup', transcript_path: TRANSCRIPT })
  await $.turn.start({ turnId: 't1' } as never)
  await $.session.measure(FULL as never)
  expect(prompts.length).toBe(0)
  await $.turn.complete({ turnId: 't1', reason: 'end_turn', answer: '' } as never)
  expect(prompts.length).toBe(1)
  expect(prompts[0]?.includes(`${DIR}/2026-11-04T10-37-52.md`)).toBe(true)
  expect(prompts[0]?.startsWith('Handoff: the context is 95% full')).toBe(true)
})

test('a compaction during the turn cancels the ask: nothing reaches the next context', async ($, on) => {
  const prompts: string[] = []
  nearlyFull(on, prompts)
  on('model.fork', () => ({ value: { isAnswered: true, text: HANDOFF, usage: { input_tokens: 1, output_tokens: 1, cache_read_input_tokens: 0, cache_creation_input_tokens: 0 } } }))
  on('fs.write', () => ({ value: undefined }))
  on('session.compact', () => ({ messages: [{ role: 'user', text: 'core summary', toolUses: [] }] }))
  engine(on)
  await $.classic.SessionStart({ source: 'startup', transcript_path: TRANSCRIPT })
  await $.turn.start({ turnId: 't1' } as never)
  await $.session.measure(FULL as never)
  const result = await $.session.compact({ trigger: 'auto', messages: [] })
  expect(textOf(result).includes('Takeoff')).toBe(true)
  await $.turn.complete({ turnId: 't1', reason: 'end_turn', answer: '' } as never)
  expect(prompts.length).toBe(0)
})

test('an ask idle at the moment is sent at once', async ($, on) => {
  const prompts: string[] = []
  nearlyFull(on, prompts)
  engine(on)
  await $.classic.SessionStart({ source: 'startup', transcript_path: TRANSCRIPT })
  await $.session.measure(FULL as never)
  expect(prompts.length).toBe(1)
})

test('a stale handoff ask that still arrives is dropped; other prompts pass', async ($, on) => {
  const prompts: string[] = []
  nearlyFull(on, prompts)
  engine(on)
  await $.classic.SessionStart({ source: 'startup', transcript_path: TRANSCRIPT })
  const stale = await $.prompt.submit({
    text: `Handoff: the context is 95% full and will be cleared soon. Finish...\n${DIR}/2026-11-04T10-37-52.md\n\nUse this template.`,
    origin: { kind: 'plugin', name: 'handoff' },
  } as never)
  expect('drop' in (stale as object)).toBe(true)
  await $.prompt.submit({ text: 'hello', origin: { kind: 'composer' } } as never)
  expect(prompts).toEqual(['hello'])
})

// 2026-11, measured on a month of sessions (bench/): every handoff the AGENT wrote was followed by
// the engine's own summary, not by a takeoff. Two causes. The engine had a summary computed ahead of
// time and installed it; and the plugin's own `$.session.compact()` starts beneath the plugin, so
// its `session.compact` hook never saw that compaction. The state was then never reset, so every
// later turn started one more compaction.
test('no summary is computed ahead of time for the main conversation; a subagent keeps its own', async ($, on) => {
  let coreRan = 0
  on('session.compact', () => {
    coreRan += 1
    return { messages: [{ role: 'user', text: 'core summary', toolUses: [] }] }
  })
  engine(on)
  await $.classic.SessionStart({ source: 'startup', transcript_path: TRANSCRIPT })
  const main = await $.session.compact({ trigger: 'precompute', messages: [] })
  expect('skip' in (main as object)).toBe(true)
  expect(coreRan).toBe(0)
  const sub = await $.session.compact({ trigger: 'precompute', messages: [], agentId: 'a1' })
  expect(textOf(sub)).toBe('core summary')
})

test('a written handoff clears the context with the /compact command, once, and never with a second compaction', async ($, on) => {
  const prompts: string[] = []
  const commands: string[] = []
  let waits = 0
  let ownCompactions = 0
  nearlyFull(on, prompts)
  on('tool.call', () => ({ result: { text: 'written' } }))
  on('command.run', (_, e) => {
    commands.push(e.command)
    return { text: '' }
  })
  on('session.compact', () => {
    ownCompactions += 1
    return { messages: [{ role: 'user', text: 'core summary', toolUses: [] }] }
  })
  // The wait ends at once: what was to run after it runs in the next steps of the event loop.
  on('clock.after', () => {
    waits += 1
    return { value: undefined }
  })
  const settle = async () => {
    for (let i = 0; i < 50; i += 1) await Promise.resolve()
  }
  engine(on)
  await $.classic.SessionStart({ source: 'startup', transcript_path: TRANSCRIPT })
  await $.session.measure(FULL as never)
  const path = /\n(\S+\.md)\n/.exec(prompts[0] ?? '')?.[1] ?? ''
  await $.turn.start({ turnId: 't1' } as never)
  await $.tool.call({ tool: 'Write', file_path: path, content: HANDOFF })
  await $.turn.complete({ turnId: 't1', reason: 'end_turn', answer: '' } as never)
  await settle()
  expect(waits).toBe(1)
  expect(commands).toEqual(['compact'])
  expect(ownCompactions).toBe(0)

  // The compaction did not come back as a takeoff (the engine refused it, say): the next turns
  // must not start another one.
  await $.turn.start({ turnId: 't2' } as never)
  await $.turn.complete({ turnId: 't2', reason: 'end_turn', answer: '' } as never)
  await settle()
  expect(waits).toBe(1)
  expect(commands).toEqual(['compact'])
})
