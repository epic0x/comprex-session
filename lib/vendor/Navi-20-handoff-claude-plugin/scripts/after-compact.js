// SessionStart (matcher "compact"): stdout is added to Claude's context after compaction.
// Claude Code may run this hook before PostCompact has finished writing handoff.md, so it cannot
// simply check the file now. It compares against the start time recorded by PreCompact instead,
// and if the file is not updated yet, tells Claude how to check it when reading it.
const { AGENT, fs, readInput, handoffPath, stampPath, utcMinute } = require('./common');
const readIt = AGENT === 'claude' ? 'use the Read tool to read' : 'read';
const input = readInput();
const file = handoffPath(input);
const stamp = stampPath(input);

let since = NaN;
try { since = Number(fs.readFileSync(stamp, 'utf8')); } catch {}
try { fs.unlinkSync(stamp); } catch {}
if (!Number.isFinite(since)) since = Date.now() - 10 * 60 * 1000;   // PreCompact did not run: allow the last 10 minutes

let mtime = 0;
try { mtime = fs.statSync(file).mtimeMs; } catch {}

const rules = `Never retry anything it marks "FAILED:". Then continue the work from its "What to do next" section; if the user's latest request is still in progress, carry on with it without asking them to repeat it.`;
if (mtime >= since) {
  process.stdout.write(`The conversation was just compacted. Before doing anything else, ${readIt} ${file} (the session handoff saved during compaction). ${rules}\n`);
} else {
  process.stdout.write(`The conversation was just compacted. The handoff plugin saves ${file} right after compaction. Before doing anything else, ${readIt} it. If its "_Auto-written from the ... compaction summary at <time> UTC" line shows ${utcMinute(since)} UTC or later, it is this compaction's handoff: ${rules} If the file is missing or older than that, it was not updated by this compaction: continue from the compaction summary and do not rely on it.\n`);
}
