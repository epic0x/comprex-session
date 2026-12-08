// Core behaviour: summary cleanup, FAILED carry-over, session separation, after-compact messages.
// Run: node tests/harness.test.js   (HK_SCRIPTS=<dir> tests another copy of scripts/)
const { execFileSync } = require('child_process');
const fs = require('fs'), path = require('path'), os = require('os');
const P = (process.env.HK_SCRIPTS || path.join(__dirname, '..', 'scripts')) + path.sep;
const D = fs.mkdtempSync(path.join(os.tmpdir(), 'hk-harness-'));
const F = path.join(D, 'handoff.md');
const run = (s, input) => execFileSync('node', [P + s], { input: JSON.stringify({ cwd: D, ...input }), env: { ...process.env, CLAUDE_PROJECT_DIR: '' }, stdio: ['pipe', 'pipe', 'ignore'] }).toString();
let pass = 0, fail = 0;
const ok = (name, c) => { c ? pass++ : fail++; console.log((c ? 'PASS ' : 'FAIL ') + name); };
const reset = () => { try { fs.unlinkSync(F); } catch {} };

// a) real shape, analysis mentions </analysis> inline, summary mentions tags inline
reset();
run('post-compact.js', { session_id: 'H1', trigger: 'manual', compact_summary:
`<analysis>
thinking about the \`</analysis>\` tag and \`<summary>\` text
</analysis>

<summary>
## 1. Goal
Keep \`<summary>\` mentions and \`</summary>\` too.
## 5. What failed and why
- FAILED: approach A - broke
1. FAILED: approach B - broke
</summary>` });
let t = fs.readFileSync(F, 'utf8');
ok('a: analysis removed', !t.includes('thinking about'));
ok('a: wrapper removed', !/^<\/?summary>$/m.test(t));
ok('a: inline mentions kept', t.includes('Keep `<summary>` mentions and `</summary>` too.'));
ok('a: session marker', t.includes('<!-- handoff-session: H1 -->'));
ok('a: trigger in header', t.includes('from the manual compaction'));
ok('a: no tmp left', !fs.readdirSync(D).some(f => f.endsWith('.tmp')));

// b) no wrapper, inline mentions of both tags: nothing lost
reset();
run('post-compact.js', { session_id: 'H1', compact_summary: 'Intro line\nmentions `<summary>` here\nmiddle\nand `</summary>` here\nOutro line' });
t = fs.readFileSync(F, 'utf8');
ok('b: intro kept', t.includes('Intro line'));
ok('b: outro kept', t.includes('Outro line'));

// c) carry-over: dropped item kept once, bullet-style duplicate not doubled, mentions ignored
reset();
run('post-compact.js', { session_id: 'H1', compact_summary: '## 5\n- FAILED: alpha - x\n- FAILED: beta - y\nThe spec says prefix with "FAILED:" here' });
run('post-compact.js', { session_id: 'H1', compact_summary: '## 5\n1. FAILED:  Alpha -  x' });
t = fs.readFileSync(F, 'utf8');
const carried = t.split('## Earlier FAILED items (carried over)')[1] || '';
ok('c: beta carried', carried.includes('- FAILED: beta - y'));
ok('c: alpha not duplicated', !carried.toLowerCase().includes('alpha'));
ok('c: spec mention not carried', !carried.includes('spec says'));

// pre-compact lists this session's items, normalised
let pre = run('pre-compact.js', { session_id: 'H1' });
ok('pre: lists beta', pre.includes('- FAILED: beta - y'));
ok('pre: lists alpha as bullet', pre.includes('- FAILED: Alpha -  x') || pre.includes('- FAILED: Alpha - x'));
// other session: no carry-over into pre or post
pre = run('pre-compact.js', { session_id: 'H2' });
ok('pre: other session gets no old items', !pre.includes('FAILED items were recorded'));
run('post-compact.js', { session_id: 'H2', compact_summary: '## 1\nnew task' });
t = fs.readFileSync(F, 'utf8');
ok('post: other session carries nothing', !t.includes('carried over'));
// no marker (written by /handoff) counts as same session
fs.writeFileSync(F, '# Handoff\n## 5\n- FAILED: manual item - z\n');
ok('pre: unmarked file items used', run('pre-compact.js', { session_id: 'H9' }).includes('manual item'));

// empty summary: file untouched
fs.writeFileSync(F, 'KEEP');
run('post-compact.js', { session_id: 'H1', compact_summary: '   ' });
ok('empty: file untouched', fs.readFileSync(F, 'utf8') === 'KEEP');

// d) after-compact freshness (no PreCompact stamp for this id: falls back to the last 10 minutes)
ok('after: fresh -> read', run('after-compact.js', {}).includes('use the Read tool'));
const old = new Date(Date.now() - 3600e3); fs.utimesSync(F, old, old);
ok('after: stale -> warn', run('after-compact.js', {}).includes('was not updated'));
reset();
{ const o = run('after-compact.js', {}); ok('after: missing -> conditional', o.includes('missing') && o.includes('do not rely on it') && !o.includes('saved during compaction')); }

console.log(`\nharness: ${pass} passed, ${fail} failed`);
fs.rmSync(D, { recursive: true, force: true });
for (const s of ['H1', 'H2', 'H9', 'nosession']) { try { fs.unlinkSync(path.join(os.tmpdir(), `handoff-${s}.start`)); } catch {} }
process.exit(fail ? 1 : 0);
