// PostCompact: save the compaction summary to handoff.md in the project root.
const { fs, path, readInput, handoffPath, utcMinute, failedLines, sameFailure, previousFailed } = require('./common');
const input = readInput();

// Claude Code's summary may start with a scratch <analysis> block and be wrapped in <summary>.
// Only whole-line tags count, so tags mentioned inside the text are left alone.
function cleanSummary(s) {
  let t = (s || '').replace(/\r\n/g, '\n');
  t = t.replace(/^\s*<analysis>[ \t]*\n[\s\S]*?\n[ \t]*<\/analysis>[ \t]*(\n|$)/, '');
  const m = t.match(/^\s*<summary>[ \t]*\n([\s\S]*?)\n[ \t]*<\/summary>\s*$/);
  if (m) t = m[1];
  return t.trim();
}

const summary = cleanSummary(input.compact_summary);
const file = handoffPath(input);
if (!summary) { process.stderr.write('handoff: no compact_summary received; handoff.md not updated\n'); process.exit(0); }

// Keep this session's earlier FAILED items that the new summary dropped (reworded ones count as kept).
const inNew = failedLines(summary);
const carried = previousFailed(file, input.session_id).filter(l => !inNew.some(n => sameFailure(n, l)));

// If the summary starts with its own "# Title" line, use it as the file's title so there is only one.
let title = '# Handoff', body = summary;
const own = summary.match(/^# [^\n]*/);
if (own) { title = own[0].trim(); body = summary.slice(own[0].length).trim(); }

// If Claude did not follow the six-section format, still save it, but say which sections are missing.
const missing = [1, 2, 3, 4, 5, 6].filter(n => !new RegExp('^##\\s*' + n + '\\.', 'm').test(body));

const stamp = utcMinute(Date.now());
const trigger = input.trigger ? `${input.trigger} ` : '';
let doc = `${title}\n`;
if (input.session_id) doc += `<!-- handoff-session: ${input.session_id} -->\n`;
doc += `_Auto-written from the ${trigger}compaction summary at ${stamp} UTC by the handoff plugin._\n`;
if (missing.length) doc += `_Note: this summary does not follow the six-section format (missing section ${missing.join(', ')})._\n`;
doc += `\n${body}\n`;
if (carried.length) doc += `\n## Earlier FAILED items (carried over)\n${carried.join('\n')}\n`;

// Write to a temp file first, then rename, so handoff.md is never left half-written.
const tmp = path.join(path.dirname(file), `.handoff.md.${process.pid}.tmp`);
try {
  fs.writeFileSync(tmp, doc, 'utf8');
  fs.renameSync(tmp, file);
} catch (e) {
  try { fs.unlinkSync(tmp); } catch {}
  // Rename can fail on Windows if handoff.md is open in another program; fall back to a direct write.
  try { fs.writeFileSync(file, doc, 'utf8'); }
  catch (e2) { process.stderr.write(`handoff: could not write ${file}: ${e2.message}\n`); }
}
