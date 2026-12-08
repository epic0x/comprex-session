const fs = require('fs');
const path = require('path');
const os = require('os');

// Which agent runs the hook: "claude" (default, the plugin) or "qwen" (hooks added by scripts/install.js).
const argAgent = process.argv.find(a => a.startsWith('--agent='));
const AGENT = argAgent ? argAgent.slice(8).toLowerCase() : 'claude';

// Hook input arrives as JSON on stdin.
function readInput() {
  try { return JSON.parse(fs.readFileSync(0, 'utf8').replace(/^﻿/, '').trim() || '{}'); } catch { return {}; }
}

// handoff.md lives in the project root.
function handoffPath(input) {
  const dir = process.env.CLAUDE_PROJECT_DIR || input.cwd || process.cwd();
  return path.join(dir, 'handoff.md');
}

// Temp file where PreCompact records when this compaction started (read by after-compact.js).
function stampPath(input) {
  const id = String(input.session_id || 'nosession').replace(/[^\w-]/g, '_');
  return path.join(os.tmpdir(), `handoff-${id}.start`);
}
// Same minute format as the "_Auto-written ... at <time> UTC_" header line.
function utcMinute(ms) { return new Date(ms).toISOString().replace('T', ' ').slice(0, 16); }

// Real FAILED entries only: lines that start with an optional bullet/number, then "FAILED:"
// (bold "**FAILED:**" and "**FAILED**:" are accepted too).
const PREFIX = String.raw`^(?:[-*]\s+|\d+[.)]\s+)?(?:\*\*FAILED:\*\*|\*\*FAILED\*\*:|FAILED:)\s*`;
const FAILED_RE = new RegExp(PREFIX + '(.*)$');
function failedLines(text) {
  const out = [];
  for (const line of (text || '').split(/\r?\n/)) {
    const m = line.trim().match(FAILED_RE);
    if (!m || !m[1]) continue;
    const item = `- FAILED: ${m[1].trim()}`;   // normalised bullet style
    if (out.some(o => sameFailure(o, item))) continue;
    out.push(item);
  }
  return out;
}
// Two FAILED lines describe the same failure if their keys match, or if Claude reworded it:
// at least 75% of the shorter item's words (3+ letters) also appear in the other one.
// If each item names a file the other does not (e.g. "harness.js" vs "edge.js"), they are different failures.
function wordsOf(s) { return new Set(failedKey(s).match(/[a-z0-9]{3,}/g) || []); }
function filesOf(s) { return new Set(failedKey(s).match(/[\w-]+\.[a-z][a-z0-9]{0,4}\b/g) || []); }
function sameFailure(a, b) {
  if (failedKey(a) === failedKey(b)) return true;
  const FA = filesOf(a), FB = filesOf(b);
  if ([...FA].some(f => !FB.has(f)) && [...FB].some(f => !FA.has(f))) return false;
  const A = wordsOf(a), B = wordsOf(b);
  const small = Math.min(A.size, B.size);
  if (small < 4) return false;
  let n = 0;
  for (const w of A) if (B.has(w)) n++;
  return n / small >= 0.75;
}
// Comparison key: the text after "FAILED:", whitespace collapsed, case-insensitive.
function failedKey(s) {
  return s.trim().replace(new RegExp(PREFIX), '').replace(/\s+/g, ' ').trim().toLowerCase();
}

// Hidden marker recording which session wrote the file.
function sessionOf(text) {
  const m = (text || '').match(/<!--\s*handoff-session:\s*([^\s]+)\s*-->/);
  return m ? m[1] : null;
}
// FAILED items from the existing handoff.md that belong to this session.
// Files with no marker (for example written by /handoff) count as this session.
function previousFailed(file, sessionId) {
  let text;
  try { text = fs.readFileSync(file, 'utf8'); } catch { return []; }
  const owner = sessionOf(text);
  if (owner && sessionId && owner !== sessionId) return [];
  return failedLines(text);
}

module.exports = { AGENT, fs, path, readInput, handoffPath, stampPath, utcMinute, failedLines, failedKey, sameFailure, previousFailed };
