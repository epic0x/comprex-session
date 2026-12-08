#!/usr/bin/env node
// Installs the handoff skill for AI agents other than Claude Code (Claude Code uses the plugin instead).
// No dependencies. Safe to run twice. Changes nothing outside the targets listed by --dry-run.
//
//   node scripts/install.js                      skill -> ~/.agents/skills/handoff (Codex, Gemini, Cursor, Copilot, OpenCode, Kiro, Qwen, Amp, ...)
//   node scripts/install.js --project <dir>      skill -> <dir>/.agents/skills/handoff, plus the handoff rule in <dir>/AGENTS.md
//   --cline        also copy the skill for Cline (~/.cline/skills or <dir>/.cline/skills)
//   --qwen         also add automatic Qwen Code hooks (~/.qwen/settings.json or <dir>/.qwen/settings.json)
//   --no-agents-md with --project: skip AGENTS.md
//   --uninstall    remove what this script added
//   --dry-run      only print what would change
// HANDOFF_HOME overrides the home folder (used by the tests).
const fs = require('fs');
const path = require('path');
const os = require('os');

const ROOT = path.join(__dirname, '..');
const SKILL_SRC = path.join(ROOT, 'skills', 'handoff', 'SKILL.md');
const SNIPPET = path.join(ROOT, 'templates', 'AGENTS-snippet.md');
const START = '<!-- handoff:start -->', END = '<!-- handoff:end -->';
const QWEN_TAG = '--agent=qwen';

const args = process.argv.slice(2);
const has = f => args.includes(f);
const projIdx = args.indexOf('--project');
const project = projIdx >= 0 ? path.resolve(args[projIdx + 1] || '.') : null;
const dry = has('--dry-run'), uninstall = has('--uninstall');
const home = process.env.HANDOFF_HOME || os.homedir();
const base = project || home;
let changes = 0, problems = 0;

function say(msg) { console.log((dry ? '[dry-run] ' : '') + msg); }
function writeFile(file, text) {
  if (dry) return;
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const tmp = `${file}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, text, 'utf8');
  fs.renameSync(tmp, file);
}
function read(file) { try { return fs.readFileSync(file, 'utf8'); } catch { return null; } }
const isOurSkill = text => /^---\s*\r?\nname:\s*handoff\s*\r?\n/.test(text || '');

// --- Skill --------------------------------------------------------------------------------
function skill(dir) {
  const target = path.join(dir, 'handoff', 'SKILL.md');
  const existing = read(target);
  if (uninstall) {
    if (existing === null) return;
    if (!isOurSkill(existing)) { say(`skip ${target}: not the handoff skill`); problems++; return; }
    say(`remove ${target}`); changes++;
    if (!dry) { fs.unlinkSync(target); try { fs.rmdirSync(path.dirname(target)); } catch {} }
    return;
  }
  const src = fs.readFileSync(SKILL_SRC, 'utf8');
  if (existing === src) { say(`ok ${target} (already up to date)`); return; }
  if (existing !== null && !isOurSkill(existing)) { say(`skip ${target}: a different skill named "handoff" is already there`); problems++; return; }
  say(`${existing === null ? 'add' : 'update'} ${target}`); changes++;
  writeFile(target, src);
}

// --- AGENTS.md rule -----------------------------------------------------------------------
function agentsMd(dir) {
  const file = path.join(dir, 'AGENTS.md');
  const text = read(file);
  const re = new RegExp(`\\n?${START}[\\s\\S]*?${END}\\n?`);
  if (uninstall) {
    if (!text || !re.test(text)) return;
    const rest = text.replace(re, '\n').replace(/\n{3,}/g, '\n\n').trim();
    say(rest ? `remove handoff rule from ${file}` : `remove ${file} (it only held the handoff rule)`); changes++;
    if (!dry) { if (rest) writeFile(file, rest + '\n'); else fs.unlinkSync(file); }
    return;
  }
  const block = `${START}\n${fs.readFileSync(SNIPPET, 'utf8').trim()}\n${END}`;
  let next;
  if (text && re.test(text)) next = text.replace(re, `\n${block}\n`).replace(/^\n/, '');
  else next = (text ? text.replace(/\s*$/, '\n\n') : '') + block + '\n';
  if (next === text) { say(`ok ${file} (rule already there)`); return; }
  say(`${text === null ? 'add' : 'update'} handoff rule in ${file}`); changes++;
  writeFile(file, next);
}

// --- Qwen Code hooks ----------------------------------------------------------------------
function qwen(dir) {
  const file = path.join(dir, '.qwen', 'settings.json');
  const text = read(file);
  let cfg = {};
  if (text !== null && text.trim()) {
    try { cfg = JSON.parse(text.replace(/^﻿/, '')); }
    catch { say(`skip ${file}: not plain JSON (has comments?), add the hooks by hand, see README`); problems++; return; }
  }
  const before = JSON.stringify(cfg);
  cfg.hooks = cfg.hooks || {};
  const ours = h => (h.hooks || []).some(c => String(c.command || '').includes(QWEN_TAG));
  for (const ev of ['PreCompact', 'PostCompact', 'SessionStart']) {
    cfg.hooks[ev] = (cfg.hooks[ev] || []).filter(h => !ours(h));
    if (!cfg.hooks[ev].length) delete cfg.hooks[ev];
  }
  if (!uninstall) {
    const cmd = s => `node "${path.join(ROOT, 'scripts', s)}" ${QWEN_TAG}`;
    const add = (ev, matcher, s) => (cfg.hooks[ev] = cfg.hooks[ev] || []).push({ matcher, hooks: [{ type: 'command', command: cmd(s) }] });
    add('PreCompact', '', 'pre-compact.js');
    add('PostCompact', '', 'post-compact.js');
    add('SessionStart', 'compact', 'after-compact.js');
  }
  if (!Object.keys(cfg.hooks).length) delete cfg.hooks;
  if (JSON.stringify(cfg) === before) { if (!uninstall) say(`ok ${file} (Qwen hooks already there)`); return; }
  if (uninstall && text === null) return;
  changes++;
  if (uninstall && !Object.keys(cfg).length) {
    say(`remove ${file} (it only held the handoff hooks)`);
    if (!dry) fs.unlinkSync(file);
    return;
  }
  say(`${uninstall ? 'remove Qwen hooks from' : (text === null ? 'add' : 'add Qwen hooks to')} ${file}`);
  writeFile(file, JSON.stringify(cfg, null, 2) + '\n');
}

// --- Run ----------------------------------------------------------------------------------
skill(path.join(base, '.agents', 'skills'));
if (has('--cline')) skill(path.join(base, '.cline', 'skills'));
if (project && !has('--no-agents-md')) agentsMd(project);
if (has('--qwen')) qwen(base);

say(`${uninstall ? 'Uninstall' : 'Install'} ${dry ? 'would make' : 'made'} ${changes} change(s)${problems ? `, ${problems} skipped (see above)` : ''}.`);
if (!uninstall && !dry && changes) say('Start a new agent session to pick it up.');
process.exit(problems ? 1 : 0);
