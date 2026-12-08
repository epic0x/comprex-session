#!/usr/bin/env node
// Benchmark for handoff: what a clear of the context costs, measured on your own Claude Code
// sessions. It reads the session transcripts Claude Code keeps on disk and compares every clear
// that became a takeoff from a handoff with every clear that used Claude Code's own summary.
//
//   node bench/benchmark.mjs                 a Markdown report
//   node bench/benchmark.mjs --json          the same numbers as JSON
//   node bench/benchmark.mjs --since 2026-11-01
//   node bench/benchmark.mjs --min-before 500000   only clears of a context at least this large
//
// It prints numbers only: no text of a session, a summary or a handoff leaves the files.
// Nothing is sent anywhere. Node 18 or later, no packages.

import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import readline from 'node:readline'

const args = process.argv.slice(2)
const flag = name => args.includes(`--${name}`)
const value = (name, fallback) => {
  const i = args.indexOf(`--${name}`)
  return i >= 0 && args[i + 1] ? args[i + 1] : fallback
}

const HOME = value('home', path.join(os.homedir(), '.claude'))
const SINCE = value('since', '')
const MIN_BEFORE = Number(value('min-before', '500000'))
/** How many model requests after a clear are added up. */
const REQUESTS = Number(value('requests', '20'))
const TAKEOFF_HEAD = 'Takeoff: the context was cleared after a handoff'

function textOf(message) {
  const content = message?.content
  if (typeof content === 'string') return content
  if (!Array.isArray(content)) return ''
  return content.map(part => (typeof part?.text === 'string' ? part.text : '')).join('')
}

/** What one model request read: the whole context it was sent. */
function contextOf(usage) {
  return (usage.input_tokens || 0) + (usage.cache_read_input_tokens || 0) + (usage.cache_creation_input_tokens || 0)
}

/** Every clear of the main conversation in one transcript. */
async function clearsIn(file) {
  const clears = []
  let open = null // the clear whose following requests are still being counted
  let seen = new Set()
  let touched = new Set() // files the current context has read or written
  let counted = new Set() // tool calls already counted (one call can be on several lines)
  const lines = readline.createInterface({ input: fs.createReadStream(file), crlfDelay: Infinity })
  for await (const line of lines) {
    // Cheap filter first: transcripts are large, and only three kinds of line matter.
    if (!line.includes('"compact_boundary"') && !line.includes('"usage"') && !(open && open.kind === '')) continue
    let entry
    try {
      entry = JSON.parse(line)
    } catch {
      continue
    }
    if (entry.isSidechain) continue // a subagent's own transcript lines

    if (entry.type === 'system' && entry.subtype === 'compact_boundary') {
      const meta = entry.compactMetadata || {}
      open = {
        at: entry.timestamp || '',
        kind: '',
        trigger: meta.trigger || '',
        precomputed: Boolean(meta.precomputed),
        before: meta.preTokens,
        after: meta.postTokens,
        kept: meta.preservedMessages?.uuids?.length ?? 0,
        durationMs: meta.durationMs,
        chars: 0,
        requests: [],
        // What the agent did in the requests that are counted, as signs of lost knowledge.
        reads: 0,
        readAgain: 0,
        questions: 0,
        transcriptLookups: 0,
        earlier: touched,
      }
      seen = new Set()
      touched = new Set()
      clears.push(open)
      continue
    }
    if (entry.type === 'assistant' && Array.isArray(entry.message?.content)) {
      const id = entry.message.id || entry.requestId || entry.uuid
      const inWindow = open && (seen.has(id) || open.requests.length < REQUESTS)
      for (const part of entry.message.content) {
        if (part?.type !== 'tool_use' || counted.has(part.id)) continue
        counted.add(part.id)
        const file = typeof part.input?.file_path === 'string' ? part.input.file_path : ''
        if (inWindow) {
          if (part.name === 'AskUserQuestion') open.questions += 1
          if (part.name === 'Bash' && /\.claude\/projects\/\S*\.jsonl/.test(String(part.input?.command || ''))) open.transcriptLookups += 1
          // Claude Code's own files (memory, handoffs) are read on purpose after a clear: not counted.
          if (part.name === 'Read' && file && !file.includes('/.claude/')) {
            open.reads += 1
            if (open.earlier.has(file)) open.readAgain += 1
          }
        }
        if (file && ['Read', 'Edit', 'Write', 'NotebookEdit'].includes(part.name)) touched.add(file)
      }
    }
    if (!open) continue

    if (open.kind === '' && entry.type === 'user') {
      // The first message of the new context says what it was cleared to.
      const text = textOf(entry.message)
      if (text.startsWith(TAKEOFF_HEAD)) open.kind = 'takeoff'
      else if (entry.isCompactSummary) open.kind = 'summary'
      else open.kind = 'other'
      open.chars = text.length
      continue
    }

    const usage = entry.message?.usage
    if (entry.type === 'assistant' && usage && open.requests.length < REQUESTS) {
      // One request is written as several lines (one per content block) with the same usage.
      const id = entry.message.id || entry.requestId || entry.uuid
      if (seen.has(id)) continue
      seen.add(id)
      const context = contextOf(usage)
      if (context > 0) open.requests.push(context)
    }
  }
  return clears
}

function quantile(sorted, q) {
  if (!sorted.length) return null
  const position = (sorted.length - 1) * q
  const low = Math.floor(position)
  const high = Math.ceil(position)
  return Math.round(sorted[low] + (sorted[high] - sorted[low]) * (position - low))
}

function stats(values) {
  const sorted = values.filter(v => typeof v === 'number' && Number.isFinite(v)).sort((a, b) => a - b)
  if (!sorted.length) return null
  return {
    n: sorted.length,
    min: sorted[0],
    p25: quantile(sorted, 0.25),
    median: quantile(sorted, 0.5),
    p75: quantile(sorted, 0.75),
    max: sorted[sorted.length - 1],
  }
}

function average(values) {
  return values.length ? Math.round((100 * values.reduce((a, b) => a + b, 0)) / values.length) / 100 : null
}

function describe(clears) {
  const full = clears.filter(c => c.requests.length >= REQUESTS)
  return {
    clears: clears.length,
    before: stats(clears.map(c => c.before)),
    after: stats(clears.map(c => c.after)),
    reduction: stats(clears.filter(c => c.before && c.after !== undefined).map(c => c.before / c.after)),
    chars: stats(clears.map(c => c.chars)),
    kept: stats(clears.map(c => c.kept)),
    durationMs: stats(clears.map(c => c.durationMs)),
    firstRequest: stats(clears.filter(c => c.requests.length).map(c => c.requests[0])),
    nextRequests: stats(full.map(c => c.requests.reduce((a, b) => a + b, 0))),
    after20: {
      clears: full.length,
      reads: average(full.map(c => c.reads)),
      readAgain: average(full.map(c => c.readAgain)),
      clearsWithReadAgain: full.filter(c => c.readAgain > 0).length,
      questions: average(full.map(c => c.questions)),
      clearsWithQuestion: full.filter(c => c.questions > 0).length,
      transcriptLookups: average(full.map(c => c.transcriptLookups)),
      clearsWithTranscriptLookup: full.filter(c => c.transcriptLookups > 0).length,
    },
  }
}

function handoffFiles() {
  const root = path.join(HOME, 'handoffs')
  const files = []
  if (!fs.existsSync(root)) return files
  for (const project of fs.readdirSync(root)) {
    const dir = path.join(root, project)
    if (!fs.statSync(dir).isDirectory()) continue
    for (const name of fs.readdirSync(dir)) {
      if (!name.endsWith('.md')) continue
      if (SINCE && name.slice(0, 10) < SINCE) continue
      const text = fs.readFileSync(path.join(dir, name), 'utf8')
      files.push({ auto: name.endsWith('-auto.md'), chars: text.length, words: text.split(/\s+/).filter(Boolean).length })
    }
  }
  return files
}

async function main() {
  const root = path.join(HOME, 'projects')
  if (!fs.existsSync(root)) {
    console.error(`No transcripts found: ${root} does not exist.`)
    process.exit(1)
  }
  let transcripts = 0
  const all = []
  for (const project of fs.readdirSync(root)) {
    const dir = path.join(root, project)
    if (!fs.statSync(dir).isDirectory()) continue
    for (const name of fs.readdirSync(dir)) {
      if (!name.endsWith('.jsonl')) continue
      transcripts++
      for (const clear of await clearsIn(path.join(dir, name))) {
        delete clear.earlier
        all.push(clear)
      }
    }
  }

  const inRange = all.filter(c => !SINCE || c.at.slice(0, 10) >= SINCE)
  const large = inRange.filter(c => (c.before || 0) >= MIN_BEFORE)
  const takeoff = large.filter(c => c.kind === 'takeoff')
  const summary = large.filter(c => c.kind === 'summary')
  const files = handoffFiles()

  const result = {
    transcripts,
    clears: inRange.length,
    measured: large.length,
    minBefore: MIN_BEFORE,
    requests: REQUESTS,
    since: SINCE || null,
    from: large.map(c => c.at).sort()[0]?.slice(0, 10) ?? null,
    to: large.map(c => c.at).sort().pop()?.slice(0, 10) ?? null,
    takeoff: describe(takeoff),
    summary: describe(summary),
    summaryPrecomputed: describe(summary.filter(c => c.precomputed)),
    summaryComputed: describe(summary.filter(c => !c.precomputed)),
    handoffFiles: {
      files: files.length,
      byAgent: files.filter(f => !f.auto).length,
      byFallback: files.filter(f => f.auto).length,
      chars: stats(files.map(f => f.chars)),
      words: stats(files.map(f => f.words)),
    },
  }

  if (flag('json')) {
    console.log(JSON.stringify(result, null, 2))
    return
  }
  console.log(report(result))
}

const n = v => (v === null || v === undefined ? 'n/a' : v.toLocaleString('en-US'))
const mid = s => (s ? n(s.median) : 'n/a')
const span = s => (s ? `${n(s.min)} to ${n(s.max)}` : 'n/a')
const share = (a, b) => (a && b ? `${(100 * (1 - a.median / b.median)).toFixed(0)}% less` : 'n/a')

function report(r) {
  const t = r.takeoff
  const s = r.summary
  const row = (label, pick, compare = true) =>
    `| ${label} | ${mid(pick(t))} | ${mid(pick(s))} | ${compare ? share(pick(t), pick(s)) : ''} |`
  const out = []
  out.push(`Transcripts read: ${n(r.transcripts)}. Clears found: ${n(r.clears)}; measured (context of at least ${n(r.minBefore)} tokens before the clear): ${n(r.measured)}, from ${r.from} to ${r.to}.`)
  out.push('')
  out.push(`| Median | Takeoff from a handoff (${t.clears} clears) | Claude Code's summary (${s.clears} clears) | Difference |`)
  out.push('|---|---:|---:|---:|')
  out.push(row('Context before the clear, tokens', x => x.before, false))
  out.push(row('Conversation after the clear, tokens', x => x.after))
  out.push(`| Times smaller than before | ${mid(t.reduction)}x | ${mid(s.reduction)}x | |`)
  out.push(row('First request after the clear, tokens read', x => x.firstRequest))
  out.push(row(`Next ${r.requests} requests after the clear, tokens read in total`, x => x.nextRequests))
  out.push(row('First message of the new context, characters', x => x.chars))
  out.push(row('Earlier messages kept beside it', x => x.kept, false))
  out.push('')
  out.push('Ranges (lowest to highest):')
  out.push('')
  out.push('| | Takeoff from a handoff | Claude Code\'s summary |')
  out.push('|---|---:|---:|')
  out.push(`| Conversation after the clear, tokens | ${span(t.after)} | ${span(s.after)} |`)
  out.push(`| First request after the clear, tokens read | ${span(t.firstRequest)} | ${span(s.firstRequest)} |`)
  out.push(`| Next ${r.requests} requests, tokens read in total (clears with that many: ${t.nextRequests?.n ?? 0} and ${s.nextRequests?.n ?? 0}) | ${span(t.nextRequests)} | ${span(s.nextRequests)} |`)
  out.push('')
  const a = t.after20
  const b = s.after20
  const of = (count, d) => (d.clears ? `${count} of ${d.clears}` : 'n/a')
  out.push(`What the agent did in the ${r.requests} requests after the clear (clears with that many requests):`)
  out.push('')
  out.push('| | Takeoff from a handoff | Claude Code\'s summary |')
  out.push('|---|---:|---:|')
  out.push(`| Files read, average per clear | ${n(a.reads)} | ${n(b.reads)} |`)
  out.push(`| Files read again (read or written before the clear), average | ${n(a.readAgain)} | ${n(b.readAgain)} |`)
  out.push(`| Clears after which a file was read again | ${of(a.clearsWithReadAgain, a)} | ${of(b.clearsWithReadAgain, b)} |`)
  out.push(`| Clears after which the agent asked the person a question | ${of(a.clearsWithQuestion, a)} | ${of(b.clearsWithQuestion, b)} |`)
  out.push(`| Clears after which the agent searched the old transcript | ${of(a.clearsWithTranscriptLookup, a)} | ${of(b.clearsWithTranscriptLookup, b)} |`)
  out.push('')
  out.push('Time the clear took, median seconds:')
  out.push('')
  out.push('| | Clears | Seconds |')
  out.push('|---|---:|---:|')
  const seconds = d => (d.durationMs ? (d.durationMs.median / 1000).toFixed(1) : 'n/a')
  out.push(`| Takeoff from a handoff | ${t.clears} | ${seconds(t)} |`)
  out.push(`| Claude Code's summary, written at the clear | ${r.summaryComputed.clears} | ${seconds(r.summaryComputed)} |`)
  out.push(`| Claude Code's summary, written ahead of time | ${r.summaryPrecomputed.clears} | ${seconds(r.summaryPrecomputed)} |`)
  out.push('')
  const h = r.handoffFiles
  out.push(`Handoff files on disk: ${n(h.files)} (${n(h.byAgent)} written by the agent, ${n(h.byFallback)} by the fallback). Median ${mid(h.chars)} characters, ${mid(h.words)} words; largest ${n(h.chars?.max)} characters.`)
  return out.join('\n')
}

await main()
