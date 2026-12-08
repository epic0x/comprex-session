// Edge cases: CRLF, bullet styles, bad input, unwritable target, unicode paths, reworded duplicates,
// the file title, and summaries that ignore the six-section format.
// Run: node tests/edge.test.js   (HK_SCRIPTS=<dir> tests another copy of scripts/)
const { spawnSync } = require('child_process');
const fs = require('fs'), path = require('path'), os = require('os');
const P = (process.env.HK_SCRIPTS || path.join(__dirname, '..', 'scripts')) + path.sep;
const root = fs.mkdtempSync(path.join(os.tmpdir(), 'hk edge ü '));   // spaces + unicode in path
const F = path.join(root, 'handoff.md');
const run = (s, input, raw) => spawnSync('node', [P + s], { input: raw ?? JSON.stringify(input), env: { ...process.env, CLAUDE_PROJECT_DIR: root } });
let pass = 0, fail = 0;
const ok = (n, c) => { c ? pass++ : fail++; console.log((c ? 'PASS ' : 'FAIL ') + n); };
const read = () => fs.readFileSync(F, 'utf8');
const NL = String.fromCharCode(10);
const H = '## 1. Goal\ng\n## 2. Where things stand\nw\n## 3. Files involved\nf\n## 4. What changed\nc\n## 5. What failed and why\n';
const T = '\n## 6. What to do next\n1. n';
const FIX_SID = '11111111-2222-3333-4444-555555555555';   // session id inside the fixture

// CRLF + wrapper + analysis
let r = run('post-compact.js', { session_id: 'E1', trigger: 'auto', compact_summary: '<analysis>\r\nx </analysis> y\r\n</analysis>\r\n\r\n<summary>\r\n' + H + '- FAILED: crlf item - reason' + T + '\r\n</summary>' });
ok('crlf: exit 0', r.status === 0);
let t = read();
ok('crlf: no CR left', !t.includes('\r'));
ok('crlf: no tags', !/^\s*<\/?(summary|analysis)>\s*$/m.test(t));
ok('crlf: 6 headings', (t.match(/^## [1-6]\. /gm) || []).length === 6);
ok('crlf: header auto', t.includes('from the auto compaction'));

// bold/numbered variants carried & deduped
fs.writeFileSync(F, '# Handoff\n<!-- handoff-session: E1 -->\n- **FAILED:** bold one - r\n1) FAILED: paren one - r\n* FAILED: star one - r\n2. **FAILED**: bold two - r\n- FAILED:\nThe word FAILED: in prose\n');
r = run('pre-compact.js', { session_id: 'E1' }); const pre = r.stdout.toString();
ok('pre: bold carried', pre.includes('- FAILED: bold one - r'));
ok('pre: bold2 carried', pre.includes('- FAILED: bold two - r'));
ok('pre: paren carried', pre.includes('- FAILED: paren one - r'));
ok('pre: star carried', pre.includes('- FAILED: star one - r'));
ok('pre: empty FAILED skipped', !/- FAILED:\s*$/m.test(pre));
ok('pre: prose skipped', !pre.includes('in prose'));
r = run('post-compact.js', { session_id: 'E1', compact_summary: H + '- **FAILED:** Bold   One - R' + T });
t = read();
ok('dedupe across styles/case/space', !t.includes('- FAILED: bold one - r'));
ok('others carried', t.includes('- FAILED: paren one - r') && t.includes('carried over'));

// carried items survive a second compaction
r = run('post-compact.js', { session_id: 'E1', compact_summary: H + 'None so far.' + T });
t = read();
const tn = t.toLowerCase().replace(/[ \t]+/g, ' ');
ok('2nd compaction keeps all 4', ['bold one', 'bold two', 'paren one', 'star one'].every(k => tn.includes('- failed: ' + k)));
ok('only one carried heading', (t.match(/carried over/g) || []).length === 1);

// missing session_id, garbage stdin, empty stdin
r = run('post-compact.js', { compact_summary: H + 'None so far.' + T });
ok('no session id: writes, no marker', r.status === 0 && !read().includes('handoff-session'));
for (const [n, raw] of [['garbage', 'not json'], ['empty', '']]) {
  for (const s of ['pre-compact.js', 'post-compact.js', 'after-compact.js']) {
    r = run(s, null, raw); ok(`${n} stdin: ${s} exit 0`, r.status === 0);
  }
}
// UTF-8 byte-order mark (PowerShell pipes add one)
r = run('post-compact.js', null, '﻿' + JSON.stringify({ session_id: 'E1', compact_summary: H + 'None so far.' + T }));
ok('BOM stdin: summary saved', r.status === 0 && read().includes('## 6. What to do next'));

// unwritable target -> message, exit 0, no tmp left
const roDir = path.join(root, 'ro'); fs.mkdirSync(roDir); fs.mkdirSync(path.join(roDir, 'handoff.md'));  // a directory blocks the file
r = spawnSync('node', [P + 'post-compact.js'], { input: JSON.stringify({ compact_summary: 'x' }), env: { ...process.env, CLAUDE_PROJECT_DIR: roDir } });
ok('blocked: exit 0 + stderr', r.status === 0 && r.stderr.toString().includes('could not write'));
ok('blocked: no tmp left', fs.readdirSync(roDir).length === 1);

// after-compact output after a real write mentions the unicode path correctly
fs.writeFileSync(F, ['# Handoff', '<!-- handoff-session: E1 -->', '- FAILED: paren one - r', ''].join(NL));
r = run('post-compact.js', { session_id: 'E2', compact_summary: H + 'None so far.' + T });
const after = run('after-compact.js', {}).stdout.toString();
ok('after: fresh path correct', after.includes(F) && after.includes('Before doing anything'));
ok('new session drops E1 items', !read().includes('paren one'));

// reworded items (a real file: section 5 + reworded duplicates) collapse, never grow
const real = fs.readFileSync(path.join(__dirname, 'fixtures', 'reworded-duplicates.md'), 'utf8');
fs.writeFileSync(F, real);
const nReal = (real.match(/^- FAILED:/gm) || []).length;
const preR = run('pre-compact.js', { session_id: FIX_SID }).stdout.toString();
const nPre = (preR.match(/^- FAILED:/gm) || []).length;
const sec5 = real.split('\n## 6.')[0].split('\n## 5.')[1];
const n5 = (sec5.match(/^- FAILED:/gm) || []).length;
ok(`real file: ${nReal} lines -> ${nPre} distinct listed (section 5 has ${n5})`, nReal > n5 && nPre === n5);
r = run('post-compact.js', { session_id: FIX_SID, compact_summary: H + sec5.split('\n').filter(l => l.startsWith('- FAILED:')).join('\n') + T });
t = read();
ok('real file: no carried section when all kept (reworded)', !/^## Earlier FAILED items/m.test(t) && (t.match(/^- FAILED:/gm) || []).length === n5);

// a genuinely different but similar-topic item is still carried; a reworded one is not
fs.writeFileSync(F, '# Handoff\n<!-- handoff-session: E5 -->\n- FAILED: Running harness.js with no argument crashed with path.join undefined\n- FAILED: Running edge.js on Linux crashed because the Windows path is hardcoded\n');
r = run('post-compact.js', { session_id: 'E5', compact_summary: H + '- FAILED: harness.js run without an argument - crashed, path.join undefined' + T });
t = read();
ok('reworded not carried', !t.includes('with no argument crashed'));
ok('distinct item carried', t.includes('edge.js on Linux'));
const SF = require(P + 'common.js').sameFailure;
ok('short distinct kept apart', SF('- FAILED: npm test', '- FAILED: npm build') === false);
ok('different files kept apart', SF('- FAILED: edge.js left the handoff-S1/S2/S9.start stamp files in TEMP; it now deletes them at the end', '- FAILED: harness.js left handoff-S1/S2/S9.start stamp files in TEMP. It now deletes them at the end.') === false);
ok('reworded + extra file still same', SF('- FAILED: Running harness.js with no argument crashed with path.join undefined', '- FAILED: harness.js run without an argument from edge.js - crashed, path.join undefined') === true);

// title: the summary's own "# ..." line becomes the only title; without one, "# Handoff" is used
run('post-compact.js', { session_id: 'E6', trigger: 'manual', compact_summary: '# Handoff — my task\n\n' + H + 'None so far.' + T });
t = read();
ok('title: summary title used', t.startsWith('# Handoff — my task' + NL + '<!-- handoff-session: E6 -->' + NL + '_Auto-written from the manual compaction'));
ok('title: only one title line', (t.match(/^# /gm) || []).length === 1);
run('post-compact.js', { session_id: 'E6', compact_summary: H + 'None so far.' + T });
t = read();
ok('title: default when summary has none', t.startsWith('# Handoff' + NL + '<!-- handoff-session: E6 -->') && (t.match(/^# /gm) || []).length === 1);
ok('title: "## " heading not taken as title', !t.startsWith('## '));

// format guard: full format -> no note; free text -> saved with a note, carried items still appended
ok('format: no note when all six sections present', !t.includes('six-section format'));
fs.writeFileSync(F, '# Handoff\n<!-- handoff-session: E7 -->\n## 5. What failed and why\n- FAILED: old approach that broke - reason\n');
r = run('post-compact.js', { session_id: 'E7', compact_summary: 'Free text summary without sections.' });
t = read();
ok('format: free text saved', r.status === 0 && t.includes('Free text summary without sections.'));
ok('format: note lists missing sections', t.includes('missing section 1, 2, 3, 4, 5, 6'));
ok('format: carried items still appended', /^## Earlier FAILED items/m.test(t) && t.includes('old approach that broke'));
run('post-compact.js', { session_id: 'E7', compact_summary: H.replace('## 3. Files involved\nf\n', '') + 'None so far.' + T });
ok('format: one missing section named', read().includes('(missing section 3)'));

console.log(`\nedge: ${pass} passed, ${fail} failed`);
fs.rmSync(root, { recursive: true, force: true });
for (const s of ['E1', 'E2', 'E5', 'E6', 'E7', FIX_SID, 'nosession']) { try { fs.unlinkSync(path.join(os.tmpdir(), `handoff-${s}.start`)); } catch {} }
process.exit(fail ? 1 : 0);
