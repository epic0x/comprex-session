// Other agents: Qwen Code hook formats, the portable skill, and scripts/install.js.
// Run: node tests/agents.test.js   (HK_SCRIPTS=<dir> tests another copy of scripts/)
const { spawnSync } = require('child_process');
const fs = require('fs'), path = require('path'), os = require('os');
const P = (process.env.HK_SCRIPTS || path.join(__dirname, '..', 'scripts')) + path.sep;
const ROOT = path.join(P, '..');
const D = fs.mkdtempSync(path.join(os.tmpdir(), 'hk-agents-'));
const F = path.join(D, 'handoff.md');
let pass = 0, fail = 0;
const ok = (name, c) => { c ? pass++ : fail++; console.log((c ? 'PASS ' : 'FAIL ') + name); };
const NL = String.fromCharCode(10);

// Run a hook script the way Qwen Code does (it sets CLAUDE_PROJECT_DIR too).
const hook = (s, input, agent) => spawnSync('node', [P + s, ...(agent ? [`--agent=${agent}`] : [])], {
  input: JSON.stringify({ cwd: D, ...input }), env: { ...process.env, CLAUDE_PROJECT_DIR: D }, encoding: 'utf8' }).stdout;

// --- Qwen Code hooks -------------------------------------------------------------------------
{
  const out = hook('pre-compact.js', { session_id: 'Q1', trigger: 'auto', custom_instructions: '' }, 'qwen');
  let j = null; try { j = JSON.parse(out); } catch {}
  ok('qwen pre: valid JSON', !!j);
  ok('qwen pre: hookSpecificOutput.hookEventName = PreCompact', j && j.hookSpecificOutput && j.hookSpecificOutput.hookEventName === 'PreCompact');
  ok('qwen pre: additionalContext has the six sections', j && /## 1\. Goal[\s\S]*## 5\. What failed and why[\s\S]*## 6\. What to do next/.test(j.hookSpecificOutput.additionalContext));
  const plain = hook('pre-compact.js', { session_id: 'Q1' });
  ok('claude pre: still plain text', plain.startsWith('Write the compaction summary') && !plain.trim().startsWith('{'));
}
{
  // Qwen's compact_summary has no <analysis> block.
  const summary = ['# Handoff - qwen task', '## 1. Goal', 'g', '## 2. Where things stand', 's', '## 3. Files involved', 'f',
    '## 4. What changed', 'c', '## 5. What failed and why', '- FAILED: tried X - broke', '## 6. What to do next', '1. next'].join(NL);
  hook('pre-compact.js', { session_id: 'Q1', trigger: 'manual' }, 'qwen');
  hook('post-compact.js', { session_id: 'Q1', trigger: 'manual', hook_event_name: 'PostCompact', compact_summary: summary }, 'qwen');
  const t = fs.existsSync(F) ? fs.readFileSync(F, 'utf8') : '';
  ok('qwen post: handoff.md written', t.length > 0);
  ok('qwen post: one title, from the summary', t.startsWith('# Handoff - qwen task') && (t.match(/^# /gm) || []).length === 1);
  ok('qwen post: session marker and FAILED item kept', t.includes('<!-- handoff-session: Q1 -->') && t.includes('- FAILED: tried X - broke'));
  ok('qwen post: no format note', !t.includes('_Note: this summary'));
  const after = hook('after-compact.js', { session_id: 'Q1', source: 'compact', hook_event_name: 'SessionStart' }, 'qwen');
  ok('qwen after: fresh file -> read it', after.includes('saved during compaction') && after.includes(F));
  ok('qwen after: no Claude tool name', !after.includes('Read tool'));
  hook('pre-compact.js', { session_id: 'Q2' });
  ok('claude after: still names the Read tool', hook('after-compact.js', { session_id: 'Q2' }).includes('use the Read tool'));
}

// --- Portable skill (agentskills.io rules) ---------------------------------------------------
{
  const s = fs.readFileSync(path.join(ROOT, 'skills', 'handoff', 'SKILL.md'), 'utf8');
  const fm = (s.match(/^---\r?\n([\s\S]*?)\r?\n---/) || [])[1] || '';
  const name = (fm.match(/^name:\s*(.+)$/m) || [])[1], desc = (fm.match(/^description:\s*(.+)$/m) || [])[1] || '';
  ok('skill: name matches folder "handoff"', name && name.trim() === 'handoff');
  ok('skill: description present, under 1024 chars', desc.length > 20 && desc.length <= 1024);
  ok('skill: no Claude-only plugin variables', !s.includes('CLAUDE_PLUGIN_ROOT'));
  // Claude Code loads every .md in a plugin's agents/ (and commands/) folder as a subagent (or command).
  ok('plugin: no stray agents/ or commands/ folder', !fs.existsSync(path.join(ROOT, 'agents')) && !fs.existsSync(path.join(ROOT, 'commands')));
  ok('plugin: AGENTS.md rule lives in templates/', fs.existsSync(path.join(ROOT, 'templates', 'AGENTS-snippet.md')));
}

// --- Installer -------------------------------------------------------------------------------
const H = fs.mkdtempSync(path.join(os.tmpdir(), 'hk-home-'));
const PRJ = path.join(H, 'project');
const install = (...a) => spawnSync('node', [P + 'install.js', ...a], { env: { ...process.env, HANDOFF_HOME: H }, encoding: 'utf8' });
const SRC = fs.readFileSync(path.join(ROOT, 'skills', 'handoff', 'SKILL.md'), 'utf8');
const userSkill = path.join(H, '.agents', 'skills', 'handoff', 'SKILL.md');
{
  const r = install('--dry-run');
  ok('install dry-run: exit 0, nothing written', r.status === 0 && !fs.existsSync(path.join(H, '.agents')));
  install();
  ok('install user: skill copied unchanged', fs.existsSync(userSkill) && fs.readFileSync(userSkill, 'utf8') === SRC);
  const again = install();
  ok('install user: second run makes 0 changes', again.status === 0 && again.stdout.includes('made 0 change'));
  install('--cline');
  ok('install --cline: Cline skill copied', fs.existsSync(path.join(H, '.cline', 'skills', 'handoff', 'SKILL.md')));
}
{
  fs.mkdirSync(PRJ, { recursive: true });
  fs.writeFileSync(path.join(PRJ, 'AGENTS.md'), '# Team rules' + NL + NL + 'Use tabs.' + NL);
  install('--project', PRJ); install('--project', PRJ);
  const a = fs.readFileSync(path.join(PRJ, 'AGENTS.md'), 'utf8');
  ok('install project: skill in .agents/skills', fs.existsSync(path.join(PRJ, '.agents', 'skills', 'handoff', 'SKILL.md')));
  ok('install project: AGENTS.md keeps its own text', a.startsWith('# Team rules') && a.includes('Use tabs.'));
  ok('install project: handoff rule added once', (a.match(/<!-- handoff:start -->/g) || []).length === 1 && a.includes('never retry anything it marks `FAILED:`'));
}
{
  const qs = path.join(H, '.qwen', 'settings.json');
  fs.mkdirSync(path.dirname(qs), { recursive: true });
  const mine = { matcher: 'Bash', hooks: [{ type: 'command', command: 'echo mine' }] };
  fs.writeFileSync(qs, JSON.stringify({ model: { name: 'qwen3-coder' }, hooks: { PreToolUse: [mine] } }, null, 2));
  install('--qwen'); install('--qwen');
  const cfg = JSON.parse(fs.readFileSync(qs, 'utf8'));
  ok('install --qwen: other settings kept', cfg.model && cfg.model.name === 'qwen3-coder' && JSON.stringify(cfg.hooks.PreToolUse) === JSON.stringify([mine]));
  const cmds = ['PreCompact', 'PostCompact', 'SessionStart'].map(e => (cfg.hooks[e] || []).map(h => h.hooks[0].command));
  ok('install --qwen: one hook per event, no duplicates', cmds.every(c => c.length === 1));
  ok('install --qwen: SessionStart matches "compact"', ((cfg.hooks.SessionStart || [])[0] || {}).matcher === 'compact');
  const script = (String(cmds[1][0] || '').match(/"([^"]+)"/) || [])[1];
  ok('install --qwen: commands point at real scripts with --agent=qwen', cmds.every(c => String(c[0] || '').endsWith('--agent=qwen')) && script && fs.existsSync(script));

  const bad = path.join(H, 'badqwen');
  fs.mkdirSync(path.join(bad, '.qwen'), { recursive: true });
  const jsonc = '{' + NL + '  // comment' + NL + '  "a": 1' + NL + '}';
  fs.writeFileSync(path.join(bad, '.qwen', 'settings.json'), jsonc);
  const r = install('--project', bad, '--qwen', '--no-agents-md');
  ok('install --qwen: settings with comments left untouched, exit 1', r.status === 1 && fs.readFileSync(path.join(bad, '.qwen', 'settings.json'), 'utf8') === jsonc);
}
{
  const other = path.join(H, 'other');
  const f = path.join(other, '.agents', 'skills', 'handoff', 'SKILL.md');
  fs.mkdirSync(path.dirname(f), { recursive: true });
  fs.writeFileSync(f, '---' + NL + 'name: someone-else' + NL + '---' + NL + 'theirs');
  const r = install('--project', other, '--no-agents-md');
  ok('install: a different skill is never overwritten', r.status === 1 && fs.readFileSync(f, 'utf8').endsWith('theirs'));
}
{
  install('--uninstall', '--cline', '--qwen');
  install('--uninstall', '--project', PRJ);
  let qs = { hooks: {}, model: {} };
  try { qs = JSON.parse(fs.readFileSync(path.join(H, '.qwen', 'settings.json'), 'utf8')); } catch {}
  qs.hooks = qs.hooks || {}; qs.model = qs.model || {};
  ok('uninstall: user skills removed', !fs.existsSync(userSkill) && !fs.existsSync(path.join(H, '.cline', 'skills', 'handoff')));
  ok('uninstall: Qwen hooks removed, own hook and settings kept', !qs.hooks.PreCompact && !qs.hooks.SessionStart && (qs.hooks.PreToolUse || []).length === 1 && qs.model.name === 'qwen3-coder');
  const a = fs.existsSync(path.join(PRJ, 'AGENTS.md')) ? fs.readFileSync(path.join(PRJ, 'AGENTS.md'), 'utf8') : '';
  ok('uninstall: AGENTS.md rule removed, team text kept', !a.includes('handoff:start') && a.includes('Use tabs.'));
  ok('uninstall: project skill removed', !fs.existsSync(path.join(PRJ, '.agents', 'skills', 'handoff')));
  const fresh = path.join(H, 'fresh');
  install('--project', fresh, '--qwen', '--no-agents-md');
  install('--project', fresh, '--qwen', '--no-agents-md', '--uninstall');
  ok('uninstall: settings.json created only for the hooks is removed', !fs.existsSync(path.join(fresh, '.qwen', 'settings.json')));
}

console.log(`\nagents: ${pass} passed, ${fail} failed`);
fs.rmSync(D, { recursive: true, force: true });
fs.rmSync(H, { recursive: true, force: true });
for (const s of ['Q1', 'Q2']) { try { fs.unlinkSync(path.join(os.tmpdir(), `handoff-${s}.start`)); } catch {} }
process.exit(fail ? 1 : 0);
