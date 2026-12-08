import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register, SessionMessage } from 'claude-code'

import type { HandoffState } from '../types'

// Handoff / takeoff (Salman 2026-11-02). Before the context is full, the agent
// that did the work writes a handoff from its full context; the context is
// cleared to that handoff (takeoff) instead of a generic summary. If the agent
// could not write one in time, the same model writes it over the same
// conversation (a fork, served from the prompt cache). Anything that fails
// falls back to Claude Code's own compaction: never an empty context.

/** Ask for the handoff at this share of the auto-compaction point. */
const TRIGGER = 0.9
/** A handoff shorter than this is not a handoff: fall back. */
const MIN_CHARS = 300
/** Takeoff loads at most this much of a handoff (about 6,000 tokens); the
 * rest stays in the file. A takeoff must leave the window nearly empty. */
const MAX_TAKEOFF_CHARS = 24_000

const INITIAL: HandoffState = {
  transcriptPath: '', threshold: 0, asked: false, pendingPath: '', ready: false, clearing: false, due: false, percent: null, inTurn: false,
}
const S = atom({ plugin: 'handoff', key: 's' } as const, INITIAL)

const TEMPLATE = `# Handoff
(At most about 1,500 words: state, not history. The full transcript stays on disk for exact detail.)

## Goal
What the person wants, in their own words where they gave them (quote short phrases).

## Rules and decisions
Every decision made and every rule the person set for this work, with the reason when known.

## Done
What is finished: commits (hashes), files changed, tests run and their exact results, things verified.

## In progress
What was being done at the moment of this handoff, exactly where it stopped.

## Next step
The single next action, concrete enough to start without asking.

## Open items
Everything else still to do, waiting on the person, or not yet decided. Risks.

## How to run things
Commands, ports, paths, accounts used, and anything that must not be done.

## Key files
Paths that matter, one line each on why.`

function handoffDir(transcriptPath: string): string {
  // <home>/.claude/projects/<project-key>/<session>.jsonl -> <home>/.claude/handoffs/<project-key>
  const parts = transcriptPath.split('/')
  const i = parts.lastIndexOf('projects')
  if (i < 1 || i + 1 >= parts.length) return ''
  return [...parts.slice(0, i), 'handoffs', parts[i + 1]].join('/')
}

function stamp(now: number): string {
  return new Date(now).toISOString().replace(/[:.]/g, '-').slice(0, 19)
}

const ASK_HEAD = 'Handoff: the context is'

function askText(path: string, percent: number | null): string {
  return (
    `${ASK_HEAD} ${percent === null ? 'nearly' : `${percent}%`} full and will be cleared soon. ` +
    `Finish only the step you are on, save anything durable to memory as you normally do, then write a ` +
    `handoff with the Write tool to exactly this path:\n${path}\n\n` +
    `Use this template. Be concrete and complete: after the clear, this file is all you will have.\n\n` +
    `${TEMPLATE}\n\nAfter writing it, end your turn. The context is then cleared and you continue from the handoff.`
  )
}

function takeoffText(handoff: string, path: string, transcriptPath: string): string {
  return (
    `Takeoff: the context was cleared after a handoff. Continue the work from "Next step" below, as seamlessly as ` +
    `possible, without asking the person to repeat anything.\n` +
    `Handoff file: ${path}\n` +
    (transcriptPath
      ? `Exact detail, only if you need it: the full transcript is ${transcriptPath} (JSONL, one message per ` +
        `line, some lines huge: search it with grep or jq and cap what you print; never cat or tail it raw).\n`
      : '') +
    `\n${
      handoff.length > MAX_TAKEOFF_CHARS
        ? `${handoff.slice(0, MAX_TAKEOFF_CHARS)}\n\n[The handoff is longer: read the rest in the file above.]`
        : handoff
    }`
  )
}

function toolTarget(input: { readonly [x: string]: unknown }): string {
  for (const key of ['file_path', 'path', 'command', 'pattern', 'url', 'query', 'description']) {
    const value = input[key]
    if (typeof value === 'string' && value) return value.length > 160 ? `${value.slice(0, 160)}...` : value
  }
  return ''
}

/** The messages being compacted, as text for the model: the newest kept when long. */
function transcriptText(messages: readonly SessionMessage[]): string {
  const lines = messages.map(m => {
    // What each tool touched (a file, a command, a pattern), not just its name:
    // a handoff that cannot say which file was edited is missing what matters.
    const tools = m.toolUses.length
      ? ` [tools: ${m.toolUses.map(t => `${t.tool}(${toolTarget(t.input)})`).join(', ')}]`
      : ''
    return `${m.role === 'user' ? 'USER' : 'ASSISTANT'}: ${m.text}${tools}`
  })
  const all = lines.join('\n\n')
  // Room for the model's window: the end of a session is what a handoff needs most.
  return all.length > 400_000 ? `[earlier part cut]\n\n${all.slice(-400_000)}` : all
}

async function newestHandoff($: EngineInterface, dir: string): Promise<string> {
  const entries = await $.fs.list(dir)
  const files = [...entries]
    .filter(e => e.kind === 'file' && e.name.endsWith('.md'))
    .sort((a, b) => b.mtimeMs - a.mtimeMs)
  const newest = files[0]
  return newest ? `${dir}/${newest.name}` : ''
}

async function remember($: EngineInterface, path: string | undefined): Promise<void> {
  if (path) await update($, S, s => (s.transcriptPath === path ? s : { ...s, transcriptPath: path }))
}

/** Clear the context now. The compaction must come back through this plugin's
 * own `session.compact` hook to become a takeoff. A plugin's own
 * `$.session.compact()` does not: it starts beneath the plugin, so the engine
 * answered it with its own summary (seen 2026-11, in every session where the
 * agent wrote the handoff). The `/compact` command starts at the top, as the
 * person's does. `$.session.compact()` stays as the way out where the command
 * cannot run: the context is still cleared, to the engine's summary. */
async function clear($: EngineInterface): Promise<void> {
  try {
    await $.command.run({ command: 'compact' })
  } catch {
    await $.session.compact().catch(() => undefined)
  }
}

export const register: Register = on => {
  // Only classic events carry the transcript path: record it early and often.
  on('classic.SessionStart', async ($, e, next) => {
    await remember($, e.transcript_path)
    return next(e)
  }).catch(($, e, next) => next(e))
  on('classic.UserPromptSubmit', async ($, e, next) => {
    await remember($, e.transcript_path)
    return next(e)
  }).catch(($, e, next) => next(e))

  on('session.start', async ($, e, next) => {
    await $.command.register({ name: 'handoff', description: 'Write a handoff now, then clear the context and take off from it' })
    await $.command.register({ name: 'takeoff', description: "Continue from this project's latest handoff" })
    return next(e)
  }).catch(($, e, next) => next(e))

  // 1. Nearly full: ask the agent to hand off (it runs once the turn is idle).
  on('session.measure', async ($, e, next) => {
    const done = await next(e)
    const s = await read($, S)
    if (s.asked || !s.transcriptPath || e.context.tokens === undefined) return done
    let threshold = s.threshold
    if (!threshold) {
      const usage = await $.session.usage({ breakdown: 'summary' })
      const b = usage.context.breakdown
      threshold = (b?.isAutoCompactEnabled && b.autoCompactThreshold) || b?.rawMaxTokens || e.context.window
      await update($, S, x => ({ ...x, threshold }))
    }
    if (e.context.tokens < TRIGGER * threshold) return done
    const dir = handoffDir(s.transcriptPath)
    if (!dir) return done
    const path = `${dir}/${stamp(await $.clock.now())}.md`
    const percent = e.context.percent ?? null
    // NEVER queue the ask behind a running turn (11-04 bug: a long turn ran on,
    // auto-compaction cleared the context first, and the queued ask survived
    // the clear and reached the NEXT context, stale). Idle: ask now. In a
    // turn: ask when it ends (turn.complete), unless a compaction came first.
    await update($, S, x => ({ ...x, asked: true, pendingPath: path, ready: false, clearing: false, due: x.inTurn, percent }))
    $.ui.toast('handoff: context nearly full, asking for a handoff')
    if (!(await read($, S)).inTurn) void $.prompt.submit({ text: askText(path, percent) })
    return done
  }).catch(($, e, next) => next(e))

  // The main thread's turns: whether an ask now would be queued behind one.
  on('turn.start', async ($, e, next) => {
    if (e.agentId === undefined) await update($, S, x => ({ ...x, inTurn: true }))
    return next(e)
  }).catch(($, e, next) => next(e))

  // A handoff ask whose path is no longer the pending one is stale (the
  // context was already cleared, or a newer ask replaced it): drop it.
  on('prompt.submit', async ($, e, next) => {
    if (e.origin.kind === 'plugin' && e.origin.name === 'handoff' && e.text.startsWith(ASK_HEAD)) {
      const s = await read($, S)
      const path = /\n(\S+\.md)\n/.exec(e.text)?.[1] ?? ''
      if (!s.asked || s.ready || path !== s.pendingPath) return { drop: 'handoff: a stale handoff request was dropped' }
    }
    return next(e)
  }).catch(($, e, next) => next(e))

  // 2. The agent wrote the asked handoff: mark it ready.
  on('tool.call', { tool: 'Write' }, async ($, e, next) => {
    const ran = await next(e)
    if (e.agentId !== undefined) return ran
    const s = await read($, S)
    const path = (e as { file_path?: string }).file_path
    if (s.pendingPath && path === s.pendingPath) await update($, S, x => ({ ...x, ready: true }))
    return ran
  }).catch(($, e, next) => next(e))

  // 3. The turn that wrote it ended: clear the context into it.
  on('turn.complete', async ($, e, next) => {
    const done = await next(e)
    if (e.agentId !== undefined) return done
    await update($, S, x => ({ ...x, inTurn: false }))
    const s = await read($, S)
    if (s.due && !s.ready && s.pendingPath) {
      await update($, S, x => ({ ...x, due: false }))
      void $.prompt.submit({ text: askText(s.pendingPath, s.percent) })
      return done
    }
    if (s.ready && !s.clearing) {
      // Once per handoff: if this compaction does not come back as a takeoff,
      // the handoff stays ready for the next one, and no turn starts another.
      await update($, S, x => ({ ...x, clearing: true }))
      $.clock.after(300, () => void clear($))
    }
    return done
  }).catch(($, e, next) => next(e))

  // 4. Every compaction of the main thread becomes a takeoff.
  on('session.compact', async ($, e, next) => {
    if (e.agentId !== undefined) return next(e)
    // A summary computed ahead of time is installed at the next compaction in
    // place of whatever a hook would answer then (seen 2026-11: every handoff
    // the agent wrote was followed by that summary, not by a takeoff). The
    // takeoff is this conversation's compaction, so none is computed ahead.
    if (e.trigger === 'precompute') return { skip: 'handoff: the handoff is this conversation\'s compaction' }
    const s = await read($, S)
    let path = s.ready ? s.pendingPath : ''
    let handoff = path ? await $.fs.read(path).catch(() => '') : ''
    if (handoff.length < MIN_CHARS) {
      // Not written in time (auto-compaction struck mid-turn): the same model
      // writes it now. First over the same conversation (a fork, served from
      // the prompt cache); where there is nothing to fork (a resumed session
      // before its first turn), from the messages being compacted.
      const ask = `Write a handoff of this whole session for yourself, using exactly this template. Output only the handoff.\n\n${TEMPLATE}`
      const forked = await $.model.fork({ prompt: `${ask}\n\nThe session is everything above.` })
      if (forked.isAnswered && forked.text.length >= MIN_CHARS) {
        handoff = forked.text
      } else {
        const written = await $.model.complete({
          model: await $.session.model(),
          prompt: `${ask}\n\nThe session:\n\n${transcriptText(e.messages)}`,
          maxTokens: 8000,
        })
        if (!written.isAnswered || written.text.length < MIN_CHARS) return next(e)
        handoff = written.text
      }
      const dir = handoffDir(s.transcriptPath)
      path = dir ? `${dir}/${stamp(await $.clock.now())}-auto.md` : ''
      if (path) await $.fs.write(path, handoff)
    }
    await update($, S, x => ({ ...x, asked: false, pendingPath: '', ready: false, clearing: false, due: false, percent: null }))
    $.ui.toast('handoff: context cleared, taking off from the handoff')
    return { messages: [{ role: 'user', text: takeoffText(handoff, path || '(not saved)', s.transcriptPath), toolUses: [] }] }
  }).catch(($, e, next) => next(e))

  // /handoff: ask for one now. /takeoff: continue from the newest one.
  on('command.run', { command: 'handoff' }, async $ => {
    const s = await read($, S)
    const dir = handoffDir(s.transcriptPath)
    if (!dir) return { text: 'handoff: the transcript path is not known yet; send any message first.' }
    const path = `${dir}/${stamp(await $.clock.now())}.md`
    await update($, S, x => ({ ...x, asked: true, pendingPath: path, ready: false, clearing: false, due: false }))
    return { text: `Writing a handoff to ${path}`, context: [askText(path, null)] }
  })
  on('command.run', { command: 'takeoff' }, async $ => {
    const s = await read($, S)
    const dir = handoffDir(s.transcriptPath)
    const path = dir ? await newestHandoff($, dir).catch(() => '') : ''
    if (!path) return { text: 'takeoff: no handoff for this project yet.' }
    const handoff = await $.fs.read(path)
    return { text: `Taking off from ${path}`, context: [takeoffText(handoff, path, '')] }
  })
}
