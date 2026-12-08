// Hook order: Claude Code may run SessionStart(compact) before or after PostCompact has written handoff.md.
// Run: node tests/race.test.js   (HK_SCRIPTS=<dir> tests another copy of scripts/)
const { spawnSync } = require('child_process');
const fs = require('fs'), path = require('path'), os = require('os');
const P = (process.env.HK_SCRIPTS || path.join(__dirname, '..', 'scripts')) + path.sep;
const root = fs.mkdtempSync(path.join(os.tmpdir(), 'hk race '));   // space in path on purpose
const F = path.join(root, 'handoff.md');
const run = (s, input) => spawnSync('node', [P + s], { input: JSON.stringify(input), env: { ...process.env, CLAUDE_PROJECT_DIR: root } });
const stamp = id => path.join(os.tmpdir(), `handoff-${id}.start`);
let pass = 0, fail = 0; const ok = (n, c) => { c ? pass++ : fail++; console.log((c ? 'PASS ' : 'FAIL ') + n); };
const S = '## 1. Goal\ng\n## 5. What failed and why\nNone so far.\n## 6. What to do next\n1. n';
const old = () => { fs.writeFileSync(F, '# Handoff\nold'); const t = new Date(Date.now() - 30 * 60000); fs.utimesSync(F, t, t); };

// A: SessionStart runs BEFORE PostCompact
old(); run('pre-compact.js', { session_id: 'R1' });
ok('A: stamp written', fs.existsSync(stamp('R1')));
let out = run('after-compact.js', { session_id: 'R1' }).stdout.toString();
ok('A: tells Claude to read it', out.includes('Before doing anything else') && out.includes(F));
ok('A: no "not updated" verdict', !out.includes('was not updated by this compaction, so'));
ok('A: gives the minute to compare', / \d{4}-\d\d-\d\d \d\d:\d\d UTC or later/.test(out));
ok('A: stamp removed', !fs.existsSync(stamp('R1')));
run('post-compact.js', { session_id: 'R1', compact_summary: S });
const hdr = fs.readFileSync(F, 'utf8').match(/at (\S+ \S+) UTC/)[1];
const want = out.match(/shows (\S+ \S+) UTC or later/)[1];
ok('A: new header passes the check', hdr >= want);

// B: PostCompact runs BEFORE SessionStart
old(); run('pre-compact.js', { session_id: 'R2' });
run('post-compact.js', { session_id: 'R2', compact_summary: S });
out = run('after-compact.js', { session_id: 'R2' }).stdout.toString();
ok('B: definite read message', out.includes('the session handoff saved during compaction'));

// C: PostCompact failed (empty summary), old file stays
old(); run('pre-compact.js', { session_id: 'R3' });
run('post-compact.js', { session_id: 'R3', compact_summary: '' });
out = run('after-compact.js', { session_id: 'R3' }).stdout.toString();
ok('C: conditional message, not definite', !out.includes('saved during compaction') && out.includes('do not rely on it'));
const oldHdrMin = new Date(Date.now() - 30 * 60000).toISOString().replace('T', ' ').slice(0, 16);
ok('C: a 30-min-old header fails the check', oldHdrMin < out.match(/shows (\S+ \S+) UTC or later/)[1]);

// D: no file at all, no PreCompact stamp
fs.rmSync(F); out = run('after-compact.js', { session_id: 'R4' });
ok('D: exit 0 + mentions missing', out.status === 0 && out.stdout.toString().includes('missing'));
// E: no session id still pairs pre/after
old(); run('pre-compact.js', {}); run('post-compact.js', { compact_summary: S });
out = run('after-compact.js', {}).stdout.toString();
ok('E: no session id works', out.includes('saved during compaction'));
// F: odd session id is sanitised
run('pre-compact.js', { session_id: '../x y' }); ok('F: sanitised stamp name', fs.existsSync(stamp('___x_y')));
run('after-compact.js', { session_id: '../x y' });

console.log(`\nrace: ${pass} passed, ${fail} failed`);
fs.rmSync(root, { recursive: true, force: true });
for (const s of ['R1', 'R2', 'R3', 'R4', 'nosession', '___x_y']) { try { fs.unlinkSync(stamp(s)); } catch {} }
process.exit(fail ? 1 : 0);
