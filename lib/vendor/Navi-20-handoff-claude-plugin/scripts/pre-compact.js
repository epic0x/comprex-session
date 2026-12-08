// PreCompact: stdout is added to the compaction instructions.
// Claude Code takes plain text; Qwen Code (--agent=qwen) takes JSON hookSpecificOutput.additionalContext.
const { AGENT, fs, readInput, handoffPath, stampPath, previousFailed } = require('./common');
const input = readInput();
try { fs.writeFileSync(stampPath(input), String(Date.now())); } catch {}
const previous = previousFailed(handoffPath(input), input.session_id);

let out = `Write the compaction summary as a session handoff document in Markdown with exactly these six sections, in this order:
## 1. Goal - the exact objective, scope (in/out) and definition of done.
## 2. Where things stand - current progress, what is working (and how it was verified), what still needs to be done.
## 3. Files involved - each relevant source file, test, config or script (real paths) with a brief note on its role.
## 4. What changed - every edit made, each marked kept, reverted, or uncommitted/partial.
## 5. What failed and why - every approach, hypothesis or fix that did not work, one bullet per item in the form "- FAILED: <what was tried> - <concrete reason (error output, root cause, or why the assumption was wrong)>". Do not smooth over dead ends. If nothing failed, write "None so far."
## 6. What to do next - ordered, actionable next steps starting from the current state.
Base everything strictly on what was actually observed or edited in the conversation; do not guess, and say "unverified" where something was not checked. Keep it concise and factual. This summary is saved to handoff.md in the project folder, so never include passwords, API keys, tokens or other secrets.`;
if (previous.length) {
  out += `\n\nThese FAILED items were recorded earlier in this session and must be kept in section 5:\n${previous.join('\n')}`;
}
if (AGENT === 'qwen') {
  process.stdout.write(JSON.stringify({ hookSpecificOutput: { hookEventName: 'PreCompact', additionalContext: out } }) + '\n');
} else {
  process.stdout.write(out + '\n');
}
